"""The current UI attaches to existing PTYs through a loopback-only facade."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from unittest.mock import Mock, patch

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, InvalidStatus

from supermonoagent.conversation_sources import private_file
from supermonoagent import frontend as frontend_module
from supermonoagent.frontend import Frontend, _load_local_workspaces, local_page_url
from supermonoagent.protocol import CAPABILITIES, OP_GROUP, OP_HELLO, OP_HELLO_OK, OP_PING, OP_PONG, OP_SESSIONS, pack, pack_json, unpack, unpack_json
from test_client_integration import isolated_host, subscribed, receive_op, barrier


async def wait_ui(page, expression, *, arg=None, timeout=30000):
    # Playwright's in-page RAF poll uses eval, which the production CSP forbids.
    deadline=asyncio.get_running_loop().time()+timeout/1000
    while asyncio.get_running_loop().time()<deadline:
        if await page.evaluate(expression,arg):
            return
        await asyncio.sleep(.02)
    raise AssertionError("UI condition timed out: "+expression)


@pytest.mark.parametrize("modern", [True, False])
def test_facade_preserves_existing_sessions_and_theme_support(modern):
    asyncio.run(_check_facade(modern))


async def _check_facade(modern):
    capabilities = {**CAPABILITIES, "window_themes": modern, "conpty_paste": modern}
    with tempfile.TemporaryDirectory() as directory, patch.dict(CAPABILITIES, capabilities, clear=True):
        async with isolated_host() as (daemon, _direct, _relay):
            window = daemon.hub.open_window("Existing agent", owner=daemon.token)
            session = daemon.hub.open_cli(window.id, "cmd")
            async with serve(daemon.handle_socket, "127.0.0.1", 0, process_request=daemon.serve_http) as backend:
                base = f"http://127.0.0.1:{backend.sockets[0].getsockname()[1]}"
                theme_file = Path(directory) / "themes.json"
                frontend = Frontend(base, theme_file)
                async with serve(frontend.handler, "127.0.0.1", 0, process_request=frontend.serve_http) as server:
                    url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws"
                    async with subscribed(url, [session.id]) as left, subscribed(url, [session.id]) as right:
                        await left.send(pack_json(OP_GROUP, {"action": "tab-theme", "window": window.id, "theme": "blue"}))
                        state = unpack_json(await receive_op(right, OP_SESSIONS))
                        assert state["windows"][0]["tab_theme"] == "blue"
                        assert window.tab_theme == ("blue" if modern else "")
                        if not modern:
                            assert json.loads(theme_file.read_text())[window.id] == "blue"
                        session.pty.inbox.put(b"unchanged\x1b[31m bytes\x1b[0m\r\n")
                        output = await receive_op(right, 3)
                        assert output == session.id.encode() + b"\0unchanged\x1b[31m bytes\x1b[0m\r\n"
                        await barrier(left)
                        if not modern:
                            from supermonoagent.protocol import pack
                            await left.send(pack(17, session.id.encode()+b"\0\x1b[200~a\rb\x1b[201~"))
                            await barrier(left)
                            import sys
                            assert session.pty.written == (b"a\nb" if sys.platform == "win32" else b"\x1b[200~a\rb\x1b[201~")
                    assert list(daemon.hub.sessions) == [session.id]
                    assert session.pty.inbox.empty()


def test_existing_frontend_is_reused_without_spawning_another_daemon():
    with patch("supermonoagent.frontend.port_open", return_value=True), patch(
        "supermonoagent.frontend.health", return_value={"role": "frontend", "backend": "http://127.0.0.1:6769", "revision": "test-ui"}
    ), patch("supermonoagent.frontend.revision", return_value="test-ui"), patch("supermonoagent.frontend.subprocess.Popen") as spawn:
        assert local_page_url("http://127.0.0.1:6769/workspace") == "http://127.0.0.1:6771/workspace?direct=1"
        spawn.assert_not_called()


def test_frontend_does_not_reuse_a_different_owner_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    owner = tmp_path / 'isolated' / 'token'
    owner.parent.mkdir()
    owner.write_text('private-owner-fixture', encoding='utf-8')
    backend = 'http://127.0.0.1:9123'
    launched = False

    def running(_host, port):
        return port == 6771 or launched and port == 6772

    def health(url):
        owner_id = 'other-owner' if url.endswith(':6771') else hashlib.sha256(str(owner.resolve()).encode()).hexdigest()[:16]
        return {'role': 'frontend', 'backend': backend, 'revision': 'test-ui', 'owner_token_file_id': owner_id}

    def spawn(command, **_options):
        nonlocal launched
        assert command[-2:] == ['--owner-token-file', str(owner.resolve())]
        assert 'private-owner-fixture' not in ' '.join(command)
        launched = True

    with patch('supermonoagent.frontend.port_open', side_effect=running), patch(
        'supermonoagent.frontend.health', side_effect=health,
    ), patch('supermonoagent.frontend.revision', return_value='test-ui'), patch('supermonoagent.frontend.subprocess.Popen', side_effect=spawn) as start:
        assert local_page_url(backend + '/workspace', owner_token_file=owner) == 'http://127.0.0.1:6772/workspace?direct=1'
        assert local_page_url(backend + '/workspace', owner_token_file=owner) == 'http://127.0.0.1:6772/workspace?direct=1'
        assert start.call_count == 1


def test_facade_rejects_nonlocal_backends(tmp_path):
    for url in ("http://example.com", "https://127.0.0.1", "http://user:password@127.0.0.1", "http://127.0.0.1/ws"):
        with pytest.raises(ValueError):
            Frontend(url, tmp_path / "themes.json")


def _private_text(path, text):
    path.write_text(text, encoding='utf-8')
    private_file(path)
    return path


def _initial_workspaces(tmp_path, port):
    owner = _private_text(tmp_path / 'owner-secondary', 'fixture-secondary-credential')
    entry = {'id': 'workbench', 'name': 'Local workbench', 'port': port, 'owner_token_file': owner.name}
    manifest = _private_text(tmp_path / 'workspaces.json', json.dumps([entry]))
    return entry, manifest


def test_registered_local_workspace_is_same_origin_and_routes_its_private_credential(tmp_path):
    async def run():
        primary_token = 'fixture-primary-credential'
        secondary_token = 'fixture-secondary-credential'
        relay_default = _private_text(tmp_path / 'relay-default', 'fixture-primary-relay-default')
        primary_file = _private_text(tmp_path / 'owner-primary', primary_token)
        observed = {'primary': [], 'secondary': []}

        def backend(label, expected):
            async def handler(socket):
                frame = await socket.recv()
                op, body = unpack(frame)
                assert op == OP_HELLO and unpack_json(body)['token'] == expected
                assert socket.request.path == '/ws'
                observed[label].append(frame)
                state = {'windows': [], 'marker': label, 'capabilities': {'window_themes': True},
                         'default_token': expected, 'service': {'owner_authenticated': True,
                                                                'default_relay_token': expected}}
                await socket.send(pack_json(OP_HELLO_OK, state))
                async for frame in socket:
                    observed[label].append(frame)
                    op, data = unpack(frame)
                    if op == OP_PING:
                        await socket.send(pack(OP_PONG, data))
            return handler

        async with serve(backend('primary', primary_token), '127.0.0.1', 0) as primary, \
                serve(backend('secondary', secondary_token), '127.0.0.1', 0) as secondary:
            primary_base = f'http://127.0.0.1:{primary.sockets[0].getsockname()[1]}'
            second_port = secondary.sockets[0].getsockname()[1]
            _, manifest = _initial_workspaces(tmp_path, second_port)
            frontend = Frontend(primary_base, tmp_path / 'themes.json', default_token_file=relay_default,
                                owner_token_file=primary_file, local_workspaces_file=manifest)
            frontend.allowed_origins = ['https://foreign.invalid', 'http://127.0.0.1:9393']
            async with serve(frontend.handler, '127.0.0.1', 0, process_request=frontend.serve_http) as service:
                authority = f'127.0.0.1:{service.sockets[0].getsockname()[1]}'
                origin = f'http://{authority}'
                path = '/__local-workspaces/workbench/ws'
                ws = f'ws://{authority}{path}'
                opener = build_opener(ProxyHandler({}))

                def catalog(headers):
                    try:
                        with opener.open(Request(origin + '/__local-workspaces', headers=headers), timeout=4) as reply:
                            return reply.status, reply.read()
                    except HTTPError as error:
                        return error.code, b''

                code, content = await asyncio.to_thread(catalog, {'Sec-Fetch-Site': 'same-origin'})
                assert code == 200 and json.loads(content) == {'primary_backend': frontend.backend, 'workspaces': [{
                    'id': 'workbench', 'name': 'Local workbench', 'backend': f'ws://127.0.0.1:{second_port}/ws', 'path': path}]}
                assert secondary_token.encode() not in content and b'owner_token_file' not in content
                for headers in ({}, {'Sec-Fetch-Site': 'cross-site'},
                                {'Origin': 'https://foreign.invalid', 'Sec-Fetch-Site': 'same-origin'},
                                {'Host': '127.0.0.1:9393', 'Origin': 'http://127.0.0.1:9393'}):
                    assert (await asyncio.to_thread(catalog, headers))[0] == 403
                for endpoint, offered, response in ((ws, None, 403), (ws, 'https://foreign.invalid', 403),
                        (ws + '?port=1', origin, 403), (ws.replace('workbench', 'unknown'), origin, 404)):
                    with pytest.raises(InvalidStatus) as error:
                        async with connect(endpoint, origin=offered):
                            pass
                    assert error.value.response.status_code == response
                for invalid in ('{"op":"login","password":"fixture"}',
                                pack_json(OP_HELLO, {'token': primary_token}),
                                pack_json(OP_HELLO, {'account': 'fixture'})):
                    async with connect(ws, origin=origin) as socket:
                        await socket.send(invalid)
                        with pytest.raises(ConnectionClosed) as error:
                            await socket.recv()
                        assert error.value.rcvd.code == 4001
                with patch('supermonoagent.frontend.FIRST_FRAME_S', 0.05):
                    for slow_endpoint in (ws, f'ws://{authority}/ws'):
                        async with connect(slow_endpoint, origin=origin) as socket:
                            with pytest.raises(ConnectionClosed) as error:
                                await socket.recv()
                            assert error.value.rcvd.code == 1013
                assert not observed['primary'] and not observed['secondary']

                async with connect(ws, origin=origin) as socket:
                    await socket.send(pack_json(OP_HELLO, {'token': '', 'multiplex': True}))
                    state = unpack_json(await receive_op(socket, OP_HELLO_OK))
                    assert state['marker'] == 'secondary'
                    assert 'default_token' not in state and 'default_relay_token' not in state['service']
                    await socket.send(pack(OP_PING, b'secondary-only'))
                    assert await receive_op(socket, OP_PONG) == b'secondary-only'
                    await socket.send(pack_json(OP_HELLO, {'token': primary_token}))
                    with pytest.raises(ConnectionClosed) as error:
                        await socket.recv()
                    assert error.value.rcvd.code == 4001
                assert len(observed['secondary']) == 2 and not observed['primary']

                async with connect(f'ws://{authority}/ws', origin=origin) as socket:
                    await socket.send(pack_json(OP_HELLO, {'token': primary_token, 'multiplex': True}))
                    state = unpack_json(await receive_op(socket, OP_HELLO_OK))
                    assert state['marker'] == 'primary'
                    assert state['service']['default_relay_token'] == 'fixture-primary-relay-default'
            await frontend.close_updates()
    asyncio.run(run())


def test_local_workspace_manifest_rejects_duplicate_and_open_routes(tmp_path):
    primary = 'http://127.0.0.1:9123'
    primary_key = _private_text(tmp_path / 'owner-primary', 'fixture-primary-key')
    entry, manifest = _initial_workspaces(tmp_path, 9124)
    for invalid in ([dict(entry, port=9123)], [dict(entry, owner_token_file=primary_key.name)],
                    [entry, dict(entry, id='other')], [entry, dict(entry, port=9125)],
                    [dict(entry, host='localhost')], [dict(entry, id='../workspace')], [dict(entry, port=True)]):
        manifest.write_text(json.dumps(invalid), encoding='utf-8')
        with pytest.raises(ValueError, match='Local workspace configuration'):
            _load_local_workspaces(manifest, primary, primary_key)


def test_frontend_reuses_only_matching_local_workspace_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    primary = 'http://127.0.0.1:9123'
    primary_key = _private_text(tmp_path / 'owner-primary', 'fixture-primary-key')
    entry, manifest = _initial_workspaces(tmp_path, 9124)
    old, _ = _load_local_workspaces(manifest, primary, primary_key)
    manifest.write_text(json.dumps([dict(entry, name='Updated')]), encoding='utf-8')
    new, _ = _load_local_workspaces(manifest, primary, primary_key)
    assert new != old
    launched = False

    def running(_host, port):
        return port == 6771 or launched and port == 6772

    def health(url):
        return {'role': 'frontend', 'backend': primary, 'revision': 'test-ui',
                'owner_token_file_id': hashlib.sha256(str(primary_key.resolve()).encode()).hexdigest()[:16],
                'local_workspaces_id': old if url.endswith(':6771') else new}

    def spawn(command, **_options):
        nonlocal launched
        assert command[-2:] == ['--local-workspaces-file', str(manifest)]
        assert 'fixture-secondary-credential' not in ' '.join(command)
        launched = True

    args = {'owner_token_file': primary_key, 'local_workspaces_file': manifest}
    with patch('supermonoagent.frontend.port_open', side_effect=running), patch(
        'supermonoagent.frontend.health', side_effect=health,
    ), patch('supermonoagent.frontend.revision', return_value='test-ui'), patch(
        'supermonoagent.frontend.subprocess.Popen', side_effect=spawn,
    ) as start:
        assert local_page_url(primary + '/workspace', **args) == 'http://127.0.0.1:6772/workspace?direct=1'
        assert local_page_url(primary + '/workspace', **args) == 'http://127.0.0.1:6772/workspace?direct=1'
        assert start.call_count == 1


def dynamic_fixture(tmp_path, monkeypatch):
    backend = 'http://127.0.0.1:9123'
    feed = 'https://updates.example.invalid/manifest.json'
    updates = tmp_path / 'updates'
    processes, servers = [], {}
    build = {'id': 'exe-build-1'}
    slots = {'full': True}
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(frontend_module, 'port_open', lambda host, port: slots['full'])
    monkeypatch.setattr(frontend_module, 'health', lambda url: {'role': 'foreign'})
    monkeypatch.setattr(frontend_module, 'revision', lambda: 'fixture-revision')
    monkeypatch.setattr(frontend_module, '_dynamic_runtime_id', lambda: build['id'])
    monkeypatch.setattr(frontend_module, 'dynamic_health', lambda port: servers[port])

    def spawn(argv, **options):
        assert argv[argv.index('--port') + 1] == '0' and options['stdout'] == frontend_module.subprocess.PIPE
        instance = argv[argv.index('--readiness-id') + 1]
        pid, port = 7000 + len(processes), 24000 + len(processes)
        endpoint = {'pid': pid, 'port': port, 'instance': instance}
        process = Mock(pid=pid, stdout=BytesIO((json.dumps(endpoint) + '\n').encode()))
        process.poll.return_value = None
        processes.append(process)
        servers[port] = {**endpoint, 'ok': True, 'role': 'frontend', 'backend': backend,
            'revision': 'fixture-revision', 'update_feed': feed, 'update_root_id': frontend_module._path_id(updates),
            'owner_token_file_id': frontend_module._path_id(tmp_path / '.supermonoagent/token'),
            'local_workspaces_id': None, 'runtime_id': build['id']}
        return process

    monkeypatch.setattr(frontend_module.subprocess, 'Popen', spawn)
    args = {'update_feed': feed, 'update_root': str(updates)}
    return lambda: local_page_url(backend + '/workspace?ui=fixture', **args), processes, servers, build, slots


def test_saturated_frontend_falls_back_and_reuses_the_same_private_endpoint(tmp_path, monkeypatch):
    launch, processes, _, _, slots = dynamic_fixture(tmp_path, monkeypatch)
    assert launch() == 'http://127.0.0.1:24000/workspace?ui=fixture&direct=1'
    slots['full'] = False
    assert launch() == 'http://127.0.0.1:24000/workspace?ui=fixture&direct=1'
    assert len(processes) == 1
    processes[0].terminate.assert_not_called()
    processes[0].kill.assert_not_called()
    saved = (tmp_path / '.supermonoagent/frontend-endpoints/endpoints.json').read_text(encoding='ascii')
    assert str(tmp_path) not in saved and 'updates.example.invalid' not in saved


@pytest.mark.parametrize('field,value', [('pid', -1), ('port', -1), ('instance', 'stale'),
    ('backend', 'http://127.0.0.1:9124'), ('revision', 'old'), ('runtime_id', 'other-exe'),
    ('update_root_id', 'other-root'), ('update_feed', 'other-feed'), ('local_workspaces_id', 'other-routes'),
    ('owner_token_file_id', 'other-owner')])
def test_dynamic_registry_rejects_wrong_listener_and_keeps_all_processes(tmp_path, monkeypatch, field, value):
    launch, processes, servers, _, _ = dynamic_fixture(tmp_path, monkeypatch)
    assert ':24000/' in launch()
    servers[24000][field] = value
    assert ':24001/' in launch()
    assert len(processes) == 2
    for process in processes:
        process.terminate.assert_not_called()
        process.kill.assert_not_called()


def test_dynamic_registry_never_crosses_frozen_builds_with_same_ui(tmp_path, monkeypatch):
    launch, processes, _, build, _ = dynamic_fixture(tmp_path, monkeypatch)
    assert ':24000/' in launch()
    build['id'] = 'exe-build-2'
    assert ':24001/' in launch()
    assert len(processes) == 2


def test_simultaneous_dynamic_starts_share_one_published_endpoint(tmp_path, monkeypatch):
    launch, processes, _, _, _ = dynamic_fixture(tmp_path, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(launch)
        second = pool.submit(launch)
        assert first.result(20) == second.result(20)
    assert len(processes) == 1


def test_wrong_dynamic_readiness_pid_does_not_publish_endpoint(tmp_path, monkeypatch):
    launch, _, _, _, _ = dynamic_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(frontend_module.sys, 'frozen', True, raising=False)
    process = Mock(pid=80)

    def spawn(argv, **options):
        instance = argv[argv.index('--readiness-id') + 1]
        process.stdout = BytesIO((json.dumps({'pid': 81, 'port': 24000, 'instance': instance}) + '\n').encode())
        return process

    monkeypatch.setattr(frontend_module.subprocess, 'Popen', spawn)
    with pytest.raises(ValueError, match='did not start'):
        launch()
    assert not (tmp_path / '.supermonoagent/frontend-endpoints/endpoints.json').exists()
    process.terminate.assert_not_called()
    process.kill.assert_not_called()


def test_current_ui_automatically_opens_existing_windows():
    playwright = pytest.importorskip("playwright.async_api")
    edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    if not edge.exists():
        pytest.skip("Local Edge is required")
    asyncio.run(_check_browser(playwright, edge))


async def _check_browser(playwright, edge):
    with tempfile.TemporaryDirectory() as directory, patch("supermonoagent.ui_updates.fetch_manifest", side_effect=OSError("Isolated update feed offline")):
        async with isolated_host() as (daemon, _direct, _relay):
            sessions = []
            for title in ("Existing Kimi", "Existing Codex"):
                window = daemon.hub.open_window(title, owner=daemon.token)
                sessions.append(daemon.hub.open_cli(window.id, "cmd"))
            resizes = []
            sessions[1].pty.resize = lambda cols, rows: resizes.append((cols, rows))
            async with serve(daemon.handle_socket, "127.0.0.1", 0, process_request=daemon.serve_http) as backend:
                frontend = Frontend(f"http://127.0.0.1:{backend.sockets[0].getsockname()[1]}", Path(directory) / "themes.json")
                async with serve(frontend.handler, "127.0.0.1", 0, process_request=frontend.serve_http) as server, subscribed(_direct, [sessions[1].id]) as native:
                    await native.send(pack_json(5, {"session": sessions[1].id, "cols": 77, "rows": 44, "take_control": True}))
                    await barrier(native)
                    async with playwright.async_playwright() as runtime:
                        browser = await runtime.chromium.launch(executable_path=str(edge), headless=True)
                        try:
                            page = await browser.new_page()
                            await page.goto(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/workspace?direct=1#token={daemon.token}")
                            await wait_ui(page,"window.smaWorkspace?.connected && smaWorkspace.panes.size === 2")
                            assert await page.locator(".tab").count() == 2
                            assert json.loads(await page.evaluate("smaWorkspace.activeSession")) == ["local", sessions[0].id]
                            assert {tuple(json.loads(key)) for key in await page.evaluate("[...smaWorkspace.panes.keys()]")} == {("local", session.id) for session in sessions}
                            await page.evaluate("id=>smaWorkspace.openSession(id)", sessions[1].id)
                            await wait_ui(page,"smaWorkspace.controls[smaWorkspace.activeSession]?.owner === true", timeout=2000)
                            await page.set_viewport_size({"width": 1440, "height": 900})
                            await wait_ui(page,"""() => {
                                const term=smaWorkspace.terminal, size=smaWorkspace.controls[smaWorkspace.activeSession],pane=smaWorkspace.panes.get(smaWorkspace.activeSession),desired=pane.fit.proposeDimensions();
                                return innerWidth===1440 && !pane.resizeRequest && size?.owner && term.cols===size.cols && term.rows===size.rows && term.cols===desired.cols && term.rows===desired.rows;
                            }""", timeout=2000)
                            final_size = tuple(await page.evaluate("[smaWorkspace.terminal.cols,smaWorkspace.terminal.rows]"))
                            assert (sessions[1].cols, sessions[1].rows) == final_size

                            def assert_size_bounce(pair):
                                temporary, final = pair
                                assert final == (sessions[1].cols, sessions[1].rows)
                                changes = [temporary[index] != final[index] for index in (0, 1)]
                                assert sum(changes) == 1
                                changed = changes.index(True)
                                assert abs(temporary[changed] - final[changed]) == 1

                            async def wait_for_resize_count(count):
                                async with asyncio.timeout(3):
                                    while len(resizes) < count:
                                        await asyncio.sleep(0.01)

                            await wait_ui(page,"(()=>{const p=smaWorkspace.panes.get(smaWorkspace.activeSession);return !p.redrawTimer&&!p.resizeRequest&&!p.redrawAfterReplay;})()")
                            before = len(resizes)
                            pane = page.locator(".pane").filter(has=page.locator(".pane-title", has_text="Existing Codex"))
                            await pane.get_by_role("button", name="强制后台终端全量重绘").click()
                            await wait_for_resize_count(before + 2)
                            await wait_ui(page,"!smaWorkspace.panes.get(smaWorkspace.activeSession)?.resizeRequest")
                            assert len(resizes[before:]) <= 3
                            assert_size_bounce(resizes[before:][-2:])

                            await wait_ui(page,"(()=>{const p=smaWorkspace.panes.get(smaWorkspace.activeSession);return !p.redrawTimer&&!p.resizeRequest&&!p.redrawAfterReplay;})()")
                            await page.evaluate("id=>smaWorkspace.closeView(id)", sessions[1].id)
                            before = len(resizes)
                            await page.evaluate("id=>smaWorkspace.openSession(id)", sessions[1].id)
                            await wait_for_resize_count(before + 2)
                            await wait_ui(page,"!smaWorkspace.panes.get(smaWorkspace.activeSession)?.resizeRequest")
                            assert len(resizes[before:]) <= 3
                            assert_size_bounce(resizes[before:][-2:])
                            await page.close()
                            assert set(daemon.hub.sessions) == {s.id for s in sessions}
                        finally:
                            await browser.close()
