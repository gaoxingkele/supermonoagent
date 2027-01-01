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

