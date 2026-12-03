"""Empty desktop workspace creation through the real protocol and a test-owned driver."""
import asyncio
import json
from urllib.parse import urlsplit

import pytest
from websockets.asyncio.server import serve

from supermonoagent.conversation_sources import private_file
from supermonoagent.frontend import Frontend
from supermonoagent.protocol import unpack_json
from test_client_integration import isolated_host
from test_managed_conversation import FakeDriver
from test_workspace_profile_rooms import EDGE, fixture, run


@pytest.mark.parametrize('scenario', ['confirmed', 'lost_receipt', 'changed_scope'])
def test_empty_native_workspace_recorded_creation(tmp_path, monkeypatch, scenario):
    first = tmp_path / 'first'
    second = tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    directories = [str(first)]
    monkeypatch.setattr('supermonoagent.pty.default_cwd', lambda: directories[0])
    run(lambda playwright: check_creation(playwright, directories, second, scenario))


async def check_creation(playwright, directories, second, scenario):
    from playwright.async_api import expect

    async with isolated_host() as (daemon, _, _):
        launches, records, raw_commands = [], [], []
        first_response = asyncio.Event()
        group = daemon.hub.ensure_owner(daemon.token).id
        assert not daemon.hub.sessions
        original = daemon._op

        async def readiness(provider, _binary):
            return {'provider': provider, 'state': 'available',
                    'version': '0.167.0' if provider == 'codex' else '2.1.310'}

        def driver(provider, cwd, binding, emit, can_send, **options):
            launches.append((provider, cwd, binding['session_id']))
            return FakeDriver(provider, cwd, binding, emit, can_send, **options)

        async def observe(client, op, payload):
            if op in (6, 17):
                raw_commands.append(op)
            request = unpack_json(payload) if op == 24 else None
            action = request.get('action') if request else None
            if action in ('managed_workspace_status', 'create_managed_workspace'):
                records.append((action, dict(request['params'])))
            response = await original(client, op, payload)
            if action == 'create_managed_workspace' and not first_response.is_set():
                first_response.set()
                if scenario == 'lost_receipt':
                    return [], None
            return response

        daemon.managed.driver_factory = driver
        daemon.managed._probe_provider = readiness
        daemon._op = observe
        async with serve(daemon.handle_socket, '127.0.0.1', 0, process_request=daemon.serve_http) as server:
            async with playwright.async_playwright() as runtime:
                browser = await runtime.chromium.launch(executable_path=str(EDGE), headless=True)
                try:
                    page = await browser.new_page(viewport={'width': 960, 'height': 760})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    port = server.sockets[0].getsockname()[1]
                    url = f'http://127.0.0.1:{port}/workspace?shell=desktop&direct=1&renderer=dom#token={daemon.token}'
                    await page.goto(url)
                    await page.wait_for_function('() => smaWorkspace.activeHost?.connected')
                    await expect(page.locator('#empty-recorded')).to_be_hidden()
                    assert not records and not launches
                    await page.goto(url.replace('#token=', '&native_window=owned-journal-window#token='))
                    await expect(page.locator('#empty-recorded')).to_be_visible()
                    await expect(page.locator('#empty-new')).to_be_enabled()
                    await page.locator('#empty-recorded').click()
                    chooser = page.get_by_role('dialog', name='新建可采集会话')
                    await expect(chooser.get_by_text('启动目录：'+directories[0], exact=True)).to_be_visible()
                    await chooser.get_by_role('button', name='选择 Codex').click()
                    assert records == [('managed_workspace_status', {'group': group})]
                    assert not launches and not daemon.hub.sessions
                    if scenario == 'changed_scope':
                        directories[0] = str(second)
                    await chooser.get_by_role('button', name='确认新建可采集会话').click()
                    await asyncio.wait_for(first_response.wait(), timeout=7)
                    initial = [params for action, params in records if action == 'create_managed_workspace'][0]
                    assert initial['group'] == group and initial['provider'] == 'codex'
                    assert len(initial['workspace_scope']) == 64 and initial['nonce']
                    if scenario == 'changed_scope':
                        await expect(chooser.get_by_role('status')).to_have_text('工作区配置已变化，请重新核对。')
                        assert not launches and not daemon.hub.sessions
                        await chooser.get_by_role('button', name='重新核对工作区').click()
                        await expect(chooser.get_by_text('启动目录：'+str(second), exact=True)).to_be_visible()
                        await chooser.get_by_role('button', name='选择 Codex').click()
                        assert not launches
                        await chooser.get_by_role('button', name='确认新建可采集会话').click()
                    if scenario == 'lost_receipt':
                        await chooser.get_by_role('button', name='关闭新建可采集会话').click()
                        await page.reload()
                        await page.locator('#app-menu-toggle').click()
                        await page.get_by_role('menuitem', name='新建可采集会话').click()
                        await expect(chooser.get_by_role('button', name='检查原创建结果')).to_be_visible()
                        assert [params for action, params in records if action == 'create_managed_workspace'] == [initial]
                        await chooser.get_by_role('button', name='检查原创建结果').click()
                    await expect(chooser).to_have_count(0)
                    await page.wait_for_function("() => smaWorkspace.activePane?.managedController?.snapshot().canSubmit")
                    assert len(launches) == 1 and len(daemon.hub.sessions) == 1
                    assert launches[0][0:2] == ('codex', directories[0])
                    assert await page.evaluate('smaWorkspace.activePane.raw') == launches[0][2]
                    submitted = [params for action, params in records if action == 'create_managed_workspace']
                    if scenario == 'lost_receipt':
                        assert submitted == [initial, initial]
                    elif scenario == 'changed_scope':
                        assert len(submitted) == 2
                        assert submitted[1]['nonce'] != initial['nonce']
                        assert submitted[1]['workspace_scope'] != initial['workspace_scope']
                    else:
                        assert submitted == [initial]
                    assert not raw_commands and not errors
                finally:
                    await browser.close()


