"""The native desktop reads its local feed without giving the UI a credential."""
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from .protocol import OP_HELLO, OP_HELLO_OK, OP_JOURNAL, pack_json, unpack


_ACTIONS = frozenset({'cockpit_feed_list', 'cockpit_feed_history', 'cockpit_feed_history_updates', 'cockpit_feed_ask', 'cockpit_feed_ask_status', 'cockpit_feed_inspect', 'cockpit_feed_read',
                      'cockpit_feed_suggest', 'cockpit_feed_set_automatic', 'cockpit_feed_ask_history', 'cockpit_feed_ask_clear',
                      'cockpit_feed_enroll_source', 'cockpit_feed_remove_source'})


def request(action, params):
    state = os.environ.get('SUPERMONO_COCKPIT_LOCAL_STATE')
    port = os.environ.get('SUPERMONO_COCKPIT_PORT')
    if not state or not port:
        return {'enabled': False} if action == 'cockpit_feed_list' else {'ok': False, 'error': 'unavailable'}
    if action not in _ACTIONS or not isinstance(params, dict):
        return {'ok': False, 'error': 'invalid_input'}
    try:
        port = int(port)
        if not 1024 <= port <= 65535:
            raise ValueError
        key_file = Path(state).resolve(strict=True) / 'token'
        with key_file.open('rb') as stream:
            token = stream.read(4097).decode('utf-8-sig').strip()
        if not token or len(token) > 4096:
            raise ValueError
        identity = uuid4().hex
        timeout = {'cockpit_feed_inspect': 18, 'cockpit_feed_enroll_source': 12}.get(action)
        if timeout is None:
            timeout = 45 if params.get('approve') is True else 5
        deadline = time.monotonic() + timeout
        with connect(f'ws://127.0.0.1:{port}/ws', proxy=None, open_timeout=3,
                     close_timeout=1, max_size=256 * 1024) as socket:
            socket.send(pack_json(OP_HELLO, {'token': token, 'multiplex': True, 'conversation_journal': 1}))
            while time.monotonic() < deadline:
                op, _ = unpack(socket.recv(timeout=max(.01, deadline - time.monotonic())))
                if op == OP_HELLO_OK:
                    break
            socket.send(pack_json(OP_JOURNAL, {'request_id': identity, 'action': action, 'params': params}))
            while time.monotonic() < deadline:
                op, data = unpack(socket.recv(timeout=max(.01, deadline - time.monotonic())))
                if op != OP_JOURNAL:
                    continue
                reply = json.loads(data)
                if not isinstance(reply, dict) or reply.get('request_id') != identity:
                    continue
                if reply.get('ok') is True and isinstance(reply.get('result'), dict):
                    return reply['result']
                code = reply.get('error')
                return {'ok': False, 'error': code if isinstance(code, str) and
                        code in {'permission_denied', 'invalid_input', 'not_found', 'preview_stale', 'stale_cursor',
                                 'provider_unavailable', 'rate_limited', 'timeout', 'unauthorized', 'busy',
                                 'source_unsupported', 'source_unauthorized', 'source_identity_unknown',
                                 'source_identity_changed', 'source_limit', 'source_unavailable'} else 'unavailable'}
    except (AttributeError, OSError, TypeError, ValueError, WebSocketException):
        pass
    return {'ok': False, 'error': 'unavailable'}
