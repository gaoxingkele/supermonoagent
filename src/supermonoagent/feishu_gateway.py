"""Relay-side Feishu (Lark) single-bot multi-window IM gateway.

Architecture (Single Bot + Window-to-Chat Routing Table):
  - Uses ONE Feishu enterprise self-built app bot (no per-window bot/agent needed).
  - Maintains a SQLite WAL mapping: (room, window_id) <-> feishu_chat_id.
  - When `advice_service.py` generates advice for a window, this gateway ensures
    a dedicated 2-person private Feishu chat ("[room] window_title" with owner + bot),
    syncs group title on renames, and pushes an Interactive Card containing the
    3-agent analysis, native agent review, ideas/arXiv links, and action buttons.
  - Connects to Feishu via official WebSocket Long Connection (pbbp2 protobuf framing,
    zero public callback domain or ICP filing required) to receive user text replies
    and card button actions, routing them straight back to the target terminal window
    over the SuperMonoAgent relay protocol.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .protocol import (
    OP_GROUP,
    OP_HELLO,
    OP_HELLO_OK,
    OP_INPUT_SESSION,
    OP_PING,
    OP_PONG,
    OP_SESSIONS,
    OP_SUBSCRIBE,
    pack,
    pack_json,
    unpack,
    unpack_json,
)

FEISHU_API_BASE = 'https://open.feishu.cn'
PBBP2_METHOD_CONTROL = 0
PBBP2_METHOD_DATA = 1
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9_.:@/-]{1,128}$')
_AT_MENTION_RE = re.compile(r'@_user_\d+\s*')


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


# ---------------------------------------------------------------------------
# Pure-Python Protobuf3 Codec for Feishu pbbp2.Frame (zero external SDK deps)
# ---------------------------------------------------------------------------

def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError('varint overflow')
    raise ValueError('truncated varint')


def _encode_bytes_field(field_no: int, data: bytes) -> bytes:
    if not data:
        return b''
    tag = (field_no << 3) | 2
    return _encode_varint(tag) + _encode_varint(len(data)) + data


def _encode_varint_field(field_no: int, value: int, *, force: bool = False) -> bytes:
    if value == 0 and not force:
        return b''
    tag = (field_no << 3) | 0
    return _encode_varint(tag) + _encode_varint(value)


def encode_pbbp2_frame(frame: dict) -> bytes:
    """Encode a Feishu pbbp2.Frame dict into protobuf3 wire bytes."""
    parts: list[bytes] = []
    parts.append(_encode_varint_field(1, int(frame.get('seq_id') or 0)))
    parts.append(_encode_varint_field(2, int(frame.get('log_id') or 0)))
    parts.append(_encode_varint_field(3, int(frame.get('service') or 0)))
    parts.append(_encode_varint_field(4, int(frame.get('method') or 0)))
    headers = frame.get('headers') or {}
    items = headers.items() if isinstance(headers, dict) else headers
    for k, v in items:
        hb = _encode_bytes_field(1, str(k).encode('utf-8')) + _encode_bytes_field(2, str(v).encode('utf-8'))
        parts.append(_encode_bytes_field(5, hb))
    if frame.get('payload_encoding'):
        parts.append(_encode_bytes_field(6, str(frame['payload_encoding']).encode('utf-8')))
    if frame.get('payload_type'):
        parts.append(_encode_bytes_field(7, str(frame['payload_type']).encode('utf-8')))
    payload = frame.get('payload')
    if isinstance(payload, str):
        payload = payload.encode('utf-8')
    if payload:
        parts.append(_encode_bytes_field(8, bytes(payload)))
    if frame.get('log_id_new'):
        parts.append(_encode_bytes_field(9, str(frame['log_id_new']).encode('utf-8')))
    return b''.join(parts)


def decode_pbbp2_frame(raw: bytes) -> dict:
    """Decode Feishu pbbp2.Frame protobuf3 wire bytes into a dict."""
    frame: dict = {
        'seq_id': 0,
        'log_id': 0,
        'service': 0,
        'method': 0,
        'headers': {},
        'payload_encoding': '',
        'payload_type': '',
        'payload': b'',
        'log_id_new': '',
    }
    pos = 0
    end = len(raw)
    while pos < end:
        tag, pos = _decode_varint(raw, pos)
        field_no = tag >> 3
        wire_type = tag & 0x7
        if wire_type == 0:
            val, pos = _decode_varint(raw, pos)
            if field_no == 1:
                frame['seq_id'] = val
            elif field_no == 2:
                frame['log_id'] = val
            elif field_no == 3:
                frame['service'] = val
            elif field_no == 4:
                frame['method'] = val
        elif wire_type == 2:
            length, pos = _decode_varint(raw, pos)
            chunk = raw[pos:pos + length]
            pos += length
            if field_no == 5:
                hk, hv = '', ''
                hpos = 0
                while hpos < len(chunk):
                    htag, hpos = _decode_varint(chunk, hpos)
                    hf, hw = htag >> 3, htag & 0x7
                    if hw == 2:
                        hlen, hpos = _decode_varint(chunk, hpos)
                        hchunk = chunk[hpos:hpos + hlen]
                        hpos += hlen
                        if hf == 1:
                            hk = hchunk.decode('utf-8', errors='replace')
                        elif hf == 2:
                            hv = hchunk.decode('utf-8', errors='replace')
                    elif hw == 0:
                        _, hpos = _decode_varint(chunk, hpos)
                    else:
                        break
                if hk:
                    frame['headers'][hk] = hv
            elif field_no == 6:
                frame['payload_encoding'] = chunk.decode('utf-8', errors='replace')
            elif field_no == 7:
                frame['payload_type'] = chunk.decode('utf-8', errors='replace')
            elif field_no == 8:
                frame['payload'] = chunk
            elif field_no == 9:
                frame['log_id_new'] = chunk.decode('utf-8', errors='replace')
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return frame


# ---------------------------------------------------------------------------
# SQLite Window <-> Feishu Chat Routing Store
# ---------------------------------------------------------------------------

class FeishuGatewayStore:
    def __init__(self, db_path: Path):
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                '''
                CREATE TABLE IF NOT EXISTS window_chats (
                    room TEXT NOT NULL,
                    window_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL DEFAULT '',
                    window_title TEXT NOT NULL DEFAULT '',
                    chat_name TEXT NOT NULL DEFAULT '',
                    last_prompt TEXT NOT NULL DEFAULT '',
                    suggested_title TEXT NOT NULL DEFAULT '',
                    last_pushed_fp TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (room, window_id)
                );
                CREATE INDEX IF NOT EXISTS idx_window_chats_chat_id ON window_chats(chat_id);
                '''
            )

    def get_by_window(self, room: str, window_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM window_chats WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
        return dict(row) if row else None

    def get_by_chat(self, chat_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM window_chats WHERE chat_id=?',
                (chat_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_by_window_id(self, window_id: str) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT * FROM window_chats WHERE window_id=?',
                (window_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_mapping(
        self,
        *,
        room: str,
        window_id: str,
        chat_id: str,
        session_id: str = '',
        window_title: str = '',
        chat_name: str = '',
        last_prompt: str = '',
        suggested_title: str = '',
        last_pushed_fp: str = '',
    ) -> dict:
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                'SELECT * FROM window_chats WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
            if existing:
                conn.execute(
                    'UPDATE window_chats SET chat_id=?, session_id=?, window_title=?, chat_name=?, '
                    'last_prompt=?, suggested_title=?, last_pushed_fp=?, updated_at=? '
                    'WHERE room=? AND window_id=?',
                    (
                        chat_id or existing['chat_id'],
                        session_id or existing['session_id'],
                        window_title or existing['window_title'],
                        chat_name or existing['chat_name'],
                        last_prompt if last_prompt else existing['last_prompt'],
                        suggested_title if suggested_title else existing['suggested_title'],
                        last_pushed_fp if last_pushed_fp else existing['last_pushed_fp'],
                        now,
                        room,
                        window_id,
                    ),
                )
            else:
                conn.execute(
                    'INSERT INTO window_chats(room, window_id, chat_id, session_id, window_title, chat_name, '
                    'last_prompt, suggested_title, last_pushed_fp, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (room, window_id, chat_id, session_id, window_title, chat_name, last_prompt, suggested_title, last_pushed_fp, now),
                )
            row = conn.execute(
                'SELECT * FROM window_chats WHERE room=? AND window_id=?',
                (room, window_id),
            ).fetchone()
        return dict(row)

    def count_mappings(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT COUNT(*) AS n FROM window_chats').fetchone()
        return int(row['n']) if row else 0


# ---------------------------------------------------------------------------
# Feishu Open Platform REST Client
# ---------------------------------------------------------------------------

def _json_request(url: str, payload: dict | None = None, *, method: str = 'POST', headers: dict | None = None, timeout: float = 15.0) -> dict:
    opener = build_opener(ProxyHandler({}))
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8') if payload is not None else None
    req_headers = {'Accept': 'application/json', 'User-Agent': 'SuperMonoAgent-FeishuGateway/1'}
    if data is not None:
        req_headers['Content-Type'] = 'application/json; charset=utf-8'
    if headers:
        req_headers.update(headers)
    req = Request(url, data=data, method=method, headers=req_headers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(512 * 1024)
    except HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(1024).decode('utf-8', errors='replace')
        except Exception:
            pass
        raise RuntimeError(f'Feishu HTTP {exc.code}: {detail[:240]}') from None
    except URLError as exc:
        raise RuntimeError(f'Feishu network error: {exc.reason}') from None
    return json.loads(raw.decode('utf-8'))


class FeishuApiClient:
    def __init__(self, app_id: str, app_secret: str, *, base_url: str = FEISHU_API_BASE):
        self.app_id = app_id.strip()
        self.app_secret = app_secret.strip()
        self.base_url = base_url.rstrip('/')
        self._token_lock = threading.Lock()
        self._tenant_token = ''
        self._token_expires_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def get_tenant_access_token(self) -> str:
        with self._token_lock:
            if self._tenant_token and time.monotonic() < self._token_expires_at - 120:
                return self._tenant_token
            resp = _json_request(
                f'{self.base_url}/open-apis/auth/v3/tenant_access_token/internal',
                {'app_id': self.app_id, 'app_secret': self.app_secret},
            )
            if resp.get('code') != 0 or not resp.get('tenant_access_token'):
                raise RuntimeError(f"Feishu auth failed: {resp.get('msg') or resp}")
            self._tenant_token = str(resp['tenant_access_token'])
            self._token_expires_at = time.monotonic() + max(300, int(resp.get('expire') or 7200))
            return self._tenant_token

    def _auth_headers(self) -> dict[str, str]:
        return {'Authorization': f'Bearer {self.get_tenant_access_token()}'}

    def create_window_chat(self, name: str, owner_open_id: str, description: str = '') -> str:
        payload: dict = {
            'name': name[:60],
            'description': description[:160],
            'chat_mode': 'group',
            'chat_type': 'private',
            'user_id_list': [owner_open_id],
            'owner_id': owner_open_id,
        }
        resp = _json_request(
            f'{self.base_url}/open-apis/im/v1/chats?user_id_type=open_id&set_bot_manager=true',
            payload,
            headers=self._auth_headers(),
        )
        if resp.get('code') != 0 or not (resp.get('data') or {}).get('chat_id'):
            raise RuntimeError(f"Feishu create chat failed: {resp.get('msg') or resp}")
        return str(resp['data']['chat_id'])

    def rename_chat(self, chat_id: str, name: str) -> None:
        resp = _json_request(
            f'{self.base_url}/open-apis/im/v1/chats/{chat_id}',
            {'name': name[:60]},
            method='PUT',
            headers=self._auth_headers(),
        )
        if resp.get('code') != 0:
            raise RuntimeError(f"Feishu rename chat failed: {resp.get('msg') or resp}")

    def send_card(self, chat_id: str, card: dict) -> str:
        resp = _json_request(
            f'{self.base_url}/open-apis/im/v1/messages?receive_id_type=chat_id',
            {
                'receive_id': chat_id,
                'msg_type': 'interactive',
                'content': json.dumps(card, ensure_ascii=False, separators=(',', ':')),
            },
            headers=self._auth_headers(),
        )
        if resp.get('code') != 0:
            raise RuntimeError(f"Feishu send card failed: {resp.get('msg') or resp}")
        return str((resp.get('data') or {}).get('message_id') or '')

    def send_text(self, chat_id: str, text: str) -> str:
        resp = _json_request(
            f'{self.base_url}/open-apis/im/v1/messages?receive_id_type=chat_id',
            {
                'receive_id': chat_id,
                'msg_type': 'text',
                'content': json.dumps({'text': text}, ensure_ascii=False, separators=(',', ':')),
            },
            headers=self._auth_headers(),
        )
        if resp.get('code') != 0:
            raise RuntimeError(f"Feishu send text failed: {resp.get('msg') or resp}")
        return str((resp.get('data') or {}).get('message_id') or '')

    def fetch_ws_endpoint(self) -> tuple[str, dict]:
        resp = _json_request(
            f'{self.base_url}/callback/ws/endpoint',
            {'AppID': self.app_id, 'AppSecret': self.app_secret},
            headers={'locale': 'zh'},
        )
        if resp.get('code') != 0 or not (resp.get('data') or {}).get('URL'):
            raise RuntimeError(f"Feishu WS endpoint failed: {resp.get('msg') or resp}")
        data = resp['data']
        return str(data['URL']), dict(data.get('ClientConfig') or {})


# ---------------------------------------------------------------------------
# Card Builder
# ---------------------------------------------------------------------------

def format_chat_name(room: str, window_title: str, window_id: str) -> str:
    label = (window_title or window_id or '终端窗口').strip()
    return f'[{room}] {label}'[:60]


def build_advice_card(record: dict) -> dict:
    room = str(record.get('room') or '')
    window_id = str(record.get('window_id') or '')
    window_title = str(record.get('window_title') or record.get('title') or window_id)
    suggested_title = str(record.get('suggested_title') or '')
    goal = str(record.get('goal') or '')
    progress = str(record.get('progress') or '')
    direction = str(record.get('direction') or '')
    alignment_check = str(record.get('alignment_check') or '')
    rgraph = record.get('reasoning_graph') if isinstance(record.get('reasoning_graph'), dict) else {}
    rsi_meta = record.get('rsi_meta') if isinstance(record.get('rsi_meta'), dict) else {}
    native_sugs = record.get('native_agent_suggestions') or []
    native_review = str(record.get('agent_suggestion_review') or '')
    discussion = str(record.get('discussion') or '')
    ideas = record.get('ideas') or []
    papers = record.get('papers') or []
    next_prompt = str(record.get('next_prompt') or '')
    provider_label = str(record.get('provider_label') or record.get('provider') or '中继 3 智能体')
    model = str(record.get('model') or '')

    md_parts: list[str] = []
    charter = str(rgraph.get('charter') or '').strip()
    north_star = str(rgraph.get('north_star') or '').strip()
    if charter:
        md_parts.append(f'**📌 核心目标与验收标准（最高优先级）**：\n{charter[:480]}')
    elif north_star:
        lock_icon = '🔒 ' if rgraph.get('north_star_locked') else ''
        ver = f" (图谱 v{rgraph['version']})" if rgraph.get('version') else ''
        md_parts.append(f'**主目标锚点{ver}**：{lock_icon}{north_star}')
    elif goal:
        md_parts.append(f'**当前目标**：{goal}')
    if progress:
        md_parts.append(f'**当前进展**：{progress}')
    if direction:
        md_parts.append(f'**优化方向**：{direction}')
    if alignment_check:
        md_parts.append(f'**防漂移校验**：{alignment_check}')
    graph_lines: list[str] = []
    for item in (rgraph.get('conclusions') or [])[-3:]:
        graph_lines.append(f'- ✓ {item}')
    for item in (rgraph.get('rejected_paths') or [])[-2:]:
        graph_lines.append(f'- ✗ 已否决：{item}')
    for item in (rgraph.get('active_blockers') or [])[-2:]:
        graph_lines.append(f'- ▶ 当前卡点：{item}')
    if graph_lines:
        rsi_tag = ''
        if rsi_meta.get('lessons_count') or rsi_meta.get('playbook_version'):
            rsi_tag = f"（RSI 经验 {int(rsi_meta.get('lessons_count') or 0)} 条 · 策略 v{int(rsi_meta.get('playbook_version') or 0)}）"
        md_parts.append(f'**逻辑推理路径思维图{rsi_tag}**：\n' + '\n'.join(graph_lines))
    if native_sugs or native_review:
        block = []
        if native_sugs:
            block.append('原编程智能体建议：' + '；'.join(str(x) for x in native_sugs[:3]))
        if native_review:
            block.append('综合评估：' + native_review)
        md_parts.append('**原智能体建议综合**：\n' + '\n'.join(block))
    if discussion:
        md_parts.append(f'**三智能体讨论收敛**：{discussion}')
    if ideas:
        idea_lines = [f"- **{i.get('title', '思路')}**：{i.get('detail', '')}" for i in ideas[:3] if isinstance(i, dict)]
        if idea_lines:
            md_parts.append('**新 Idea**：\n' + '\n'.join(idea_lines))
    if papers:
        p_lines = []
        for p in papers[:3]:
            if not isinstance(p, dict):
                continue
            title = p.get('title') or '论文'
            year = f"[{p['year']}] " if p.get('year') else ''
            url = p.get('url') or ''
            link = f'[{year}{title}]({url})' if url else f'{year}{title}'
            rel = f" — {p['relevance']}" if p.get('relevance') else ''
            p_lines.append(f'- {link}{rel}')
        if p_lines:
            md_parts.append('**arXiv 论文参考**：\n' + '\n'.join(p_lines))
    if suggested_title:
        md_parts.append(f'**建议窗口名**：`{suggested_title}`')
    md_parts.append(f'**推荐下一步指令**：\n{next_prompt}')

    actions = [
        {
            'tag': 'button',
            'text': {'tag': 'plain_text', 'content': '一键发送到窗口执行'},
            'type': 'primary',
            'value': {'action': 'send_prompt', 'room': room, 'window_id': window_id},
        },
        {
            'tag': 'button',
            'text': {'tag': 'plain_text', 'content': '重新生成建议'},
            'type': 'default',
            'value': {'action': 'regenerate', 'room': room, 'window_id': window_id},
        },
    ]
    if suggested_title:
        actions.append({
            'tag': 'button',
            'text': {'tag': 'plain_text', 'content': f'改名为「{suggested_title[:12]}」'},
            'type': 'default',
            'value': {'action': 'apply_title', 'room': room, 'window_id': window_id, 'title': suggested_title},
        })

    return {
        'config': {'wide_screen_mode': True},
        'header': {
            'template': 'indigo',
            'title': {'tag': 'plain_text', 'content': f'✦ [{room}] {window_title} · 三智能体建议'},
        },
        'elements': [
            {'tag': 'markdown', 'content': '\n\n'.join(md_parts)},
            {'tag': 'action', 'actions': actions},
            {
                'tag': 'note',
                'elements': [
                    {
                        'tag': 'plain_text',
                        'content': f'{provider_label}{(" / " + model) if model else ""} · 直接在此对话回复文字即可发往对应终端窗口执行',
                    }
                ],
            },
        ],
    }


# ---------------------------------------------------------------------------
# Relay Terminal Dispatcher (sends Feishu replies/actions back to target window)
# ---------------------------------------------------------------------------

class RelayTerminalDispatcher:
    def __init__(self, relay_ws_url: str, relay_token: str):
        self.relay_ws_url = relay_ws_url.strip()
        self.relay_token = relay_token.strip()

    async def _list_online_rooms(self) -> list[dict]:
        import websockets
        try:
            async with websockets.connect(self.relay_ws_url, open_timeout=6) as ws:
                await ws.send(json.dumps({'op': 'watch', 'rooms': [], 'tokens': [self.relay_token]}))
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                data = json.loads(raw)
                return [h for h in (data.get('hosts') or []) if h.get('online') and h.get('code')]
        except Exception:
            return []

    async def _find_window_room(self, window_id: str, session_id: str, skip_room: str = '') -> str | None:
        hosts = await self._list_online_rooms()
        import websockets

        async def _probe(code: str) -> str | None:
            if code == skip_room:
                return None
            try:
                async with websockets.connect(self.relay_ws_url, max_size=None, open_timeout=5) as ws:
                    await ws.send(json.dumps({'op': 'phone', 'code': code, 'token': self.relay_token, 'reliable': True}))
                    ready = await asyncio.wait_for(ws.recv(), timeout=5)
                    if isinstance(ready, str) and 'error' in ready and 'ready' not in ready:
                        return None
                    await ws.send(pack_json(OP_HELLO, {'token': self.relay_token, 'multiplex': True, 'reliable': True}))
                    for _ in range(10):
                        raw = await asyncio.wait_for(ws.recv(), timeout=5)
                        if isinstance(raw, str):
                            continue
                        op, payload = unpack(raw)
                        if op in (OP_HELLO_OK, OP_SESSIONS):
                            catalog = unpack_json(payload)
                            for win in catalog.get('windows') or []:
                                wid = str(win.get('id') or '')
                                slist = win.get('sessions') or []
                                if wid == window_id and slist:
                                    return code
                                for s in slist:
                                    if str(s.get('id') or '') in (session_id, window_id):
                                        return code
                            if op == OP_HELLO_OK or catalog.get('windows'):
                                return None
            except Exception:
                return None
            return None

        results = await asyncio.gather(*(_probe(str(h['code'])) for h in hosts), return_exceptions=True)
        for r in results:
            if isinstance(r, str) and r:
                return r
        return None

    async def _send_to_room(self, room: str, window_id: str, session_id: str, *, text: str | None = None, rename_to: str | None = None) -> tuple[bool, str, bool]:
        """Returns (ok, message, window_not_found)."""
        import websockets

        async with websockets.connect(self.relay_ws_url, max_size=None, open_timeout=8) as ws:
            await ws.send(json.dumps({'op': 'phone', 'code': room, 'token': self.relay_token, 'reliable': True}))
            ready = await asyncio.wait_for(ws.recv(), timeout=8)
            if isinstance(ready, str) and 'error' in ready and 'ready' not in ready:
                return False, f'中继拒绝连接：{ready[:120]}', True
            await ws.send(pack_json(OP_HELLO, {'token': self.relay_token, 'multiplex': True, 'reliable': True}))
            resolved_sid = ''
            resolved_wid = ''
            catalog_seen = False
            for _ in range(12):
                raw = await asyncio.wait_for(ws.recv(), timeout=8)
                if isinstance(raw, str):
                    continue
                op, payload = unpack(raw)
                if op in (OP_HELLO_OK, OP_SESSIONS):
                    catalog = unpack_json(payload)
                    windows = catalog.get('windows') or []
                    if windows or op == OP_HELLO_OK:
                        catalog_seen = True
                    for win in windows:
                        wid = str(win.get('id') or '')
                        slist = win.get('sessions') or []
                        if wid == window_id and slist:
                            resolved_wid = wid
                            if session_id and any(str(s.get('id') or '') == session_id for s in slist):
                                resolved_sid = session_id
                            else:
                                resolved_sid = str(slist[0].get('id') or '')
                            break
                        for s in slist:
                            sid = str(s.get('id') or '')
                            if sid and sid in (session_id, window_id):
                                resolved_wid = wid
                                resolved_sid = sid
                                break
                        if resolved_sid:
                            break
                    if catalog_seen:
                        break

            async def _barrier(tag: str) -> None:
                marker = f'feishu:{tag}'.encode('utf-8')
                await ws.send(pack(OP_PING, marker))
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline:
                    try:
                        frame = await asyncio.wait_for(ws.recv(), timeout=max(0.2, deadline - time.monotonic()))
                    except asyncio.TimeoutError:
                        break
                    if isinstance(frame, str):
                        continue
                    fop, fpayload = unpack(frame)
                    if fop == OP_PONG and fpayload == marker:
                        break

            if rename_to is not None:
                if not resolved_wid:
                    return False, f'房间 {room} 中未找到窗口 {window_id}', True
                await ws.send(pack_json(OP_GROUP, {'action': 'title', 'window': resolved_wid, 'title': rename_to[:40]}))
                await _barrier('rename')
                return True, f'已改名为：{rename_to[:40]}', False

            if text is not None:
                if not resolved_sid:
                    return False, f'房间 {room} 中未找到活动窗口会话（window={window_id}）', True
                # Daemon hub.write_session() requires this viewer to be subscribed to resolved_sid!
                await ws.send(pack_json(OP_SUBSCRIBE, {'sessions': [resolved_sid], 'replay': False}))
                await _barrier('sub')
                clean_text = ' '.join(ln.strip() for ln in text.replace('\r\n', '\n').replace('\r', '\n').splitlines() if ln.strip())
                if not clean_text:
                    return False, '指令内容为空', False
                sid_prefix = resolved_sid.encode('utf-8') + b'\0'
                await ws.send(pack(OP_INPUT_SESSION, sid_prefix + clean_text.encode('utf-8')))
                await _barrier('text')
                await asyncio.sleep(0.45)
                await ws.send(pack(OP_INPUT_SESSION, sid_prefix + b'\r'))
                await _barrier('enter')
                return True, f'已发送到 [{room}] 终端窗口并回车执行', False
        return False, '未执行操作', False

    async def _send_command(self, room: str, window_id: str, session_id: str, *, text: str | None = None, rename_to: str | None = None) -> tuple[bool, str]:
        if not self.relay_ws_url or not self.relay_token:
            return False, '中继连接凭据未配置'
        try:
            ok, msg, not_found = await self._send_to_room(room, window_id, session_id, text=text, rename_to=rename_to)
        except Exception as exc:
            ok, msg, not_found = False, str(exc), True
        if ok or not not_found:
            return ok, msg
        # Self-heal: if room code was stale or borrowed from another host (e.g. local window
        # submitted under a remote room code), locate the real host owning window_id/session_id.
        alt_room = await self._find_window_room(window_id, session_id, skip_room=room)
        if not alt_room:
            return False, msg
        ok2, msg2, _ = await self._send_to_room(alt_room, window_id, session_id, text=text, rename_to=rename_to)
        return ok2, msg2

    def send_input(self, room: str, window_id: str, session_id: str, text: str) -> tuple[bool, str]:
        return asyncio.run(self._send_command(room, window_id, session_id, text=text))

    def rename_window(self, room: str, window_id: str, session_id: str, new_title: str) -> tuple[bool, str]:
        return asyncio.run(self._send_command(room, window_id, session_id, rename_to=new_title))


# ---------------------------------------------------------------------------
# Gateway Orchestrator
# ---------------------------------------------------------------------------

class FeishuGateway:
    def __init__(
        self,
        store: FeishuGatewayStore,
        feishu: FeishuApiClient,
        *,
        owner_open_id: str,
        dispatcher: RelayTerminalDispatcher | None = None,
        advice_api_base: str = 'http://127.0.0.1:18826/advice',
        advice_token: str = '',
        env_file: Path | None = None,
    ):
        self.store = store
        self.feishu = feishu
        self.owner_open_id = owner_open_id.strip()
        self.dispatcher = dispatcher
        self.advice_api_base = advice_api_base.rstrip('/')
        self.advice_token = advice_token.strip()
        self.env_file = env_file
        self._seen_lock = threading.Lock()
        self._seen_events: dict[str, float] = {}
        self.ws_connected = False
        self.last_error = ''
        self.watched_rooms: set[str] = set()
        self._live_lock = threading.Lock()
        self._live_window_room: dict[str, str] = {}
        self._live_session_room: dict[str, str] = {}

    def _persist_owner_open_id(self, open_id: str) -> None:
        if not self.env_file or not open_id:
            return
        try:
            lines = self.env_file.read_text(encoding='utf-8').splitlines() if self.env_file.exists() else []
            out: list[str] = []
            replaced = False
            for ln in lines:
                if ln.strip().startswith('FEISHU_OWNER_OPEN_ID='):
                    out.append(f'FEISHU_OWNER_OPEN_ID={open_id}')
                    replaced = True
                else:
                    out.append(ln)
            if not replaced:
                out.append(f'FEISHU_OWNER_OPEN_ID={open_id}')
            self.env_file.write_text('\n'.join(out) + '\n', encoding='utf-8')
            try:
                os.chmod(self.env_file, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    @property
    def configured(self) -> bool:
        return self.feishu.configured and bool(self.owner_open_id)

    def _dedup_event(self, event_id: str) -> bool:
        if not event_id:
            return True
        now = time.monotonic()
        with self._seen_lock:
            expired = [k for k, ts in self._seen_events.items() if now - ts > 600]
            for k in expired:
                self._seen_events.pop(k, None)
            if event_id in self._seen_events:
                return False
            self._seen_events[event_id] = now
            return True

    def ensure_window_chat(self, *, room: str, window_id: str, session_id: str = '', window_title: str = '') -> dict:
        existing = self.store.get_by_window(room, window_id)
        desired_name = format_chat_name(room, window_title, window_id)
        if existing:
            if window_title and desired_name != existing.get('chat_name'):
                try:
                    self.feishu.rename_chat(existing['chat_id'], desired_name)
                except Exception:
                    desired_name = existing.get('chat_name') or desired_name
            return self.store.upsert_mapping(
                room=room,
                window_id=window_id,
                chat_id=existing['chat_id'],
                session_id=session_id or existing.get('session_id', ''),
                window_title=window_title or existing.get('window_title', ''),
                chat_name=desired_name,
            )
        desc = f'SuperMonoAgent 终端独立对话框 · 房间 {room} · 窗口 {window_id}'
        chat_id = self.feishu.create_window_chat(desired_name, self.owner_open_id, description=desc)
        return self.store.upsert_mapping(
            room=room,
            window_id=window_id,
            chat_id=chat_id,
            session_id=session_id,
            window_title=window_title or window_id,
            chat_name=desired_name,
        )

    def resolve_true_room(self, claimed_room: str, window_id: str, session_id: str = '') -> str:
        with self._live_lock:
            if session_id and session_id in self._live_session_room:
                return self._live_session_room[session_id]
            if window_id and window_id in self._live_window_room:
                return self._live_window_room[window_id]
        return claimed_room

    def push_advice(self, record: dict) -> dict:
        if not self.configured:
            return {'ok': False, 'skipped': True, 'reason': 'feishu_not_configured'}
        claimed_room = str(record.get('room') or '').strip()
        window_id = str(record.get('window_id') or '').strip()
        session_id = str(record.get('session_id') or '').strip()
        room = self.resolve_true_room(claimed_room, window_id, session_id)
        if not room or not window_id:
            raise ValueError('room and window_id required')
        window_title = str(record.get('window_title') or record.get('title') or window_id).strip()
        next_prompt = str(record.get('next_prompt') or '').strip()
        suggested_title = str(record.get('suggested_title') or '').strip()
        fp = str(record.get('fingerprint') or '') or hashlib.sha256(
            f'{room}\0{window_id}\0{next_prompt}\0{suggested_title}'.encode('utf-8')
        ).hexdigest()[:20]

        mapping = self.ensure_window_chat(
            room=room,
            window_id=window_id,
            session_id=session_id,
            window_title=window_title,
        )
        if not record.get('force_push') and mapping.get('last_pushed_fp') == fp:
            return {'ok': True, 'deduplicated': True, 'chat_id': mapping['chat_id']}

        card = build_advice_card({**record, 'room': room, 'window_title': window_title})
        msg_id = self.feishu.send_card(mapping['chat_id'], card)
        self.store.upsert_mapping(
            room=room,
            window_id=window_id,
            chat_id=mapping['chat_id'],
            session_id=session_id,
            window_title=window_title,
            chat_name=mapping['chat_name'],
            last_prompt=next_prompt,
            suggested_title=suggested_title,
            last_pushed_fp=fp,
        )
        return {'ok': True, 'chat_id': mapping['chat_id'], 'message_id': msg_id}

    def handle_feishu_event(self, payload: dict) -> dict:
        header = payload.get('header') or {}
        event_id = str(header.get('event_id') or '')
        event_type = str(header.get('event_type') or '')
        if event_id and not self._dedup_event(event_id):
            return {'code': 200}

        if event_type == 'im.message.receive_v1':
            event = payload.get('event') or {}
            sender = event.get('sender') or {}
            if sender.get('sender_type') == 'app':
                return {'code': 200}
            msg = event.get('message') or {}
            chat_id = str(msg.get('chat_id') or '').strip()
            chat_type = str(msg.get('chat_type') or '').strip()
            msg_type = str(msg.get('message_type') or '')
            sender_open_id = str((sender.get('sender_id') or {}).get('open_id') or '').strip()
            if not chat_id or msg_type != 'text':
                return {'code': 200}
            try:
                content = json.loads(msg.get('content') or '{}')
                text = _AT_MENTION_RE.sub('', str(content.get('text') or '')).strip()
            except ValueError:
                text = ''
            if not text:
                return {'code': 200}
            mapping = self.store.get_by_chat(chat_id)
            if not mapping:
                if chat_type == 'p2p' and sender_open_id and (not self.owner_open_id or text.lower() == '/bind'):
                    self.owner_open_id = sender_open_id
                    self._persist_owner_open_id(sender_open_id)
                    def _ack_bind() -> None:
                        try:
                            self.feishu.send_text(
                                chat_id,
                                f'✅ 已绑定为 SuperMonoAgent 接收人（{sender_open_id}）。\n后续每个终端窗口生成建议后，都会自动为你创建独立的「[房间] 窗口名」对话框；你在对应对话框里发消息或点按钮都会直达该终端窗口。',
                            )
                        except Exception:
                            pass
                    threading.Thread(target=_ack_bind, daemon=True).start()
                return {'code': 200}
            threading.Thread(
                target=self._dispatch_user_reply,
                args=(mapping, text),
                daemon=True,
            ).start()
            return {'code': 200}

        if event_type == 'card.action.trigger':
            event = payload.get('event') or {}
            action = (event.get('action') or {}).get('value') or {}
            act_name = str(action.get('action') or '')
            room = str(action.get('room') or '')
            window_id = str(action.get('window_id') or '')
            mapping = self.store.get_by_window(room, window_id) if room and window_id else None
            if not mapping:
                return {'toast': {'type': 'warning', 'content': '未找到对应的终端窗口映射'}}
            threading.Thread(
                target=self._handle_card_action,
                args=(mapping, act_name, action),
                daemon=True,
            ).start()
            labels = {
                'send_prompt': '正在将建议指令发送到终端窗口…',
                'regenerate': '已触发中继 3 智能体重新生成建议…',
                'apply_title': '正在同步修改终端窗口与飞书群名称…',
            }
            return {'toast': {'type': 'info', 'content': labels.get(act_name, '已接收操作')}}

        return {'code': 200}

    def _report_rsi_feedback(self, mapping: dict, action: str, *, final_prompt: str = '') -> None:
        if not self.advice_token or not self.advice_api_base:
            return
        try:
            _json_request(
                f'{self.advice_api_base}/api/v1/feedback',
                {
                    'room': mapping['room'],
                    'window_id': mapping['window_id'],
                    'action': action,
                    'suggested_prompt': str(mapping.get('last_prompt') or ''),
                    'final_prompt': final_prompt,
                    'outcome_note': 'feishu_gateway',
                },
                headers={'Authorization': f'Bearer {self.advice_token}'},
                timeout=5.0,
            )
        except Exception:
            pass

    def _dispatch_user_reply(self, mapping: dict, text: str) -> None:
        chat_id = mapping['chat_id']
        if not self.dispatcher:
            try:
                self.feishu.send_text(chat_id, '中继终端转发器未配置，暂无法发往窗口。')
            except Exception:
                pass
            return
        try:
            ok, info = self.dispatcher.send_input(mapping['room'], mapping['window_id'], mapping.get('session_id', ''), text)
            if ok and mapping.get('last_prompt'):
                self._report_rsi_feedback(mapping, 'ignored_override', final_prompt=text)
            reply = f"✓ 已发送到 [{mapping['room']}] {mapping.get('window_title') or mapping['window_id']}：\n{text[:180]}" if ok else f'发送失败：{info}'
            self.feishu.send_text(chat_id, reply)
        except Exception as exc:
            try:
                self.feishu.send_text(chat_id, f'发送异常：{exc}')
            except Exception:
                pass

    def _handle_card_action(self, mapping: dict, action: str, data: dict) -> None:
        chat_id = mapping['chat_id']
        try:
            if action == 'send_prompt':
                prompt = str(mapping.get('last_prompt') or '').strip()
                if not prompt:
                    self.feishu.send_text(chat_id, '当前无缓存的下一步指令，请先点击「重新生成建议」。')
                    return
                if not self.dispatcher:
                    self.feishu.send_text(chat_id, '中继终端转发器未配置。')
                    return
                ok, info = self.dispatcher.send_input(mapping['room'], mapping['window_id'], mapping.get('session_id', ''), prompt)
                if ok:
                    self._report_rsi_feedback(mapping, 'accepted_send', final_prompt=prompt)
                self.feishu.send_text(chat_id, f'✓ 已将建议指令发送到终端窗口执行。' if ok else f'发送失败：{info}')
            elif action == 'regenerate':
                if not self.advice_token:
                    self.feishu.send_text(chat_id, '未配置本地建议服务 Token。')
                    return
                self._report_rsi_feedback(mapping, 'regenerated')
                _json_request(
                    f'{self.advice_api_base}/api/v1/auto-trigger',
                    {
                        'room': mapping['room'],
                        'window_id': mapping['window_id'],
                        'session_id': mapping.get('session_id', ''),
                        'window_title': mapping.get('window_title', ''),
                        'mode': 'multi_agent',
                        'force': True,
                    },
                    headers={'Authorization': f'Bearer {self.advice_token}'},
                )
            elif action == 'apply_title':
                new_title = str(data.get('title') or mapping.get('suggested_title') or '').strip()[:40]
                if not new_title:
                    return
                if self.dispatcher:
                    self.dispatcher.rename_window(mapping['room'], mapping['window_id'], mapping.get('session_id', ''), new_title)
                new_chat_name = format_chat_name(mapping['room'], new_title, mapping['window_id'])
                self.feishu.rename_chat(chat_id, new_chat_name)
                self.store.upsert_mapping(
                    room=mapping['room'],
                    window_id=mapping['window_id'],
                    chat_id=chat_id,
                    window_title=new_title,
                    chat_name=new_chat_name,
                )
                self.feishu.send_text(chat_id, f'✓ 已将窗口与对话框同步改名为：{new_chat_name}')
        except Exception as exc:
            try:
                self.feishu.send_text(chat_id, f'执行操作失败：{exc}')
            except Exception:
                pass

    def sync_catalog_titles(self, room: str, windows: list[dict]) -> int:
        """Immediately rename mapped Feishu chats when a desktop/mobile window is renamed."""
        if windows:
            with self._live_lock:
                for w in windows:
                    w_id = str(w.get('id') or '').strip()
                    if w_id:
                        self._live_window_room[w_id] = room
                    for s in (w.get('sessions') or []):
                        s_id = str(s.get('id') or '').strip()
                        if s_id:
                            self._live_session_room[s_id] = room
        if not self.configured or not windows:
            return 0
        renamed = 0
        for win in windows:
            wid = str(win.get('id') or '').strip()
            new_title = str(win.get('title') or '').strip()
            if not wid or not new_title:
                continue
            win_sids = {str(s.get('id') or '').strip() for s in (win.get('sessions') or []) if s.get('id')}
            for mapping in self.store.list_by_window_id(wid):
                mapped_room = str(mapping.get('room') or '')
                mapped_sid = str(mapping.get('session_id') or '')
                # Match exact room, or match via unique session_id when chat was created under a borrowed room
                if mapped_room != room and not (mapped_sid and mapped_sid in win_sids):
                    continue
                old_title = str(mapping.get('window_title') or '').strip()
                if new_title == old_title:
                    continue
                chat_id = str(mapping.get('chat_id') or '').strip()
                if not chat_id:
                    continue
                desired_name = format_chat_name(mapped_room or room, new_title, wid)
                try:
                    self.feishu.rename_chat(chat_id, desired_name)
                    self.store.upsert_mapping(
                        room=mapped_room,
                        window_id=wid,
                        chat_id=chat_id,
                        window_title=new_title,
                        chat_name=desired_name,
                    )
                    renamed += 1
                except Exception:
                    pass
        return renamed

    async def _watch_room_titles(self, code: str) -> None:
        """Hold a zero-subscription OP_HELLO connection to receive instant OP_SESSIONS renames."""
        if not self.dispatcher:
            return
        import websockets

        backoff = 2.0
        while True:
            try:
                async with websockets.connect(self.dispatcher.relay_ws_url, max_size=None, open_timeout=8) as ws:
                    await ws.send(json.dumps({'op': 'phone', 'code': code, 'token': self.dispatcher.relay_token, 'reliable': True}))
                    ready = await asyncio.wait_for(ws.recv(), timeout=8)
                    if isinstance(ready, str) and 'error' in ready and 'ready' not in ready:
                        await asyncio.sleep(30)
                        return
                    await ws.send(pack_json(OP_HELLO, {'token': self.dispatcher.relay_token, 'multiplex': True, 'reliable': True}))
                    self.watched_rooms.add(code)
                    backoff = 2.0
                    async for raw in ws:
                        if isinstance(raw, str):
                            continue
                        op, payload = unpack(raw)
                        if op in (OP_HELLO_OK, OP_SESSIONS):
                            catalog = unpack_json(payload)
                            windows = catalog.get('windows') or []
                            if windows:
                                await asyncio.to_thread(self.sync_catalog_titles, code, windows)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(min(30.0, backoff))
                backoff = min(30.0, backoff * 1.8)
            finally:
                self.watched_rooms.discard(code)

    async def run_title_sync_loop(self) -> None:
        """Discover all online rooms under RELAY_TOKEN and keep instant title watchers running."""
        tasks: dict[str, asyncio.Task] = {}
        try:
            while True:
                if self.configured and self.dispatcher:
                    hosts = await self.dispatcher._list_online_rooms()
                    online_codes = {str(h['code']) for h in hosts if h.get('code')}
                    for code in list(tasks):
                        if code not in online_codes or tasks[code].done():
                            t = tasks.pop(code)
                            if not t.done():
                                t.cancel()
                    for code in online_codes:
                        if code not in tasks:
                            tasks[code] = asyncio.create_task(self._watch_room_titles(code))
                await asyncio.sleep(20)
        finally:
            for t in tasks.values():
                t.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def run_ws_loop(self) -> None:
        """Maintain persistent Feishu WebSocket Long Connection (auto-reconnect)."""
        import websockets

        while True:
            if not self.feishu.configured:
                self.ws_connected = False
                await asyncio.sleep(15)
                continue
            try:
                ws_url, cfg = await asyncio.to_thread(self.feishu.fetch_ws_endpoint)
                ping_interval = max(15, int(cfg.get('PingInterval') or 90))
                qs = parse_qs(urlsplit(ws_url).query)
                service_id = int((qs.get('service_id') or ['0'])[0] or 0)
                async with websockets.connect(ws_url, max_size=None, open_timeout=15) as ws:
                    self.ws_connected = True
                    self.last_error = ''

                    async def pinger():
                        seq = 1
                        while True:
                            await asyncio.sleep(ping_interval)
                            ping_bytes = encode_pbbp2_frame({
                                'seq_id': seq,
                                'log_id': seq,
                                'service': service_id,
                                'method': PBBP2_METHOD_CONTROL,
                                'headers': {'type': 'ping'},
                            })
                            seq += 1
                            await ws.send(ping_bytes)

                    ping_task = asyncio.create_task(pinger())
                    try:
                        async for raw in ws:
                            if not isinstance(raw, (bytes, bytearray)):
                                continue
                            frame = decode_pbbp2_frame(bytes(raw))
                            ftype = frame['headers'].get('type', '')
                            if frame['method'] == PBBP2_METHOD_CONTROL:
                                continue
                            if frame['method'] == PBBP2_METHOD_DATA and ftype in ('event', 'card'):
                                resp_body = {'code': 200}
                                try:
                                    data = json.loads(frame['payload'].decode('utf-8')) if frame['payload'] else {}
                                    result = self.handle_feishu_event(data)
                                    if ftype == 'card' and isinstance(result, dict):
                                        resp_body = {'code': 200, 'data': json.dumps(result, ensure_ascii=False)}
                                except Exception as exc:
                                    self.last_error = str(exc)
                                ack_frame = encode_pbbp2_frame({
                                    'seq_id': frame['seq_id'],
                                    'log_id': frame['log_id'],
                                    'service': frame['service'],
                                    'method': PBBP2_METHOD_DATA,
                                    'headers': frame['headers'],
                                    'payload': json.dumps(resp_body, ensure_ascii=False).encode('utf-8'),
                                })
                                await ws.send(ack_frame)
                    finally:
                        ping_task.cancel()
            except Exception as exc:
                self.ws_connected = False
                self.last_error = str(exc)
                await asyncio.sleep(10)


def make_gateway_handler(gateway: FeishuGateway, internal_secret: str = ''):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt: str, *args) -> None:
            return

        def _send_json(self, status: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == '/health':
                self._send_json(200, {
                    'ok': True,
                    'role': 'feishu_gateway',
                    'configured': gateway.configured,
                    'app_configured': gateway.feishu.configured,
                    'owner_bound': bool(gateway.owner_open_id),
                    'ws_connected': gateway.ws_connected,
                    'mapped_windows': gateway.store.count_mappings(),
                    'title_sync_rooms': sorted(gateway.watched_rooms),
                    'last_error': gateway.last_error,
                })
                return
            self._send_json(404, {'ok': False, 'error': 'not_found'})

        def do_POST(self) -> None:
            if internal_secret:
                if self.headers.get('X-Internal-Secret', '') != internal_secret:
                    self._send_json(401, {'ok': False, 'error': 'unauthorized'})
                    return
            path = urlsplit(self.path).path
            try:
                length = int(self.headers.get('Content-Length') or '0')
                if length <= 0 or length > 512 * 1024:
                    raise ValueError('bad_length')
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
            except Exception:
                self._send_json(400, {'ok': False, 'error': 'invalid_json'})
                return
            if path == '/internal/advice-ready':
                try:
                    result = gateway.push_advice(payload)
                    self._send_json(200, result)
                except Exception as exc:
                    self._send_json(502, {'ok': False, 'error': str(exc)})
                return
            self._send_json(404, {'ok': False, 'error': 'not_found'})

    return Handler


def parse_env_file(path: Path | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if path and path.is_file():
        for raw in path.read_text(encoding='utf-8-sig').splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            k, v = k.strip().upper(), v.strip().strip('"').strip("'")
            if k and v:
                values[k] = v
    for k in (
        'FEISHU_APP_ID', 'FEISHU_APP_SECRET', 'FEISHU_OWNER_OPEN_ID', 'FEISHU_BASE_URL',
        'RELAY_WS_URL', 'RELAY_TOKEN', 'ADVICE_API_BASE', 'ADVICE_TOKEN', 'INTERNAL_SECRET',
    ):
        ev = os.environ.get(k, '').strip()
        if ev and k not in values:
            values[k] = ev
    return values


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('FEISHU_GATEWAY_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('FEISHU_GATEWAY_PORT', '18827')))
    parser.add_argument('--db', type=Path, default=Path(os.environ.get('FEISHU_GATEWAY_DB', '/var/lib/supermono-advice/feishu_gateway.sqlite3')))
    parser.add_argument('--env-file', type=Path, default=Path(os.environ['FEISHU_ENV_FILE']) if os.environ.get('FEISHU_ENV_FILE') else None)
    args = parser.parse_args(argv)

    cfg = parse_env_file(args.env_file)
    feishu = FeishuApiClient(
        cfg.get('FEISHU_APP_ID', ''),
        cfg.get('FEISHU_APP_SECRET', ''),
        base_url=cfg.get('FEISHU_BASE_URL', FEISHU_API_BASE),
    )
    dispatcher = RelayTerminalDispatcher(
        cfg.get('RELAY_WS_URL', 'wss://117.50.48.22/ws'),
        cfg.get('RELAY_TOKEN', ''),
    ) if cfg.get('RELAY_TOKEN') else None
    store = FeishuGatewayStore(args.db)
    gateway = FeishuGateway(
        store,
        feishu,
        owner_open_id=cfg.get('FEISHU_OWNER_OPEN_ID', ''),
        dispatcher=dispatcher,
        advice_api_base=cfg.get('ADVICE_API_BASE', 'http://127.0.0.1:18826/advice'),
        advice_token=cfg.get('ADVICE_TOKEN') or cfg.get('RELAY_TOKEN', ''),
        env_file=args.env_file,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_gateway_handler(gateway, cfg.get('INTERNAL_SECRET', '')))
    server.daemon_threads = True
    http_thread = threading.Thread(target=server.serve_forever, name='feishu-http', daemon=True)
    http_thread.start()
    async def _run_all() -> None:
        await asyncio.gather(
            gateway.run_ws_loop(),
            gateway.run_title_sync_loop(),
        )

    try:
        asyncio.run(_run_all())
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