def test_room_menu_creates_for_the_exact_local_workspace_with_another_tab_open(tmp_path, monkeypatch):
    monkeypatch.setattr('supermonoagent.pty.default_cwd', lambda: str(tmp_path))
    run(lambda playwright: check_room_menu(playwright, tmp_path))


async def check_room_menu(playwright, directory):
    from playwright.async_api import expect

    def write(name, text):
        path = directory / name
        path.write_text(text, encoding='utf-8')
        return private_file(path)

    async with fixture(playwright, per_host_state=True) as (browser, url, _, _, _, daemons, _, _, sessions):
        primary, target = daemons
        for window in list(target.hub.windows):
            target.hub.close_window(window)
        assert not target.hub.sessions
        primary_ids = set(primary.hub.sessions)
        primary_owner = write('primary-owner', primary.token)
        target_owner = write('recorded-owner', target.token)
        launches = []

        async def readiness(provider, _binary):
            return {'provider': provider, 'state': 'available',
                    'version': '0.167.0' if provider == 'codex' else '2.1.310'}

        def driver(provider, cwd, binding, emit, can_send, **options):
            launches.append(binding['session_id'])
            return FakeDriver(provider, cwd, binding, emit, can_send, **options)

        target.managed._probe_provider = readiness
        target.managed.driver_factory = driver
        async with serve(target.handle_socket, '127.0.0.1', 0, process_request=target.serve_http) as backend:
            port = backend.sockets[0].getsockname()[1]
            manifest = write('workspaces.json', json.dumps([{
                'id': 'recorded', 'name': '本机记录会话', 'port': port, 'owner_token_file': target_owner.name,
            }]))
            frontend = Frontend(f'http://{urlsplit(url).netloc}', directory / 'themes.json',
                                owner_token_file=primary_owner, local_workspaces_file=manifest, update_feed='')
            async with serve(frontend.handler, '127.0.0.1', 0, process_request=frontend.serve_http) as listener:
                origin = f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
                page = await browser.new_page(viewport={'width': 1200, 'height': 800})
                await page.goto(f'{origin}/workspace?shell=desktop&direct=1&renderer=dom&native_window=room-menu-test')
                await page.wait_for_function('() => smaWorkspace.activePane?.host.id === "local" && '
                                             'smaWorkspace.connections.get("local-workspace.recorded")?.connected')
                old_pane = await page.evaluate('smaWorkspace.activePane.raw')
                assert old_pane in {session.id for session in sessions[0]}
                await expect(page.locator('#empty-recorded')).to_be_hidden()
                await page.get_by_role('button', name='房间菜单 本机记录会话').click()
                await expect(page.get_by_role('menuitem', name='新增窗口', exact=True)).to_be_enabled()
                await page.get_by_role('menuitem', name='新建可采集会话', exact=True).click()
                chooser = page.get_by_role('dialog', name='新建可采集会话')
                label = chooser.get_by_text('目标工作区：本机记录会话', exact=True)
                await expect(label).to_be_visible()
                await expect(chooser.get_by_text('启动目录：'+str(directory), exact=True)).to_be_visible()
                await chooser.get_by_role('button', name='选择 Codex').click()
                await expect(label).to_be_visible()
                assert not launches and not target.hub.sessions
                assert set(primary.hub.sessions) == primary_ids
                await chooser.get_by_role('button', name='确认新建可采集会话').click()
                await expect(chooser).to_have_count(0)
                await page.wait_for_function('() => smaWorkspace.activePane?.host.id === "local-workspace.recorded" && '
                                             'smaWorkspace.activePane.managedController?.snapshot().canSubmit')
                assert len(launches) == 1 and set(target.hub.sessions) == set(launches)
                assert set(primary.hub.sessions) == primary_ids
                assert await page.evaluate('raw=>[...smaWorkspace.panes.values()].some(p=>p.host.id==="local" && p.raw===raw)', old_pane)
