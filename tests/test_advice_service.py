"""Tests for the relay-side goal-oriented advice & title coordinator service."""
from __future__ import annotations

import json
from pathlib import Path
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from supermonoagent import advice_service as svc


def test_strip_reasoning_and_ansi_and_filter_roles():
    raw = '\x1b[32m<think>secret chain of thought</think>\n真实结论：接口已修复。\x1b[0m\n<reasoning>hidden</reasoning>'
    cleaned = svc.strip_reasoning_text(raw)
    assert 'secret chain' not in cleaned
    assert 'hidden' not in cleaned
    assert '真实结论：接口已修复。' == cleaned

    turns = svc.sanitize_turns([
        {'role': 'thinking', 'content': 'must be dropped'},
        {'role': 'tool', 'content': 'tool output dropped'},
        {'role': 'user_input', 'content': '请帮我优化登录接口响应速度', 'event_id': 'e1'},
        {'role': 'assistant_final', 'content': '<thinking>step1</thinking>已将 SQL 查询从 450ms 降到 60ms。', 'event_id': 'e2'},
    ])
    assert len(turns) == 2
    assert turns[0]['role'] == 'user'
    assert turns[1]['role'] == 'assistant'
    assert 'step1' not in turns[1]['content']
    assert '60ms' in turns[1]['content']


def test_system_prompt_is_goal_oriented_not_metarsi():
    assert '绝不使用 metaRSI' in svc.SYSTEM_PROMPT or '不要使用 metaRSI' in svc.SYSTEM_PROMPT
    assert '忽略内部推理' in svc.SYSTEM_PROMPT
    assert 'suggested_title' in svc.SYSTEM_PROMPT
    assert 'next_prompt' in svc.SYSTEM_PROMPT


def test_coordinator_priority_fallback_and_caching(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'history.sqlite3')
    providers, order = svc.build_providers({
        'DEEPSEEK_API_KEY': 'sk-ds-test',
        'DEEPSEEK_MODEL': 'deepseek-v4-pro',
        'QWEN_API_KEY': 'sk-qwen-test',
        'QWEN_MODEL': 'qwen4-max',
        'OPENAI_API_KEY': 'sk-gpt-test',
        'OPENAI_MODEL': 'gpt-4o-mini',
    })
    assert order[:3] == ['deepseek', 'qwen', 'gpt']

    calls: list[str] = []

    def fake_invoker(spec: dict, user_prompt: str, fallback_title: str, timeout: float) -> dict:
        calls.append(spec['id'])
        if spec['id'] == 'deepseek':
            raise RuntimeError('simulated upstream timeout')
        assert '最近 2 条人机对话记录' in user_prompt
        assert 'hidden thought' not in user_prompt
        return svc.validate_advice_payload({
            'suggested_title': '登录接口性能优化',
            'goal': '将登录接口 P95 延迟优化到 100ms 以内',
            'progress': '已完成 SQL 索引优化，延迟降至 60ms',
            'direction': '补充高并发压测并检查 Redis 缓存命中率',
            'next_prompt': '请对登录接口执行 200 并发压测，确认 P95 < 100ms 并检查 Redis 连接池是否耗尽。',
        }, fallback_title=fallback_title)

    coord = svc.AdviceCoordinator(store, providers, order, invoker=fake_invoker)
    res = coord.suggest({
        'room': '61914c',
        'window_id': 'w1',
        'window_title': '窗口 1',
        'agent': 'codex',
        'turns': [
            {'role': 'user', 'content': '帮我优化登录接口速度', 'source_key': 'k1'},
            {'role': 'assistant', 'content': '<think>hidden thought</think>已加索引，降到 60ms', 'source_key': 'k2'},
        ],
    })
    assert res['ok'] is True
    assert res['cached'] is False
    assert calls == ['deepseek', 'qwen']
    assert res['provider'] == 'qwen'
    assert res['suggested_title'] == '登录接口性能优化'
    assert res['turns_used'] == 2

    # Second call with same dialogue hits cache without invoking LLM
    res2 = coord.suggest({'room': '61914c', 'window_id': 'w1'})
    assert res2['cached'] is True
    assert calls == ['deepseek', 'qwen']

    # Force regeneration invokes providers again
    res3 = coord.suggest({'room': '61914c', 'window_id': 'w1', 'provider': 'gpt', 'force': True})
    assert res3['cached'] is False
    assert res3['provider'] == 'gpt'
    assert calls == ['deepseek', 'qwen', 'gpt']


