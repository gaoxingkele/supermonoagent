"""Tests for relay-side Coding Plan quota service, reporter CLI, and desktop status-bar widget."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from websockets.asyncio.server import serve

from supermonoagent.quota_reporter import push_report
from supermonoagent.quota_service import QuotaStore, make_handler
from test_client_integration import isolated_host

EDGE = Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')


def _start_quota_server(tmp_path: Path, write_tokens: set[str], read_tokens: set[str]):
    store = QuotaStore(tmp_path / 'state.json')
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(store, write_tokens, read_tokens))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, store, f'http://127.0.0.1:{server.server_address[1]}'


def test_quota_service_report_merge_auth_persistence_and_stream(tmp_path):
    server, _store, base = _start_quota_server(tmp_path, {'write-tok'}, {'write-tok', 'read-tok'})
    try:
        # 1. Health endpoint is public.
        with urlopen(f'{base}/quota/health', timeout=3) as resp:
            assert json.loads(resp.read().decode())['ok'] is True

        # 2. Summary requires Bearer auth.
        with pytest.raises(HTTPError) as exc:
            urlopen(f'{base}/quota/api/v1/summary', timeout=3)
        assert exc.value.code == 401

        # 3. Private secrets in payload are rejected.
        bad_req = Request(
            f'{base}/quota/api/v1/report',
            data=json.dumps({
                'reporter': 'Ewan',
                'accounts': [{'account_key': 'codex:a', 'cookie': 'secret', 'models': []}],
            }).encode(),
            method='POST',
            headers={'Authorization': 'Bearer write-tok', 'Content-Type': 'application/json'},
        )
        with pytest.raises(HTTPError) as exc:
            urlopen(bad_req, timeout=3)
        assert exc.value.code == 400

        # 4. Two computers push different accounts & overlapping account; stale timestamp is ignored.
        now = datetime.now(timezone.utc)
        res1 = push_report(f'{base}/quota/api/v1/report', 'write-tok', 'Ewan', [
            {
                'account_key': 'claude:max1',
                'provider': 'claude',
                'account_label': 'Claude Max',
                'plan': 'Max 5x',
                'reported_at': now.isoformat(),
                'models': [
                    {'model': '5h-window', 'remaining_pct': 18.0, 'reset_at': (now + timedelta(hours=2)).isoformat()},
                    {'model': 'weekly-opus', 'remaining_pct': 65.0, 'reset_at': (now + timedelta(days=3)).isoformat()},
                ],
            },
        ])
        assert res1 == {'ok': True, 'accepted': 1, 'ignored': 0, 'total_accounts': 1}

        res2 = push_report(f'{base}/quota/api/v1/report', 'write-tok', 'office-pc', [
            {
                'account_key': 'claude:max1',
                'provider': 'claude',
                'account_label': 'Claude Max',
                'reported_at': (now - timedelta(minutes=5)).isoformat(),  # older -> must be ignored
                'models': [{'model': '5h-window', 'remaining_pct': 99.0}],
            },
            {
                'account_key': 'codex:pro',
                'provider': 'codex',
                'account_label': 'Codex Pro',
                'reported_at': now.isoformat(),
                'models': [{'model': 'gpt-5', 'remaining': 140, 'limit': 200, 'unit': 'req',
                            'reset_at': (now + timedelta(hours=4)).isoformat()}],
            },
        ])
        assert res2 == {'ok': True, 'accepted': 1, 'ignored': 1, 'total_accounts': 2}

        # 5. Summary computes sorted accounts, compact_text, and low-quota alert.
        req = Request(f'{base}/quota/api/v1/summary', headers={'Authorization': 'Bearer read-tok'})
        with urlopen(req, timeout=3) as resp:
            summary = json.loads(resp.read().decode())
        assert summary['count'] == 2
        assert summary['accounts'][0]['account_key'] == 'claude:max1'
        assert summary['accounts'][0]['reporter'] == 'Ewan'
        assert summary['accounts'][0]['min_remaining_pct'] == 18.0
        assert summary['accounts'][1]['models'][0]['remaining_pct'] == 70.0
        assert 'Claude Max 18%' in summary['compact_text']
        assert any(a['kind'] == 'low' and a['account_key'] == 'claude:max1' for a in summary['alerts'])

        # 6. Persistence across store reload.
        reloaded = QuotaStore(tmp_path / 'state.json').summary()
        assert reloaded['count'] == 2

        # 7. Delete account.
        del_req = Request(f'{base}/quota/api/v1/accounts/codex:pro', method='DELETE',
                          headers={'Authorization': 'Bearer write-tok'})
        with urlopen(del_req, timeout=3) as resp:
            assert json.loads(resp.read().decode())['ok'] is True
        assert QuotaStore(tmp_path / 'state.json').summary()['count'] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_desktop_status_bar_quota_widget_preserves_footer_controls(tmp_path):
    playwright = pytest.importorskip('playwright.async_api')
    if not EDGE.exists():
        pytest.skip('Local Edge required for desktop quota status-bar widget test')

    async def exercise():
        server, _store, quota_base = _start_quota_server(tmp_path, {'qtok'}, {'qtok'})
        now = datetime.now(timezone.utc)
        push_report(f'{quota_base}/quota/api/v1/report', 'qtok', 'Ewan', [
            {
                'account_key': 'claude:max1',
                'provider': 'claude',
                'account_label': 'Claude Max',
                'plan': 'Max',
                'reported_at': now.isoformat(),
                'models': [
                    {'model': '5h-window', 'remaining_pct': 15.0, 'reset_at': (now + timedelta(hours=2)).isoformat()},
                ],
            },
        ])
        try:
            async with isolated_host() as (daemon, _direct, _relay):
                win = daemon.hub.open_window('Main', owner=daemon.token)
                daemon.hub.open_cli(win.id, 'cmd')
                async with serve(daemon.handle_socket, '127.0.0.1', 0, process_request=daemon.serve_http) as ws_srv:
                    origin = f'http://127.0.0.1:{ws_srv.sockets[0].getsockname()[1]}'
                    async with playwright.async_playwright() as runtime:
                        browser = await runtime.chromium.launch(executable_path=str(EDGE), headless=True)
                        try:
                            page = await browser.new_page(viewport={'width': 1280, 'height': 800})
                            errors = []
                            page.on('pageerror', lambda err: errors.append(str(err)))
                            await page.goto(f'{origin}/workspace?direct=1&renderer=dom#token={daemon.token}')
                            await page.wait_for_function('window.smaWorkspace?.connected && window.smaQuota')
                            await page.evaluate(
                                '([url,tok])=>{smaQuota.setEndpoint(url,tok);return smaQuota.refresh();}',
                                [f'{quota_base}/quota/api/v1/summary', 'qtok'],
                            )
                            await page.locator('#quota-status-pill').wait_for(state='visible')
                            assert 'Claude Max 15%' in (await page.locator('#quota-status-pill').text_content() or '')
                            await page.locator('#quota-status-pill').click()
                            await page.locator('#quota-popover').wait_for(state='visible')
                            assert '5h-window' in (await page.locator('#quota-popover').text_content() or '')
                            # Existing footer controls must remain visible and unoccluded.
                            for selector in ('#agent-mode', '#highlight-toggle', '#take-control', '#renderer'):
                                assert await page.locator(selector).is_visible()
                            assert not errors, errors
                        finally:
                            await browser.close()
        finally:
            server.shutdown()
            server.server_close()

    asyncio.run(exercise())
