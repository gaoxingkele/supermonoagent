"""Switching to an empty local workspace must suspend the previous terminal."""
import json
from contextlib import asynccontextmanager
import re
from urllib.parse import urlsplit

from playwright.async_api import expect
from websockets.asyncio.server import serve

from supermonoagent.conversation_sources import private_file
from supermonoagent.frontend import Frontend
from test_workspace_profile_rooms import eventually, fixture, run


def test_empty_workspace_blocks_previous_input_and_restores_split(tmp_path):
    run(lambda playwright: exercise_empty_workspace(playwright, tmp_path))


def test_secondary_local_workspace_recovers_after_initial_hello_timeout(tmp_path):
    @asynccontextmanager
    async def delayed_first_secondary(directory, backend, owner, manifest):
        frontend = Frontend(backend, directory / 'themes.json', owner_token_file=owner,
                            local_workspaces_file=manifest, update_feed='')
        first_secondary = True
        original = frontend.handler

        async def handler(client):
            nonlocal first_secondary
            if first_secondary and client.request.path == '/__local-workspaces/recorded/ws':
                first_secondary = False
                await client.close(code=1013, reason='Initial workspace HELLO timed out; reconnect to retry')
                return
            await original(client)

        async with serve(handler, '127.0.0.1', 0, process_request=frontend.serve_http) as listener:
            yield f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
        await frontend.close_updates()

    run(lambda playwright: exercise_empty_workspace(playwright, tmp_path, delayed_first_secondary))


@asynccontextmanager
async def source_frontend(directory, backend, owner, manifest):
    frontend = Frontend(backend, directory / 'themes.json', owner_token_file=owner,
                        local_workspaces_file=manifest, update_feed='')
    async with serve(frontend.handler, '127.0.0.1', 0, process_request=frontend.serve_http) as listener:
        yield f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'


async def exercise_empty_workspace(playwright, directory, frontend_context=source_frontend, *, baseline=False):
    def write(name, contents):
        path = directory / name
        path.write_text(contents, encoding='utf-8')
        return private_file(path)

    async with fixture(playwright, per_host_state=True) as (browser, url, _, _, _, daemons, _, _, sessions):
        primary, target = daemons
        for window in list(target.hub.windows):
            target.hub.close_window(window)
        assert not target.hub.sessions
        original_ids = [session.id for session in sessions[0]]
        assert all(not session.pty.written for session in sessions[0])
        primary_owner = write('primary-owner', primary.token)
        target_owner = write('recorded-owner', target.token)

        async with serve(target.handle_socket, '127.0.0.1', 0, process_request=target.serve_http) as backend:
            port = backend.sockets[0].getsockname()[1]
            manifest = write('workspaces.json', json.dumps([{
                'id': 'recorded', 'name': '本机记录会话', 'port': port, 'owner_token_file': target_owner.name,
            }]))
            backend_url = f'http://{urlsplit(url).netloc}'
            async with frontend_context(directory, backend_url, primary_owner, manifest) as origin:
                page = await browser.new_page(viewport={'width': 1250, 'height': 780})
                workspace_url = f'{origin}/workspace?shell=desktop&direct=1&renderer=dom&native_window=empty-focus-test'
                await page.goto(workspace_url)
                await page.wait_for_function('() => smaWorkspace.activePane?.ready && '
                                             'smaWorkspace.connections.get("local-workspace.recorded")?.connected')
                await page.evaluate('ids => ids.forEach(id => smaWorkspace.openHostSession("local", id, false))', original_ids)
                await page.locator('#split-horizontal').click()
                await expect(page.locator('#stage > .split')).to_be_visible()
                textarea = page.locator('#terminal-composer-text')
                await expect(textarea).to_be_editable()
                old_active = await page.evaluate('smaWorkspace.activePane.raw')
                tab_label = await page.locator('#tabs [aria-selected="true"]').get_attribute('aria-label')
                await expect(textarea).to_have_attribute('title', re.compile(re.escape(tab_label.removeprefix('切换到 '))))
                await textarea.fill('draft belongs to the original terminal')

                await page.get_by_role('button', name='切换到 本机记录会话', exact=True).click()
                # A delayed xterm onData from the suspended pane must not
                # become input to the old process after the selection changes.
                await page.evaluate('raw => [...smaWorkspace.panes.values()].find(p => p.raw === raw).term.input("stale-input")', old_active)
                if baseline:
                    previous = next(session for session in sessions[0] if session.id == old_active)
                    await eventually(lambda: previous.pty.written == b'stale-input')
                    await expect(page.locator('#empty-new')).to_be_hidden()
                    await expect(page.locator('#terminal-composer-dock')).to_be_visible()
                    await page.close()
                    return {'empty_controls': False, 'previous_terminal_received_stale_input': True}
                await expect(page.locator('#empty-new')).to_be_visible()
                await expect(page.locator('#terminal-composer-dock')).to_be_hidden()
                assert await page.evaluate('!smaWorkspace.activePane')
                assert all(not session.pty.written for session in sessions[0])
                assert set(primary.hub.sessions) == set(original_ids)

                restored_ui = await page.evaluate('smaWorkspace.captureUIState()')
                reloaded = await browser.new_page(viewport={'width': 1250, 'height': 780})
                await reloaded.add_init_script('sessionStorage.setItem("sma.workspace.activeHost", "local-workspace.recorded");'
                                               f'sessionStorage.setItem("sma.workspace.ui-state", {json.dumps(json.dumps(restored_ui))});')

                async def require_main_first(route):
                    await expect(reloaded.locator('#empty-new')).to_be_visible()
                    await reloaded.wait_for_function('() => smaWorkspace.connections.get("local")?.connected')
                    assert await reloaded.evaluate('!smaWorkspace.activePane')
                    await route.continue_()

                await reloaded.route('**/__local-workspaces', require_main_first)
                await reloaded.goto(workspace_url)
                await reloaded.wait_for_function('() => smaWorkspace.connections.get("local-workspace.recorded")?.connected')
                await expect(reloaded.locator('#empty-new')).to_be_visible()
                assert await reloaded.evaluate('!smaWorkspace.activePane')
                await reloaded.get_by_role('tab', name=tab_label, exact=True).click()
                await expect(reloaded.locator('#stage > .split')).to_be_visible()
                await reloaded.close()

                await page.get_by_role('tab', name=tab_label, exact=True).click()
                await expect(page.locator('#stage > .split')).to_be_visible()
                await expect(textarea).to_have_value('draft belongs to the original terminal')
                await page.get_by_role('button', name='切换到 本机记录会话', exact=True).click()
                await page.locator('#empty-new').click()
                await page.wait_for_function('() => smaWorkspace.activePane?.host.id === "local-workspace.recorded" && '
                                             'smaWorkspace.activePane.ready')
                assert len(target.hub.sessions) == 1
                assert all(not session.pty.written for session in sessions[0])
                await page.get_by_role('tab', name=tab_label, exact=True).click()
                await expect(page.locator('#stage > .split')).to_be_visible()
                await expect(textarea).to_have_value('draft belongs to the original terminal')
                active_session = next(session for session in sessions[0] if session.id == old_active)
                await page.evaluate('smaWorkspace.activePane.term.input("resumed-input")')
                await eventually(lambda: active_session.pty.written == b'resumed-input')
                assert all(not session.pty.written for session in sessions[0] if session is not active_session)
                await page.close()
                return {'empty_controls': True, 'previous_terminal_received_stale_input': False,
                        'draft_restored': True, 'split_restored': True, 'created_first_terminal': True,
                        'restored_terminal_accepts_input': True, 'empty_selection_restored': True}