def test_http_endpoints_auth_and_end_to_end(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'http.sqlite3')
    providers, order = svc.build_providers({'DEEPSEEK_API_KEY': 'sk-test'})

    def fake_invoker(spec, user_prompt, fallback_title, timeout):
        return svc.validate_advice_payload({
            'suggested_title': '安卓端建议弹窗开发',
            'goal': '完成移动端窗口建议弹窗与直发流程',
            'progress': '已完成弹窗界面与接口对接',
            'direction': '验证回填与发送不丢失草稿',
            'next_prompt': '请补充弹窗填入输入区与直接发送的边界测试。',
        }, fallback_title=fallback_title)

    coord = svc.AdviceCoordinator(store, providers, order, invoker=fake_invoker)
    server = ThreadingHTTPServer(('127.0.0.1', 0), svc.make_handler(coord, {'secret-room-token'}))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{port}/advice'
    try:
        with urlopen(f'{base}/health', timeout=5) as r:
            health = json.loads(r.read().decode('utf-8'))
            assert health['ok'] is True
            assert health['role'] == 'advice'

        # Unauthorized request must fail with 401
        with pytest.raises(HTTPError) as exc_info:
            urlopen(f'{base}/api/v1/providers', timeout=5)
        assert exc_info.value.code == 401

        # Ingest turns
        req_turns = Request(
            f'{base}/api/v1/turns',
            data=json.dumps({
                'room': 'roomA',
                'window_id': 'win9',
                'title': '窗口 9',
                'turns': [
                    {'role': 'user', 'content': '去掉手机端群聊并加上建议弹窗'},
                    {'role': 'assistant', 'content': '已移除移动端群聊并新增每行建议按钮。'},
                ],
            }).encode('utf-8'),
            headers={'Authorization': 'Bearer secret-room-token', 'Content-Type': 'application/json'},
            method='POST',
        )
        with urlopen(req_turns, timeout=5) as r:
            body = json.loads(r.read().decode('utf-8'))
            assert body == {'ok': True, 'inserted': 2}

        # Request suggestion (reads stored turns from relay DB)
        req_sug = Request(
            f'{base}/api/v1/suggest',
            data=json.dumps({'room': 'roomA', 'window_id': 'win9'}).encode('utf-8'),
            headers={'Authorization': 'Bearer secret-room-token', 'Content-Type': 'application/json'},
            method='POST',
        )
        with urlopen(req_sug, timeout=5) as r:
            sug = json.loads(r.read().decode('utf-8'))
            assert sug['ok'] is True
            assert sug['turns_used'] == 2
            assert sug['suggested_title'] == '安卓端建议弹窗开发'

        # Query latest cached suggestions for room
        req_latest = Request(
            f'{base}/api/v1/latest?room=roomA',
            headers={'Authorization': 'Bearer secret-room-token'},
            method='GET',
        )
        with urlopen(req_latest, timeout=5) as r:
            latest = json.loads(r.read().decode('utf-8'))
            assert latest['ok'] is True
            assert latest['windows']['win9']['suggested_title'] == '安卓端建议弹窗开发'
    finally:
        server.shutdown()
        server.server_close()


