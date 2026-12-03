"""Desktop Direct metrics follow user actions and confirmed catalogues."""
import json
from pathlib import Path
import sys

from supermonoagent.direct_routes import DirectRoutes
from test_workspace_profile_rooms import add_profile, fixture, run, wait_room


def test_direct_settings_remain_visible_without_remote_support():
    run(_check_settings)


async def _check_settings(playwright):
    from playwright.async_api import expect

    async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, _, _, sessions):
        page = await browser.new_page(viewport={'width': 850, 'height': 720})
        await page.add_init_script('''window.directSettingsQA={enabled:false,saves:[]};
            window.pywebview={api:{
              direct_host_settings:async()=>({ok:true,enabled:directSettingsQA.enabled}),
              direct_host_save:async settings=>{
                directSettingsQA.saves.push(settings);directSettingsQA.enabled=settings.enabled;
                return {ok:true,enabled:settings.enabled};
              }
            }};''')
        await page.goto(url)
        await page.wait_for_function('smaWorkspace.connections.get("local")?.connected')

        async def open_settings():
            await page.locator('#app-menu-toggle').click()
            await page.get_by_role('menuitem', name='直连设置').click()
            return page.get_by_role('dialog', name='直连设置')

        dialog = await open_settings()
        await expect(dialog.get_by_text('当前是本机连接，无需切换中继或直连。')).to_be_visible()
        await expect(dialog.get_by_role('button', name='尝试直连')).to_be_disabled()
        setting = dialog.get_by_role('checkbox', name='允许这台电脑的后台被直连')
        await expect(setting).not_to_be_checked()
        await setting.check()
        assert await page.evaluate('directSettingsQA.saves') == []
        await dialog.get_by_role('button', name='保存').click()
        await expect(dialog.get_by_text('已保存。后台下次启动时生效，现有终端继续运行。')).to_be_visible()
        await dialog.get_by_role('button', name='关闭').click()

        await add_profile(page, relay, daemons[1].token)
        await wait_room(page, 1)
        await page.locator('#relay-profiles-close').click()
        host_id = await page.evaluate("""() => [...smaWorkspace.connections.values()].find(
            host => host.config.code === 'profile-room-1').id""")
        await page.evaluate('id => smaWorkspace.openSession(id,false)',
                            json.dumps([host_id, sessions[1][0].id], separators=(',', ':')))
        dialog = await open_settings()
        await expect(dialog.get_by_text('对端后台尚未提供直连', exact=False)).to_be_visible()
        await expect(dialog.get_by_role('button', name='尝试直连')).to_be_disabled()
        setting = dialog.get_by_role('checkbox', name='允许这台电脑的后台被直连')
        await expect(setting).to_be_checked()
        await setting.uncheck()
        await dialog.get_by_role('button', name='保存').click()
        await expect(dialog.get_by_text('已保存。后台下次启动时生效，现有终端继续运行。')).to_be_visible()
        assert await page.evaluate('directSettingsQA.saves') == [{'enabled': True}, {'enabled': False}]
        assert await page.evaluate('smaWorkspace.metrics.directAttempts') == 0
        await dialog.get_by_role('button', name='关闭').click()
        await expect(page.locator('main > footer')).to_be_visible()
        assert all(not terminal.pty.written for group in sessions for terminal in group)


def test_desktop_counts_confirmed_direct_and_relay_switches_once():
    run(_check)


def test_native_desktop_opt_in_prepares_once_without_switching_or_opening_a_dialog():
    run(_check_native_automatic_probe)


