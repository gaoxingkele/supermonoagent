"""Tests for the Feishu single-bot multi-window IM gateway."""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from urllib.request import Request, urlopen

from supermonoagent import feishu_gateway as fg


def test_pbbp2_frame_protobuf_roundtrip():
    original = {
        'seq_id': 42,
        'log_id': 987654321,
        'service': 33554432,
        'method': fg.PBBP2_METHOD_DATA,
        'headers': {'type': 'event', 'message_id': 'om_123456', 'sum': '1', 'seq': '0'},
        'payload_encoding': 'none',
        'payload_type': 'application/json',
        'payload': b'{"header":{"event_type":"im.message.receive_v1"}}',
        'log_id_new': 'log-new-99',
    }
    wire = fg.encode_pbbp2_frame(original)
    decoded = fg.decode_pbbp2_frame(wire)
    assert decoded['seq_id'] == 42
    assert decoded['log_id'] == 987654321
    assert decoded['service'] == 33554432
    assert decoded['method'] == fg.PBBP2_METHOD_DATA
    assert decoded['headers'] == original['headers']
    assert decoded['payload_type'] == 'application/json'
    assert decoded['payload'] == original['payload']
    assert decoded['log_id_new'] == 'log-new-99'


class _FakeFeishuApi:
    def __init__(self):
        self.configured = True
        self.created: list[tuple[str, str]] = []
        self.renamed: list[tuple[str, str]] = []
        self.cards: list[tuple[str, dict]] = []
        self.texts: list[tuple[str, str]] = []
        self._seq = 0

    def create_window_chat(self, name: str, owner_open_id: str, description: str = '') -> str:
        self._seq += 1
        cid = f'oc_chat_{self._seq}'
        self.created.append((cid, name))
        return cid

    def rename_chat(self, chat_id: str, name: str) -> None:
        self.renamed.append((chat_id, name))

    def send_card(self, chat_id: str, card: dict) -> str:
        self.cards.append((chat_id, card))
        return f'om_card_{len(self.cards)}'

    def send_text(self, chat_id: str, text: str) -> str:
        self.texts.append((chat_id, text))
        return f'om_txt_{len(self.texts)}'


class _FakeDispatcher:
    def __init__(self):
        self.inputs: list[tuple[str, str, str, str]] = []
        self.renames: list[tuple[str, str, str, str]] = []

    def send_input(self, room: str, window_id: str, session_id: str, text: str) -> tuple[bool, str]:
        self.inputs.append((room, window_id, session_id, text))
        return True, 'ok'

    def rename_window(self, room: str, window_id: str, session_id: str, new_title: str) -> tuple[bool, str]:
        self.renames.append((room, window_id, session_id, new_title))
        return True, 'ok'