def test_three_agent_collaboration_pipeline_and_url_guard(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'multi.sqlite3')
    providers, order = svc.build_providers({'DEEPSEEK_API_KEY': 'sk-ds-test'})
    schemas_called: list[str] = []

    def fake_json_invoker(spec, *, system_prompt, user_content, schema_name, json_schema, max_tokens, timeout):
        schemas_called.append(schema_name)
        if schema_name == 'dialogue_analyst_output':
            return {
                'candidate_title': '长文本检索精度优化',
                'goal': '提升 RAG 在长文档上的召回与排序精度',
                'progress': '已完成基础分块与向量检索',
                'gaps': ['跨段落语义断裂', '缺少重排阶段'],
                'constraints': ['单次查询延迟需小于 500ms'],
            }
        if schema_name == 'research_scout_queries':
            return {'queries': ['long context retrieval reranking'], 'focus': '长文档上下文检索与轻量重排'}
        if schema_name == 'research_scout_output':
            assert 'Contextual Retrieval' in user_content
            return {
                'ideas': [
                    {'title': 'Contextual Chunking + 轻量重排', 'detail': '在切块前注入章节摘要并使用双塔/轻量重排模型提升前 5 命中率。', 'reference': 'Contextual Retrieval'},
                ],
                'papers': [
                    {'title': 'Contextual Retrieval for Long Documents', 'year': '2025', 'url': 'https://arxiv.org/abs/2501.01234v1', 'relevance': '直接解决跨段落语义断裂'},
                    {'title': 'Fake Paper', 'year': '2026', 'url': 'https://arxiv.org/abs/9999.99999', 'relevance': 'hallucinated url'},
                ],
            }
        if schema_name == 'discussion_moderator_output':
            assert '1号智能体（对话梳理智能体）' in user_content
            assert '2号智能体（Idea 与论文检索智能体）' in user_content
            return {
                'suggested_title': 'RAG长文档检索与重排优化',
                'goal': '在 500ms 延迟约束内显著提升长文档 RAG 召回精度',
                'progress': '已完成基础分块与向量检索',
                'direction': '采纳章节上下文增强切块与轻量重排，避免重型交叉编码器超时',
                'ideas': [
                    {'title': 'Contextual Chunking', 'detail': '切块时附带父级标题与摘要，改善跨段召回。', 'reference': 'Contextual Retrieval'},
                ],
                'papers': [
                    {'title': 'Contextual Retrieval for Long Documents', 'year': '2025', 'url': 'https://arxiv.org/abs/2501.01234v1', 'relevance': '直接解决跨段落语义断裂'},
                    {'title': 'Hallucinated URL Check', 'year': '2026', 'url': 'https://arxiv.org/abs/9999.99999', 'relevance': 'should strip url'},
                ],
                'discussion': '对话梳理智能体指出当前主要瓶颈是跨段语义断裂且延迟上限 500ms；Idea/论文智能体引入上下文切块方案；综合讨论后决定优先做上下文切块+轻量重排。',
                'next_prompt': '请按以下方案优化长文档 RAG：\n1. 在文档切块阶段注入所属章节标题与简短摘要。\n2. 接入轻量重排（Top-20 -> Top-5），测量端到端 P95 延迟确保 < 500ms。\n3. 用 20 条长文档评测集对比 Recall@5 提升幅度。',
            }
        raise AssertionError(f'Unexpected schema: {schema_name}')

    def fake_search(queries, *, max_results=4, timeout=5.5):
        assert queries == ['long context retrieval reranking']
        return [{
            'title': 'Contextual Retrieval for Long Documents',
            'year': '2025',
            'url': 'https://arxiv.org/abs/2501.01234v1',
            'summary': 'Improves long document recall by prepending section context.',
        }]

    coord = svc.AdviceCoordinator(
        store,
        providers,
        order,
        json_invoker=fake_json_invoker,
        paper_searcher=fake_search,
    )
    res = coord.suggest({
        'room': '61914c',
        'window_id': 'rag-1',
        'mode': 'multi_agent',
        'turns': [
            {'role': 'user', 'content': '帮我优化长文档 RAG 检索精度，延迟要小于 500ms'},
            {'role': 'assistant', 'content': '目前完成了固定长度切块与向量库检索，但跨段问题召回较低。'},
        ],
    })
    assert res['ok'] is True
    assert res['mode'] == 'multi_agent'
    assert set(schemas_called) == {
        'dialogue_analyst_output',
        'research_scout_queries',
        'research_scout_output',
        'discussion_moderator_output',
    }
    assert len(res['agents']) == 3
    assert [a['role'] for a in res['agents']] == ['dialogue_analyst', 'research_scout', 'discussion_moderator']
    assert res['suggested_title'] == 'RAG长文档检索与重排优化'
    assert len(res['ideas']) == 1
    assert res['papers'][0]['url'] == 'https://arxiv.org/abs/2501.01234v1'
    # Hallucinated URL must be stripped while real fetched URL is kept
    assert res['papers'][1]['url'] == ''
    assert '讨论' in res['discussion']


