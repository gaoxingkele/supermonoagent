"""Render both shipped UI assets against an isolated daemon and fake analysis."""
import json
from urllib.parse import quote

from websockets.asyncio.server import serve

from supermonoagent import web
from test_client_integration import isolated_host
from test_coordinator_service import FakeProvider
from test_ui_update_publisher import ROOT, release
from test_workspace_profile_rooms import EDGE, run


def test_desktop_analysis_and_packaged_android_readback(tmp_path, monkeypatch):
    provider = FakeProvider()
    provider.release.set()
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: provider)
    for key, value in {
        'SUPERMONO_COORDINATOR': '1',
        'SUPERMONO_COORDINATOR_PROJECT': str(tmp_path),
        'SUPERMONO_COORDINATOR_MODEL': 'fixture',
        'SUPERMONO_COORDINATOR_GEMINI_KEY': 'fixture-key',
    }.items():
        monkeypatch.setenv(key, value)
    run(lambda playwright: check_clients(playwright, tmp_path, provider))


async def check_clients(playwright, project, provider):
    from playwright.async_api import expect

    mobile_assets = release.files_for_platform(ROOT, 'android', 'https://fixture.invalid')
    async with isolated_host() as (daemon, _, _):
        windows = []
        for title in ('Fixture Alpha', 'Fixture Beta'):
            window = daemon.hub.open_window(title=title, owner=daemon.token)
            windows.append(window)
            daemon.hub.open_cli(window.id, 'cmd', str(project))

        async def http(connection, request):
            asset = request.path.partition('?')[0].lstrip('/')
            if asset in mobile_assets:
                mime = 'text/css' if asset.endswith('.css') else (
                    'text/html' if asset.endswith('.html') else
                    'application/json' if asset.endswith('.json') else 'text/javascript')
                return web.text_response(connection, 200, mobile_assets[asset].decode('utf-8'), mime)
            return await daemon.serve_http(connection, request)

        async with serve(daemon.handle_socket, '127.0.0.1', 0, process_request=http) as server:
            origin = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            workspace = origin+'/workspace?direct=1&renderer=dom#token='+quote(daemon.token)
            mobile = origin+'/mobile/index.html#'+quote(json.dumps({
                'endpoint': origin, 'token': daemon.token, 'renderer': 'dom',
            }))
            async with playwright.async_playwright() as runtime:
                browser = await runtime.chromium.launch(executable_path=str(EDGE))
                try:
                    desktop_errors, phone_errors = [], []
                    desktop = await browser.new_page(viewport={'width': 1100, 'height': 720})
                    desktop.on('pageerror', lambda error: desktop_errors.append(str(error)))
                    desk_panel = desktop.locator('.sma-coordinator')
                    await desktop.goto(workspace)
                    await desktop.locator('#app-menu-toggle').click()
                    await expect(desktop.locator('#menu-coordinator-agy')).to_be_hidden()
                    await desktop.locator('#menu-coordinator').click()
                    await expect(desk_panel).to_be_visible()
                    await expect(desk_panel.get_by_role('button', name='打开 Fixture Alpha')).to_be_visible()
                    await desk_panel.locator('form select').first.select_option('question')
                    await desk_panel.locator('textarea').fill('Inspect the synthetic fixtures')
                    await desk_panel.locator('button[type=submit]').click()
                    await expect(desk_panel.locator('pre')).to_be_visible()
                    reviewed = json.loads(await desk_panel.locator('pre').text_content())
                    assert reviewed['question'] == 'Inspect the synthetic fixtures'
                    assert len(reviewed['evidence']) == 2 and not provider.requests
                    await desk_panel.locator('section[aria-label="发送确认"] button').click()
                    await expect(desk_panel.get_by_text('Synthetic result.', exact=True)).to_be_visible()
                    assert provider.requests == [reviewed]

                    phone = await browser.new_page(viewport={'width': 360, 'height': 680},
                                                   is_mobile=True, has_touch=True)
                    phone.on('pageerror', lambda error: phone_errors.append(str(error)))
                    await phone.goto(mobile)
                    await phone.wait_for_function('window.MobileTerminal?.ready')
                    await phone.locator('#options').tap()
                    await phone.locator('#mobile-coordinator').tap()
                    mobile_panel = phone.locator('.sma-coordinator')
                    await expect(mobile_panel.get_by_text('Synthetic result.', exact=True)).to_be_visible()
                    await expect(mobile_panel.locator('form')).to_be_hidden()
                    assert await mobile_panel.evaluate('panel=>panel.scrollWidth<=panel.clientWidth')
                    await mobile_panel.locator('article').get_by_role(
                        'button', name='打开 Fixture Beta').tap()
                    await expect(mobile_panel).to_have_count(0)
                    assert provider.requests == [reviewed]

                    await phone.locator('#options').tap()
                    await phone.locator('#mobile-coordinator').tap()
                    await expect(mobile_panel.get_by_text('Synthetic result.', exact=True)).to_be_visible()
                    daemon.hub.close_window(windows[0].id)
                    for panel in (desk_panel, mobile_panel):
                        await expect(panel.get_by_role('status')).to_contain_text('分析已过期')
                        await expect(panel.get_by_text('Synthetic result.', exact=True)).to_have_count(0)
                    assert provider.requests == [reviewed]

                    (daemon.log_state_dir/'coordinator.disabled').touch()
                    await desktop.goto(workspace.replace('#token=', '&disabled=1#token='))
                    await expect(desktop.locator('#menu-coordinator')).to_be_hidden()
                    await desktop.evaluate("""() => {
                      window.agyLaunches = 0;
                      window.agyAvailable = false;
                      window.pywebview = {api: {
                        coordinator_agy_status: async () => ({available: window.agyAvailable}),
                        open_coordinator_agy: async (...args) => {
                          if (args.length) throw Error('unexpected launch argument');
                          window.agyLaunches++;
                          return {ok: true};
                        }
                      }};
                    }""")
                    menu = desktop.locator('#app-menu-toggle')
                    agy = desktop.locator('#menu-coordinator-agy')
                    await menu.click()
                    await expect(desktop.locator('#menu-coordinator')).to_be_hidden()
                    await expect(agy).to_contain_text('本机不可用')
                    await expect(agy).to_be_disabled()
                    await menu.click()
                    await desktop.evaluate('window.agyAvailable = true')
                    await menu.click()
                    await expect(agy).to_be_enabled()
                    await agy.click()
                    await expect(desktop.locator('#notice')).to_contain_text('已打开本机 Antigravity CLI')
                    assert await desktop.evaluate('window.agyLaunches') == 1
                    await expect(desktop.locator('#menu-coordinator')).to_be_hidden()
                    assert not desktop_errors and not phone_errors
                finally:
                    await browser.close()