def test_single_bot_one_window_per_chat_and_bidirectional_routing(tmp_path: Path):
    store = fg.FeishuGatewayStore(tmp_path / 'feishu.sqlite3')
    api = _FakeFeishuApi()
    dispatcher = _FakeDispatcher()
    gw = fg.FeishuGateway(store, api, owner_open_id='ou_owner_1', dispatcher=dispatcher)

    # 1. Push advice for Window A -> creates dedicated chat oc_chat_1
    r1 = gw.push_advice({
        'room': 'JINLONG',
        'window_id': 'w1',
        'session_id': 's1',
        'window_title': '事件模型',
        'suggested_title': '事件概率校准',
        'goal': '验证样本外校准效果',
        'progress': '开发集 Log Loss 0.41',
        'direction': '执行时间切分样本外回测',
        'native_agent_suggestions': ['对比 Platt 与 Temperature Scaling'],
        'agent_suggestion_review': '已采纳原 Codex 建议并补充 ECE 指标',
        'discussion': '三智能体一致同意先跑样本外回测',
        'next_prompt': '运行样本外回测并输出 Log Loss 与 ECE。',
        'fingerprint': 'fp-1',
    })
    assert r1['ok'] is True
    assert r1['chat_id'] == 'oc_chat_1'
    assert len(api.created) == 1
    assert api.created[0] == ('oc_chat_1', '[JINLONG] 事件模型')
    assert len(api.cards) == 1
    assert '原智能体建议综合' in api.cards[0][1]['elements'][0]['content']

    # 2. Duplicate push with same fingerprint -> deduplicated, no extra message
    r_dup = gw.push_advice({
        'room': 'JINLONG',
        'window_id': 'w1',
        'session_id': 's1',
        'window_title': '事件模型',
        'next_prompt': '运行样本外回测并输出 Log Loss 与 ECE。',
        'fingerprint': 'fp-1',
    })
    assert r_dup['deduplicated'] is True
    assert len(api.cards) == 1

    # 3. Push advice for Window B -> creates SEPARATE chat oc_chat_2
    r2 = gw.push_advice({
        'room': '804e8e',
        'window_id': 'w2',
        'session_id': 's2',
        'window_title': '专利-登康',
        'next_prompt': '整理专利权利要求书草案。',
        'fingerprint': 'fp-2',
    })
    assert r2['chat_id'] == 'oc_chat_2'
    assert store.count_mappings() == 2

    # 4. User replies in oc_chat_1 -> routed straight to JINLONG / w1 / s1
    ev_resp = gw.handle_feishu_event({
        'header': {'event_id': 'ev-1', 'event_type': 'im.message.receive_v1'},
        'event': {
            'sender': {'sender_type': 'user'},
            'message': {
                'chat_id': 'oc_chat_1',
                'message_type': 'text',
                'content': json.dumps({'text': '@_user_1 继续执行第二阶段回测'}),
            },
        },
    })
    assert ev_resp == {'code': 200}
    for _ in range(20):
        if dispatcher.inputs:
            break
        time.sleep(0.05)
    assert dispatcher.inputs == [('JINLONG', 'w1', 's1', '继续执行第二阶段回测')]

    # 5. User clicks card button "一键发送到窗口执行" -> sends cached next_prompt
    card_resp = gw.handle_feishu_event({
        'header': {'event_id': 'ev-2', 'event_type': 'card.action.trigger'},
        'event': {
            'action': {'value': {'action': 'send_prompt', 'room': 'JINLONG', 'window_id': 'w1'}},
        },
    })
    assert 'toast' in card_resp
    for _ in range(20):
        if len(dispatcher.inputs) >= 2:
            break
        time.sleep(0.05)
    assert dispatcher.inputs[1] == ('JINLONG', 'w1', 's1', '运行样本外回测并输出 Log Loss 与 ECE。')

    # 6. User clicks card button "改名" -> renames both terminal window and Feishu chat
    gw.handle_feishu_event({
        'header': {'event_id': 'ev-3', 'event_type': 'card.action.trigger'},
        'event': {
            'action': {'value': {'action': 'apply_title', 'room': 'JINLONG', 'window_id': 'w1', 'title': '事件概率校准'}},
        },
    })
    for _ in range(20):
        if dispatcher.renames and api.renamed:
            break
        time.sleep(0.05)
    assert dispatcher.renames == [('JINLONG', 'w1', 's1', '事件概率校准')]
    assert api.renamed[-1] == ('oc_chat_1', '[JINLONG] 事件概率校准')


def test_internal_http_server_health_and_push(tmp_path: Path):
    from http.server import ThreadingHTTPServer

    store = fg.FeishuGatewayStore(tmp_path / 'http.sqlite3')
    api = _FakeFeishuApi()
    gw = fg.FeishuGateway(store, api, owner_open_id='ou_1')
    server = ThreadingHTTPServer(('127.0.0.1', 0), fg.make_gateway_handler(gw))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen(f'http://127.0.0.1:{port}/health', timeout=5) as r:
            h = json.loads(r.read().decode('utf-8'))
        assert h['ok'] is True and h['role'] == 'feishu_gateway' and h['configured'] is True

        req = Request(
            f'http://127.0.0.1:{port}/internal/advice-ready',
            data=json.dumps({
                'room': 'JINLONG',
                'window_id': 'w9',
                'window_title': 'T5',
                'next_prompt': '开始训练',
                'fingerprint': 'fp-9',
            }).encode('utf-8'),
            method='POST',
            headers={'Content-Type': 'application/json'},
        )
        with urlopen(req, timeout=5) as r2:
            res = json.loads(r2.read().decode('utf-8'))
        assert res['ok'] is True and res['chat_id'] == 'oc_chat_1'
    finally:
        server.shutdown()
        server.server_close()


