"""Desktop mode window clicks default to takeover across local and remote computers."""
import asyncio
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from test_client_integration import barrier, isolated_host, pack_json, receive_op, relay_uplink

EDGE = Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')


async def _claim_as_other(url, token, session_id, cols, rows):
    socket = await connect(url, additional_headers={'Authorization': 'Bearer ' + token})
    await socket.send(pack_json(1, {'token': token, 'multiplex': True, 'reliable': True}))
    await receive_op(socket, 2)
    await socket.send(pack_json(16, {'sessions': [session_id]}))
    await socket.send(pack_json(5, {'session': session_id, 'cols': cols, 'rows': rows, 'take_control': True}))
    await barrier(socket)
    return socket


def test_desktop_window_clicks_default_to_takeover_across_hosts():
    playwright = pytest.importorskip('playwright.async_api')
    if not EDGE.exists():
        pytest.skip('Local Edge required for desktop click takeover test')
    asyncio.run(_exercise(playwright))


async def _exercise(playwright):
    async with isolated_host() as (local, local_direct, relay), \
            isolated_host() as (remote, remote_direct, _unused):
        remote.token = remote.hub.default_owner = remote.hub.groups['default'].owner = 'remote-owner'
        local_win = local.hub.open_window('Local Desk', owner=local.token)
        local_session = local.hub.open_cli(local_win.id, 'cmd')
        remote_win = remote.hub.open_window('Remote Desk', owner=remote.token)
        remote_session = remote.hub.open_cli(remote_win.id, 'cmd')
        uplink = asyncio.create_task(relay_uplink(remote, relay, 'remote-room', 'remote'))
        others = []
        try:
            async with asyncio.timeout(5):
                while relay not in remote.relay_live:
                    await asyncio.sleep(0.01)
            others.append(await _claim_as_other(local_direct, local.token, local_session.id, 72, 28))
            others.append(await _claim_as_other(remote_direct, remote.token, remote_session.id, 68, 26))
            local_other = local_session.resize_owner
            remote_other = remote_session.resize_owner
            assert local_other is not None and remote_other is not None

            async with serve(local.handle_socket, '127.0.0.1', 0, process_request=local.serve_http) as server:
                base = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
                async with playwright.async_playwright() as runtime:
                    browser = await runtime.chromium.launch(executable_path=str(EDGE), headless=True)
                    try:
                        page = await browser.new_page(viewport={'width': 1440, 'height': 900})
                        errors = []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        saved = [{'id': 'remote-pc', 'name': 'Remote PC', 'code': 'remote-room', 'relay': relay}]
                        await page.add_init_script('''(() => {
                          localStorage.setItem('sma.workspace.hosts', %s);
                          sessionStorage.setItem('sma.workspace.host-token.remote-pc', 'remote-owner');
                        })()''' % json.dumps(json.dumps(saved)))
                        query = urlencode({'relay': relay, 'code': 'local-test', 'renderer': 'dom'})
                        await page.goto(f'{base}/workspace?{query}#token={local.token}')
                        await page.wait_for_function(
                            "smaWorkspace.connections.size===2 && [...smaWorkspace.connections.values()].every(h=>h.connected)"
                        )
                        await page.wait_for_function('smaWorkspace.panes.size===1 && smaWorkspace.terminal.cols===72')
                        # Initial load does not steal existing ownership before user clicks.
                        assert local_session.resize_owner == local_other
                        assert remote_session.resize_owner == remote_other

                        async def wait_owned():
                            await page.wait_for_function('''() => {
                                const w=smaWorkspace, p=w.activePane, c=w.controls[w.activeSession], d=p?.fit.proposeDimensions();
                                return c?.owner===true && !p.resizeRequest && d && c.cols===d.cols && c.rows===d.rows;
                            }''', timeout=4000)

                        # 1. Clicking local window in sidebar takes over.
                        await page.locator('#tree .session-open').filter(has_text='Local Desk').click()
                        await wait_owned()
                        assert local_session.resize_owner != local_other

                        # 2. Clicking remote window in sidebar takes over.
                        await page.locator('#tree .session-open').filter(has_text='Remote Desk').click()
                        await wait_owned()
                        assert remote_session.resize_owner != remote_other

                        # 3. Reclaim remote from another client, then click pane directly in split view.
                        await page.evaluate("smaWorkspace.split('horizontal')")
                        await others[1].send(pack_json(5, {'session': remote_session.id, 'cols': 64, 'rows': 24, 'take_control': True}))
                        await barrier(others[1])
                        await page.wait_for_function(
                            'sid=>smaWorkspace.controls[JSON.stringify(["remote-pc",sid])]?.owner===false',
                            arg=remote_session.id,
                        )
                        remote_pane = page.locator('.pane').filter(has=page.locator('.pane-title', has_text='Remote Desk'))
                        await remote_pane.locator('.terminal-screen').click()
                        await wait_owned()
                        assert remote_session.resize_owner != remote_other

                        # 4. Reclaim local from another client, then pick it from overflow menu.
                        await others[0].send(pack_json(5, {'session': local_session.id, 'cols': 66, 'rows': 25, 'take_control': True}))
                        await barrier(others[0])
                        await page.wait_for_function(
                            'sid=>smaWorkspace.controls[JSON.stringify(["local",sid])]?.owner===false',
                            arg=local_session.id,
                        )
                        await page.locator('#tabs-overflow-toggle').click()
                        await page.locator('#tabs-overflow-menu .tab-picker-row').filter(has_text='Local Desk').click()
                        await wait_owned()
                        assert local_session.resize_owner != local_other

                        # 5. Narrow phone browser (without shell=desktop) must NOT steal ownership on click.
                        mobile_web = await browser.new_page(viewport={'width': 390, 'height': 844})
                        mobile_web.on('pageerror', lambda error: errors.append(str(error)))
                        await mobile_web.goto(f'{base}/workspace?direct=1&renderer=dom#token={local.token}')
                        await mobile_web.wait_for_function('window.smaWorkspace?.connected && smaWorkspace.panes.size===1')
                        desktop_owner = local_session.resize_owner
                        desktop_grid = (local_session.cols, local_session.rows)
                        await mobile_web.locator('#tabs [role="tab"]').filter(has_text='Local Desk').click()
                        await mobile_web.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
                        await asyncio.sleep(0.15)
                        assert local_session.resize_owner == desktop_owner
                        assert (local_session.cols, local_session.rows) == desktop_grid
                        await mobile_web.close()

                        # 6. Narrow desktop shell (?shell=desktop) still defaults to takeover on click.
                        narrow_desktop = await browser.new_page(viewport={'width': 500, 'height': 800})
                        narrow_desktop.on('pageerror', lambda error: errors.append(str(error)))
                        await narrow_desktop.goto(f'{base}/workspace?direct=1&shell=desktop&renderer=dom#token={local.token}')
                        await narrow_desktop.wait_for_function('window.smaWorkspace?.connected && smaWorkspace.panes.size===1')
                        await narrow_desktop.locator('#tabs [role="tab"]').filter(has_text='Local Desk').click()
                        await narrow_desktop.wait_for_function(
                            '()=>smaWorkspace.controls[smaWorkspace.activeSession]?.owner===true',
                            timeout=4000,
                        )
                        assert local_session.resize_owner != desktop_owner
                        await narrow_desktop.close()

                        assert not errors, errors
                    finally:
                        await browser.close()
        finally:
            uplink.cancel()
            for socket in others:
                await socket.close()