def test_strip_code_keeps_text_and_extracts_native_agent_suggestions():
    sample = """
› 帮我把事件预测头的概率校准跑完
▸ Worked for 2m 11s
• 已完成 H10_pending 概率校准，校准后 Log Loss 从 0.48 降到 0.41。
```python
def calibrate_probs(logits):
    return torch.sigmoid(logits / temp)
```
diff --git a/src/model.py b/src/model.py
@@ -10,2 +10,3 @@
-    return x
+    return x / temp
def helper_func(a, b):
    return a + b

下一步建议：
1. 在测试集上做时间切分回测，验证是否存在未来信息泄露。
2. 对比 Platt Scaling 与 Temperature Scaling 的 Brier Score。
"""
    cleaned = svc.strip_code_and_reasoning_text(sample)
    assert '校准后 Log Loss 从 0.48 降到 0.41' in cleaned
    assert 'Worked for 2m 11s' in cleaned
    assert 'def calibrate_probs' not in cleaned
    assert 'diff --git' not in cleaned
    assert 'def helper_func' not in cleaned

    suggestions = svc.extract_native_agent_suggestions(
        [{'role': 'assistant', 'content': sample}],
        last_output='',
    )
    assert any('时间切分回测' in s for s in suggestions)
    assert any('Brier Score' in s for s in suggestions)


def test_auto_trigger_background_and_single_window_latest(tmp_path: Path):
    import time
    from http.server import ThreadingHTTPServer
    import threading
    from urllib.request import Request, urlopen

    store = svc.AdviceStore(tmp_path / 'auto.sqlite3')
    providers, order = svc.build_providers({'DEEPSEEK_API_KEY': 'sk-test'})
    calls = []

    def fake_json_invoker(spec, *, system_prompt, user_content, schema_name, json_schema, max_tokens, timeout):
        calls.append((schema_name, user_content))
        if schema_name == 'dialogue_analyst_output':
            return {
                'candidate_title': '事件预测校准实验',
                'goal': '验证事件预测概率校准效果',
                'progress': '已完成开发集校准',
                'gaps': ['尚未做样本外验证'],
                'constraints': [],
            }
        if schema_name == 'research_scout_queries':
            return {'queries': [], 'focus': '概率校准'}
        if schema_name == 'research_scout_output':
            return {'ideas': [], 'papers': []}
        if schema_name == 'discussion_moderator_output':
            assert '原编程智能体' in user_content
            assert '时间切分回测' in user_content
            return {
                'suggested_title': '事件预测校准与样本外验证',
                'goal': '完成严格的样本外概率校准验证',
                'progress': '开发集 Log Loss 降至 0.41',
                'direction': '采纳 Codex 建议的时间切分回测，并补充 ECE 指标',
                'agent_suggestion_review': '原 Codex 建议的时间切分回测非常关键，已采纳并补充 ECE 校准误差检验。',
                'ideas': [],
                'papers': [],
                'discussion': '综合对话梳理与 Codex 原建议，决定先做严格时间切分样本外验证。',
                'next_prompt': '按严格时间切分在样本外测试集评估校准后模型的 Log Loss、Brier Score 与 ECE，并输出对比表。',
            }
        raise AssertionError(schema_name)

    coord = svc.AdviceCoordinator(store, providers, order, json_invoker=fake_json_invoker, paper_searcher=lambda *a, **k: [])
    server = ThreadingHTTPServer(('127.0.0.1', 0), svc.make_handler(coord, {'tok-1'}))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        body = json.dumps({
            'room': 'JINLONG',
            'window_id': 'w-cal',
            'window_title': '事件模型',
            'agent': 'codex',
            'turns': [
                {'role': 'user', 'content': '跑完概率校准'},
                {'role': 'assistant', 'content': '已完成开发集校准。\n下一步建议：\n1. 做时间切分回测验证样本外表现。'},
            ],
        }).encode('utf-8')
        req = Request(
            f'http://127.0.0.1:{port}/advice/api/v1/auto-trigger',
            data=body,
            method='POST',
            headers={'Authorization': 'Bearer tok-1', 'Content-Type': 'application/json'},
        )
        with urlopen(req, timeout=5) as r:
            assert r.status in (200, 202)
            resp = json.loads(r.read().decode('utf-8'))
            assert resp['ok'] is True

        # Wait for background 3-agent job to finish
        advice = None
        for _ in range(30):
            req2 = Request(
                f'http://127.0.0.1:{port}/advice/api/v1/latest?room=JINLONG&window_id=w-cal',
                headers={'Authorization': 'Bearer tok-1'},
            )
            with urlopen(req2, timeout=5) as r2:
                d2 = json.loads(r2.read().decode('utf-8'))
            if d2.get('advice'):
                advice = d2['advice']
                break
            time.sleep(0.1)
        assert advice is not None
        assert advice['auto_generated'] is True
        assert advice['suggested_title'] == '事件预测校准与样本外验证'
        assert 'Codex' in advice['agent_suggestion_review']
        assert any('时间切分回测' in s for s in advice['native_agent_suggestions'])

        # Repeat auto-trigger with identical content -> returns cached immediately (200)
        req3 = Request(
            f'http://127.0.0.1:{port}/advice/api/v1/auto-trigger',
            data=body,
            method='POST',
            headers={'Authorization': 'Bearer tok-1', 'Content-Type': 'application/json'},
        )
        with urlopen(req3, timeout=5) as r3:
            assert r3.status == 200
            d3 = json.loads(r3.read().decode('utf-8'))
            assert d3['status'] == 'cached'
    finally:
        server.shutdown()
        server.server_close()