def test_realtime_catalog_title_sync_renames_feishu_chat(tmp_path: Path):
    store = fg.FeishuGatewayStore(tmp_path / 'sync.sqlite3')
    api = _FakeFeishuApi()
    gw = fg.FeishuGateway(store, api, owner_open_id='ou_owner')
    # Map one exact room window and one window previously stored under a borrowed room code
    store.upsert_mapping(room='61914c', window_id='w1', chat_id='oc_1', session_id='s1', window_title='旧名称1', chat_name='[61914c] 旧名称1')
    store.upsert_mapping(room='804e8e', window_id='w2', chat_id='oc_2', session_id='s2', window_title='旧名称2', chat_name='[804e8e] 旧名称2')

    # Unchanged titles -> 0 renames
    assert gw.sync_catalog_titles('61914c', [
        {'id': 'w1', 'title': '旧名称1', 'sessions': [{'id': 's1'}]},
        {'id': 'w2', 'title': '旧名称2', 'sessions': [{'id': 's2'}]},
    ]) == 0
    assert api.renamed == []

    # Renamed on desktop -> both Feishu chats renamed immediately
    count = gw.sync_catalog_titles('61914c', [
        {'id': 'w1', 'title': '新项目A', 'sessions': [{'id': 's1'}]},
        {'id': 'w2', 'title': '新项目B', 'sessions': [{'id': 's2'}]},
    ])
    assert count == 2
    assert api.renamed == [
        ('oc_1', '[61914c] 新项目A'),
        ('oc_2', '[804e8e] 新项目B'),
    ]
    assert store.get_by_chat('oc_1')['window_title'] == '新项目A'
    assert store.get_by_chat('oc_2')['window_title'] == '新项目B'


def test_feishu_card_renders_reasoning_graph_and_rsi_meta():
    card = fg.build_advice_card({
        'room': '61914c',
        'window_id': 'w1',
        'window_title': '测试窗口',
        'suggested_title': '优化测试',
        'goal': '推进测试',
        'alignment_check': '严格对齐主目标',
        'reasoning_graph': {
            'north_star': '完成端到端闭环测试',
            'north_star_locked': True,
            'version': 2,
            'conclusions': ['接口连通已验证'],
            'rejected_paths': ['轮询方案已弃用'],
            'active_blockers': ['补充边界压测'],
        },
        'rsi_meta': {'lessons_count': 2, 'playbook_version': 1},
        'next_prompt': '请执行压测验证。',
    })
    md_text = card['elements'][0]['content']
    assert '主目标锚点' in md_text and '完成端到端闭环测试' in md_text
    assert '防漂移校验' in md_text
    assert '逻辑推理路径思维图' in md_text and '轮询方案已弃用' in md_text
    assert 'RSI 经验 2 条' in md_text

    card2 = fg.build_advice_card({
        'room': '61914c',
        'window_id': 'w2',
        'window_title': '最高优先级测试',
        'reasoning_graph': {
            'charter': '核心目标：零回归上线\n验收标准：1. 压测通过',
            'north_star': '零回归上线',
            'north_star_locked': True,
        },
        'next_prompt': '执行压测。',
    })
    assert '核心目标与验收标准（最高优先级）' in card2['elements'][0]['content']
    assert '验收标准：1. 压测通过' in card2['elements'][0]['content']