async def _check_native_automatic_probe(playwright):
    from playwright.async_api import expect

    async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, _, _, sessions):
        host_daemon = daemons[1]
        host_daemon.direct_routes = DirectRoutes(host_daemon, Path(sys.executable))
        page = await browser.new_page(viewport={'width': 850, 'height': 760})
        await page.add_init_script('''window.pywebview={api:{
            direct_host_settings:async()=>({ok:true,enabled:false}),
            direct_host_save:async settings=>({ok:true,enabled:settings.enabled})}};''')
        await page.goto(url.replace('#token=', '&shell=desktop&native_window=test-window#token='))
        await page.wait_for_function('smaWorkspace.connections.get("local")?.connected')
        entry = page.locator('#desktop-direct-settings')
        await expect(entry).to_have_text('直连设置')
        await expect(entry).to_be_visible()
        bounds = await entry.bounding_box()
        assert bounds and 0 <= bounds['x'] < bounds['x'] + bounds['width'] <= 850
        await entry.click()
        settings = page.get_by_role('dialog', name='直连设置')
        auto = settings.get_by_role('checkbox', name='中继连接后自动探测一次')
        await expect(auto).to_be_hidden()
        await settings.get_by_role('button', name='关闭').click()

        await add_profile(page, relay, host_daemon.token)
        await wait_room(page, 1)
        await page.locator('#relay-profiles-close').click()
        host_key = await page.evaluate("""() => [...smaWorkspace.connections.values()].find(
            host => host.config.code === 'profile-room-1').id""")
        await page.evaluate('id => smaWorkspace.openSession(id,false)',
                            json.dumps([host_key, sessions[1][0].id], separators=(',', ':')))
        await page.evaluate("""hostKey => {
            const host=smaWorkspace.connections.get(hostKey);
            const qa=window.directAutoQA={prepared:0,activated:0,startedOnRelay:false};
            SmaDirectSwitch.prepare=async ({signal})=>{
                ++qa.prepared;
                qa.startedOnRelay=host.connected&&host.journalCatalogOwner&&!host.directSocket;
                await new Promise((resolve,reject)=>{
                    qa.finish=resolve;qa.fail=reject;
                    signal.addEventListener('abort',()=>{if(!qa.ignoreAbort)reject(Error('cancelled'));}, {once:true});
                });
                const socket=qa.socket={readyState:1,helloSent:false,
                    send(data){if(TerminalClient.unpack(data).op===1)this.helloSent=true;},
                    close(){this.readyState=3;}};
                qa.catalog=()=>{
                    const info={windows:host.catalog,groups:host.groups,controls:host.controls,
                        host_installation_id:host.cockpitInstallationId,capabilities:{...host.capabilities,multiplex:true}};
                    socket.onmessage({data:TerminalClient.pack(2,new TextEncoder().encode(JSON.stringify(info)))});
                };
                return {socket,directRtt:3,historyReadyMs:6,hostSetupMs:9,recommended:true,
                    cancel:()=>socket.close(),activate:async()=>{++qa.activated;return socket;}};
            };
        }""", host_key)

        await entry.click()
        await expect(auto).not_to_be_checked()
        assert await page.evaluate('directAutoQA.prepared') == 0
        await auto.check()
        await expect(settings.get_by_text('正在后台探测直连。')).to_be_visible()
        await settings.get_by_role('button', name='关闭').click()
        await expect(page.get_by_role('dialog', name='直连', exact=True)).to_have_count(0)
        assert await page.evaluate('directAutoQA.startedOnRelay && directAutoQA.prepared===1 && directAutoQA.activated===0')

        await page.evaluate('directAutoQA.finish()')
        await expect(entry).to_have_attribute('data-probe', 'ready')
        await expect(page.get_by_role('dialog', name='直连', exact=True)).to_have_count(0)
        await expect(page.get_by_text('中继已连接', exact=True)).to_be_visible()
        await entry.click()
        await settings.get_by_role('button', name='查看直连探测').click()
        popup = page.get_by_role('dialog', name='直连', exact=True)
        await expect(popup.get_by_text('建议切换', exact=False)).to_be_visible()
        assert await page.evaluate('directAutoQA.prepared===1 && directAutoQA.activated===0')
        await popup.get_by_role('button', name='使用已认证的直连').click()
        await page.wait_for_function('directAutoQA.socket.helloSent')
        await page.evaluate('directAutoQA.catalog()')
        await expect(page.get_by_text('直连已连接', exact=True)).to_be_visible()
        await page.evaluate('directAutoQA.socket.onclose({code:4000})')
        await expect(page.get_by_text('中继已连接', exact=True)).to_be_visible()
        assert await page.evaluate('directAutoQA.prepared===1 && directAutoQA.activated===1')

        await entry.click()
        await expect(auto).to_be_checked()
        await auto.uncheck()
        await auto.check()
        await settings.get_by_role('button', name='关闭').click()
        await page.evaluate("directAutoQA.fail(Error('fixture failure'))")
        await page.wait_for_function('smaWorkspace.metrics.directFailures===1')
        await expect(page.get_by_role('dialog', name='直连', exact=True)).to_have_count(0)
        await entry.click()
        await expect(settings.get_by_role('button', name='尝试直连')).to_be_enabled()
        await expect(settings.get_by_text('本次自动探测已结束，可手动尝试。')).to_be_visible()
        await page.evaluate('directAutoQA.ignoreAbort=true')
        await auto.uncheck()
        await auto.check()
        await settings.get_by_role('button', name='关闭').click()
        assert await page.evaluate('directAutoQA.prepared===3 && directAutoQA.activated===1')
        await page.evaluate("smaWorkspace.switchHost('local');directAutoQA.finish()")
        await page.wait_for_function('directAutoQA.socket.readyState===3')
        await expect(entry).not_to_have_attribute('data-probe', 'ready')
        await expect(page.get_by_role('dialog', name='直连', exact=True)).to_have_count(0)
        await page.evaluate('id=>smaWorkspace.switchHost(id)', host_key)
        await expect(page.get_by_text('中继已连接', exact=True)).to_be_visible()
        assert await page.evaluate('directAutoQA.prepared===3 && directAutoQA.activated===1')
        assert all(not terminal.pty.written for group in sessions for terminal in group)


