"""Desktop Direct metrics follow user actions and confirmed catalogues."""
import json
from pathlib import Path
import sys

from supermonoagent.direct_routes import DirectRoutes
from test_workspace_profile_rooms import add_profile, fixture, run, wait_room


def test_desktop_counts_confirmed_direct_and_relay_switches_once():
    run(_check)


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