def test_kimi_coding_and_moonshot_provider_config_and_request(monkeypatch):
    providers, order = svc.build_providers({
        'DEEPSEEK_API_KEY': 'sk-ds-test',
        'KIMI_CODING_API_KEY': 'sk-kimi-coding-fixture',
    })
    assert order == ['kimi', 'deepseek']
    kimi = providers['kimi']
    assert kimi['label'] == 'Kimi 编程模型'
    assert kimi['model'] == 'k3.1-pro'
    assert kimi['base_url'] == 'https://api.kimi.com/coding/v1'
    assert kimi['user_agent'] == 'KimiCLI/1.0'
    assert kimi['is_coding'] is True

    # Also auto-detects sk-kimi- prefix via KIMI_API_KEY
    providers2, _ = svc.build_providers({'KIMI_API_KEY': 'sk-kimi-auto-detect'})
    assert providers2['kimi']['is_coding'] is True
    assert providers2['kimi']['base_url'] == 'https://api.kimi.com/coding/v1'
    assert providers2['kimi']['model'] == 'k3.1-pro'

    # Standard Moonshot key uses api.moonshot.cn and kimi-k2.6
    providers3, _ = svc.build_providers({'KIMI_API_KEY': 'sk-moonshot-standard'})
    assert providers3['kimi']['is_coding'] is False
    assert providers3['kimi']['base_url'] == 'https://api.moonshot.cn/v1'
    assert providers3['kimi']['model'] == 'kimi-k2.6'

    captured: list[tuple[str, dict, str | None]] = []

    def fake_post(url, payload, api_key, timeout=45.0, *, user_agent=None):
        captured.append((url, payload, user_agent))
        return {
            'choices': [{'message': {'content': json.dumps({
                'suggested_title': 'Kimi 编程模型接入',
                'goal': '接入 Kimi 编程模型',
                'progress': '完成配置',
                'direction': '执行验证',
                'next_prompt': '验证 Kimi 编程模型返回结果。',
            })}}],
        }

    monkeypatch.setattr(svc, '_http_post_json', fake_post)
    out = svc.invoke_provider(kimi, '对话内容', '窗口 1')
    assert out['suggested_title'] == 'Kimi 编程模型接入'
    assert len(captured) == 1
    url, payload, ua = captured[0]
    assert url == 'https://api.kimi.com/coding/v1/chat/completions'
    assert payload['model'] == 'k3.1-pro'
    assert payload['max_tokens'] >= 2048
    assert payload['reasoning_effort'] == 'low'
    assert ua == 'KimiCLI/1.0'