async def _check(playwright):
    async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, _, _, sessions):
        host_daemon = daemons[1]
        routes = host_daemon.direct_routes = DirectRoutes(host_daemon, Path(sys.executable))
        page = await browser.new_page()
        await page.goto(url)
        await add_profile(page, relay, host_daemon.token)
        await wait_room(page, 1)
        await page.locator('#relay-profiles-close').click()
        host_key = await page.evaluate("""() => [...smaWorkspace.connections.values()].find(
            host => host.config.code === 'profile-room-1').id""")
        pane_key = json.dumps([host_key, sessions[1][0].id], separators=(',', ':'))
        await page.evaluate('id=>smaWorkspace.openSession(id,false)', pane_key)
        await page.evaluate("""hostKey => {
            const host=smaWorkspace.connections.get(hostKey);
            const qa=window.directMetricsQA={mode:'cancel',preparations:0};
            SmaDirectSwitch.prepare=async ({signal})=>{
                qa.preparations++;
                if(qa.mode==='cancel')await new Promise((resolve,reject)=>
                    signal.addEventListener('abort',()=>reject(Error('cancelled')), {once:true}));
                if(qa.mode==='fail')throw Error('untrusted private peer diagnostic');
                const socket=qa.socket={readyState:1,helloSent:false,
                    send(data){if(TerminalClient.unpack(data).op===1)this.helloSent=true;},
                    close(){this.readyState=3;}};
                qa.catalog=multiplex=>{
                    const info={windows:host.catalog,groups:host.groups,controls:host.controls,
                        host_installation_id:host.cockpitInstallationId,capabilities:{...host.capabilities,multiplex}};
                    socket.onmessage({data:TerminalClient.pack(2,new TextEncoder().encode(JSON.stringify(info)))});
                };
                return {socket,directRtt:3,historyReadyMs:6,hostSetupMs:9,recommended:true,
                    cancel:()=>socket.close(),activate:async()=>socket};
            };
        }""", host_key)

        async def try_direct():
            await page.locator('#app-menu-toggle').click()
            await page.locator('#menu-direct').click()
            return page.get_by_role('dialog', name='直连')

        async def counters():
            return await page.evaluate("""() => {
                const m=smaWorkspace.metrics;
                return [m.directAttempts,m.directCancellations,m.directFailures,m.transportSwitches];
            }""")

        assert await counters() == [0, 0, 0, 0]
        popup = await try_direct()
        await popup.locator('button').filter(has_text='保留中继').click()
        assert await counters() == [1, 1, 0, 0]

        await page.evaluate("directMetricsQA.mode='fail'")
        popup = await try_direct()
        await popup.get_by_role('status').get_by_text('直连协商未完成，中继可继续使用。').wait_for()
        assert await counters() == [2, 1, 1, 0]
        await popup.locator('button').filter(has_text='保留中继').click()

        await page.evaluate("directMetricsQA.mode='adopt'")
        popup = await try_direct()
        await popup.locator('button').filter(has_text='切换直连').click()
        await page.wait_for_function('directMetricsQA.socket.helloSent')
        assert await counters() == [3, 1, 1, 0]
        measurements = await page.evaluate('smaWorkspace.metrics.lastDirectMeasurement')
        assert measurements == {'relayRttMs': measurements['relayRttMs'], 'directRttMs': 3,
                                'historyReadyMs': 6, 'hostSetupMs': 9}
        assert measurements['relayRttMs'] is None or measurements['relayRttMs'] >= 0
        await page.evaluate('directMetricsQA.catalog(true); directMetricsQA.catalog(true)')
        await page.get_by_text('直连已连接', exact=True).wait_for()
        assert await counters() == [3, 1, 1, 1]
        first = await page.evaluate('smaWorkspace.metrics.lastTransportSwitch')
        assert first['direction'] == 'relayToDirect' and first['waitMs'] >= 0

        await page.evaluate('directMetricsQA.socket.onclose({code:4000})')
        await page.get_by_text('中继已连接', exact=True).wait_for()
        assert await counters() == [3, 1, 1, 2]
        assert await page.evaluate('smaWorkspace.metrics.transportSwitchDirections') == {
            'relayToDirect': 1, 'directToRelay': 1,
        }
        second = await page.evaluate('smaWorkspace.metrics.lastTransportSwitch')
        assert second['direction'] == 'directToRelay' and second['waitMs'] >= 0

        popup = await try_direct()
        await popup.locator('button').filter(has_text='切换直连').click()
        await page.wait_for_function('directMetricsQA.socket.helloSent')
        await page.evaluate('directMetricsQA.catalog(false)')
        await page.get_by_text('中继已连接', exact=True).wait_for()
        assert await counters() == [4, 1, 2, 2]
        assert not routes.peers