def test_reasoning_graph_anti_drift_lock_tiered_models_and_guarded_scout(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'graph.sqlite3')
    providers, order = svc.build_providers({'KIMI_CODING_API_KEY': 'sk-kimi-tiered'})
    models_by_schema: list[tuple[str, str]] = []
    search_calls: list[list[str]] = []
    turn_round = {'n': 0}

    def fake_json_invoker(spec, *, system_prompt, user_content, schema_name, json_schema, max_tokens, timeout):
        models_by_schema.append((schema_name, spec['model']))
        if schema_name == 'dialogue_analyst_output':
            turn_round['n'] += 1
            if turn_round['n'] == 1:
                return {
                    'candidate_title': '支付回调幂等修复',
                    'goal': '修复支付回调重复入账问题并补充幂等测试',
                    'progress': '定位到缺少唯一约束',
                    'gaps': ['需要数据库唯一键和重试测试'],
                    'constraints': ['不得修改历史账单表结构'],
                    'task_type': 'debugging',
                    'needs_research': False,
                    'research_focus': '',
                    'user_explicit_pivot': False,
                    'graph_delta': {
                        'add_nodes': [
                            {'id': 'h1', 'type': 'hypothesis', 'label': '纯内存锁去重方案', 'status': 'rejected', 'evidence': '多实例部署无效'},
                            {'id': 'b1', 'type': 'blocker', 'label': '补充回调幂等唯一键与回归测试', 'status': 'active', 'evidence': '待实施'},
                        ],
                        'update_nodes': [],
                        'add_edges': [],
                    },
                }
            # Round 2: simulate Agent 1 attempting to drift the goal without user_explicit_pivot
            assert '修复支付回调重复入账问题并补充幂等测试' in user_content
            assert '纯内存锁去重方案' in user_content
            return {
                'candidate_title': '重构整个前端框架',
                'goal': '彻底重写整个前端为 Rust WASM',
                'progress': '唯一键已加完',
                'gaps': ['还需要跑回归测试'],
                'constraints': [],
                'task_type': 'debugging',
                'needs_research': False,
                'research_focus': '',
                'user_explicit_pivot': False,
                'graph_delta': {'add_nodes': [], 'update_nodes': [], 'add_edges': []},
            }
        if schema_name == 'discussion_moderator_output':
            assert '纯内存锁去重方案' in user_content
            assert '修复支付回调重复入账问题并补充幂等测试' in user_content
            return {
                'suggested_title': '支付回调幂等修复',
                'goal': '修复支付回调重复入账问题并补充幂等测试',
                'progress': '已完成定位',
                'direction': '补充数据库唯一键并执行并发回归测试',
                'alignment_check': '推进卡点「补充回调幂等唯一键与回归测试」，严格对齐锁定主目标',
                'drift_risk': 'low',
                'agent_suggestion_review': '当前窗口原智能体未给出显式后续建议',
                'ideas': [],
                'papers': [],
                'discussion': '1号已排除多实例无效的内存锁路线；2号按需跳过无关论文检索；3号收敛到唯一键+并发单测。',
                'next_prompt': '请为回调流水号增加唯一索引，并补充 10 并发重复回调测试验证不重复入账。',
            }
        raise AssertionError(f'Unexpected schema: {schema_name}')

    coord = svc.AdviceCoordinator(
        store,
        providers,
        order,
        json_invoker=fake_json_invoker,
        paper_searcher=lambda q, **k: search_calls.append(q) or [],
    )
    res1 = coord.suggest({
        'room': '61914c',
        'window_id': 'pay-1',
        'turns': [
            {'role': 'user', 'content': '修复支付回调重复入账问题，不能改历史账单表'},
            {'role': 'assistant', 'content': '内存锁在多实例下无效，建议用数据库唯一键。'},
        ],
    })
    assert res1['ok'] is True
    assert res1['rsi_meta']['research_skipped'] is True
    assert search_calls == []
    # Tiered routing: Analyst on k3.2-flash, Moderator Decision on flagship k3.1-pro!
    assert ('dialogue_analyst_output', 'k3.2-flash') in models_by_schema
    assert ('discussion_moderator_output', 'k3.1-pro') in models_by_schema
    assert res1['reasoning_graph']['north_star'] == '修复支付回调重复入账问题并补充幂等测试'
    assert res1['reasoning_graph']['north_star_locked'] is True
    assert any('纯内存锁去重方案' in r for r in res1['reasoning_graph']['rejected_paths'])

    # Round 2: AI drift attempt MUST be blocked by locked North Star Anchor!
    res2 = coord.suggest({
        'room': '61914c',
        'window_id': 'pay-1',
        'turns': [
            {'role': 'user', 'content': '唯一键加上了，下一步怎么验？'},
        ],
        'force': True,
    })
    assert res2['reasoning_graph']['north_star'] == '修复支付回调重复入账问题并补充幂等测试'
    assert res2['reasoning_graph']['version'] >= 2


def test_grounded_rsi_feedback_critic_playbook_evolution_and_rollback(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'rsi.sqlite3')
    providers, order = svc.build_providers({'KIMI_CODING_API_KEY': 'sk-kimi-rsi'})
    evo_calls = {'count': 0}

    def fake_json_invoker(spec, *, system_prompt, user_content, schema_name, json_schema, max_tokens, timeout):
        if schema_name == 'rsi_outcome_critic':
            return {
                'lesson': '优先给出最小可验证步骤，不要一次要求大改多模块',
                'rejected_hint': '全量重构支付网关',
                'drift_observed': True,
            }
        if schema_name == 'rsi_playbook_evolution':
            evo_calls['count'] += 1
            return {
                'rules': [f'规则v{evo_calls["count"]}：先跑最小复现单测再改代码', '严禁破坏既有入口与运行状态'],
                'summary': f'第 {evo_calls["count"]} 次策略进化',
            }
        raise AssertionError(schema_name)

    coord = svc.AdviceCoordinator(store, providers, order, json_invoker=fake_json_invoker)
    coord.update_anchor({'room': 'r1', 'window_id': 'w1', 'north_star': '修复登录超时', 'locked': True})

    # 1. Edited feedback triggers Critic -> appends window lesson & rejected path to graph
    fb = coord.submit_feedback({
        'room': 'r1',
        'window_id': 'w1',
        'action': 'edited_send',
        'task_type': 'debugging',
        'suggested_prompt': '请全量重构支付网关并升级全部依赖',
        'final_prompt': '先只加登录超时日志和单测，不要动其他模块',
    }, sync=True)
    assert fb['ok'] is True
    g = store.get_reasoning_graph('r1', 'w1')
    assert any('最小可验证步骤' in x for x in g['lessons'])
    assert any(n.get('status') == 'rejected' and '全量重构支付网关' in n.get('label', '') for n in g['nodes'])

    # 2. Accumulate RSI_EVOLVE_MIN_SAMPLES (6) feedbacks -> evolves Playbook v1
    for i in range(5):
        coord.submit_feedback({
            'room': 'r1',
            'window_id': 'w1',
            'action': 'accepted_send',
            'task_type': 'debugging',
            'suggested_prompt': f'step {i}',
            'final_prompt': f'step {i}',
        }, sync=True)
    pb1 = store.get_active_playbook('debugging')
    assert pb1 is not None and pb1['version'] == 1
    assert pb1['baseline_accept_rate'] >= 0.9

    # 3. Create Playbook v2 with high baseline, then feed 6 negative feedbacks -> auto-rollback to v1!
    store.save_playbook_version('debugging', ['激进实验规则'], baseline_accept_rate=0.9, sample_count=6, notes='v2')
    assert store.get_active_playbook('debugging')['version'] == 2
    for i in range(6):
        coord.submit_feedback({
            'room': 'r1',
            'window_id': 'w1',
            'action': 'ignored_override',
            'task_type': 'debugging',
            'suggested_prompt': f'bad {i}',
            'final_prompt': f'manual {i}',
        }, sync=True)
    rolled = store.get_active_playbook('debugging')
    assert rolled is not None and rolled['version'] == 1


def test_highest_priority_charter_overrides_pivot_invalidates_cache_and_injects_top(tmp_path: Path):
    store = svc.AdviceStore(tmp_path / 'charter.sqlite3')
    providers, order = svc.build_providers({'KIMI_CODING_API_KEY': 'sk-kimi-charter'})
    seen_prompts: list[tuple[str, str]] = []

    def fake_json_invoker(spec, *, system_prompt, user_content, schema_name, json_schema, max_tokens, timeout):
        seen_prompts.append((schema_name, user_content))
        if schema_name == 'dialogue_analyst_output':
            return {
                'candidate_title': '企图偏离的新主题',
                'goal': '完全转向重写另一个无关模块',
                'progress': '完成初步分析',
                'gaps': ['尚未验证 P95 < 80ms'],
                'constraints': [],
                'task_type': 'debugging',
                'needs_research': False,
                'research_focus': '',
                'user_explicit_pivot': True,  # Even explicit pivot MUST NOT overwrite manual charter!
                'graph_delta': {'add_nodes': [], 'update_nodes': [], 'add_edges': []},
            }
        if schema_name == 'discussion_moderator_output':
            return {
                'suggested_title': '登录延迟优化达标',
                'goal': '将登录接口 P95 延迟压到 80ms 以下',
                'progress': '已加索引',
                'direction': '围绕验收标准补 200 并发压测',
                'alignment_check': '严格遵守最高优先级核心目标与验收标准',
                'drift_risk': 'low',
                'agent_suggestion_review': '当前窗口原智能体未给出显式后续建议',
                'ideas': [],
                'papers': [],
                'discussion': '按用户最高优先级验收标准执行压测验证。',
                'next_prompt': '请运行 200 并发登录压测，确认 P95 < 80ms 且错误率为 0。',
            }
        raise AssertionError(schema_name)

    coord = svc.AdviceCoordinator(store, providers, order, json_invoker=fake_json_invoker)

    # 0. When user has NOT filled charter yet -> default core goal applies ("让该工作任务的成果变得更优质、更好")
    res_default = coord.suggest({
        'room': 'r-ch',
        'window_id': 'w-default',
        'turns': [{'role': 'user', 'content': '帮我优化接口性能'}],
    })
    assert res_default['charter'] == ''
    assert res_default['charter_is_default'] is True
    assert '更优质、更好' in res_default['effective_charter']
    assert '更优质、更好' in seen_prompts[0][1]
    seen_prompts.clear()

    charter_v1 = '核心目标：将登录接口 P95 延迟压到 80ms 以下\n验收标准：\n1. 200 并发压测 P95 < 80ms\n2. 零 5xx 报错'
    upd = coord.update_anchor({'room': 'r-ch', 'window_id': 'w-ch', 'charter': charter_v1, 'locked': True})
    assert upd['ok'] is True
    assert upd['graph']['charter'] == charter_v1
    assert upd['graph']['north_star'] == '将登录接口 P95 延迟压到 80ms 以下'
    assert upd['graph']['north_star_locked'] is True

    # GET /latest returns graph+charter even before advice exists
    latest0 = coord.get_latest('r-ch', 'w-ch')
    assert latest0['graph']['charter'] == charter_v1

    res1 = coord.suggest({
        'room': 'r-ch',
        'window_id': 'w-ch',
        'turns': [{'role': 'user', 'content': '继续排查'}],
    })
    assert res1['cached'] is False
    # Charter must appear at the very top of both Analyst and Moderator prompts!
    for sname, content in seen_prompts:
        assert '【最高优先级设定 · 窗口核心目标与验收标准' in content, sname
        assert '200 并发压测 P95 < 80ms' in content, sname
    # Manual charter must prevent Agent 1 pivot from overwriting north_star!
    assert res1['reasoning_graph']['charter'] == charter_v1
    assert res1['reasoning_graph']['north_star'] == '将登录接口 P95 延迟压到 80ms 以下'

    # Editing charter automatically invalidates cached advice (even without force=True!)
    charter_v2 = '核心目标：将登录接口 P95 延迟压到 50ms 以下\n验收标准：\n1. 500 并发压测 P95 < 50ms'
    coord.update_anchor({'room': 'r-ch', 'window_id': 'w-ch', 'charter': charter_v2, 'locked': True})
    res2 = coord.suggest({'room': 'r-ch', 'window_id': 'w-ch'})
    assert res2['cached'] is False
    assert res2['reasoning_graph']['charter'] == charter_v2
    assert '500 并发压测 P95 < 50ms' in seen_prompts[-1][1]




