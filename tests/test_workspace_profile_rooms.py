"""Address/token profiles and captured room actions, using test-owned PTYs only."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from websockets.asyncio.server import serve

from supermonoagent.daemon import Daemon, relay_uplink
from supermonoagent.protocol import unpack_json
from supermonoagent.relay import Relay
from test_client_integration import ControlledPty

EDGE = Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')


async def eventually(predicate):
    async with asyncio.timeout(8):
        while not predicate():
            await asyncio.sleep(.01)


@asynccontextmanager
async def fixture(playwright, *, per_host_state=False, single_directory=False):
    with tempfile.TemporaryDirectory(prefix='sma-profile-rooms-') as tmp, patch(
        'supermonoagent.daemon.STATE', Path(tmp)
    ), patch.dict(os.environ, {'SUPERMONO_STATE_DIR': tmp}):
        daemons, ops, windows, sessions = [], [[], []], [], []
        jobs = []
        try:
            for index in range(2):
                state = Path(tmp) / str(index) if per_host_state else Path(tmp)
                state.mkdir(exist_ok=True)
                with patch('supermonoagent.daemon.STATE', state):
                    daemon = Daemon('profile-owner-'+str(index))
                daemons.append(daemon)
                daemon.hub.persist = False
                daemon.hub.pty_factory = lambda *_: ControlledPty()
                daemon.hub.attach_loop(asyncio.get_running_loop())
                daemon.hub.set_identity('Profile computer '+str(index), 'Profile project')
                owned_windows = [daemon.hub.open_window('Room '+str(index)+' window '+str(n), owner=daemon.token) for n in range(2)]
                owned_sessions = [daemon.hub.open_cli(win.id, 'cmd') for win in owned_windows]
                original = daemon._op
                async def observe(client, op, payload, original=original, index=index):
                    if op in {5, 6, 9, 16}:
                        ops[index].append((op, unpack_json(payload), client.key))
                    return await original(client, op, payload)
                daemon._op = observe
                windows.append(owned_windows); sessions.append(owned_sessions)
            relay = Relay(development=True)
            if single_directory:
                watch = relay._watch
                requests = 0

                async def watch_once(socket, hello):
                    nonlocal requests
                    requests += 1
                    if requests > 1:
                        await socket.close(code=4000, reason='Second directory connection rejected')
                        return
                    await watch(socket, hello)

                relay._watch = watch_once
            wrong_endpoint_messages = []
            async def wrong_endpoint(ws):
                try:
                    async for message in ws:
                        wrong_endpoint_messages.append(message)
                finally:
                    await ws.close()
            async with AsyncExitStack() as stack:
                server = await stack.enter_async_context(serve(relay.handler, '127.0.0.1', 0))
                page_server = await stack.enter_async_context(serve(daemons[0].handle_socket, '127.0.0.1', 0, process_request=daemons[0].serve_http))
                trap = await stack.enter_async_context(serve(wrong_endpoint, '127.0.0.1', 0))
                endpoint = 'ws://127.0.0.1:'+str(server.sockets[0].getsockname()[1])+'/ws'
                trap_endpoint = 'ws://127.0.0.1:'+str(trap.sockets[0].getsockname()[1])+'/ws'
                url = 'http://127.0.0.1:'+str(page_server.sockets[0].getsockname()[1])+'/workspace?direct=1&renderer=dom#token='+daemons[0].token
                for index, daemon in enumerate(daemons):
                    jobs.append(asyncio.create_task(relay_uplink(daemon, endpoint, 'profile-room-'+str(index), 'profile-'+str(index))))
                await eventually(lambda: all(relay.rooms.get('profile-room-'+str(i)) and relay.rooms['profile-room-'+str(i)].host for i in range(2)))
                async with playwright.async_playwright() as runtime:
                    browser = await runtime.chromium.launch(executable_path=str(EDGE), headless=True)
                    try:
                        yield browser, url, endpoint, trap_endpoint, wrong_endpoint_messages, daemons, ops, windows, sessions
                    finally:
                        await browser.close()
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)
                        for daemon in daemons:
                            for wid in list(daemon.hub.windows):
                                daemon.hub.close_window(wid)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            for daemon in daemons:
                for wid in list(daemon.hub.windows):
                    daemon.hub.close_window(wid)
                await daemon.close_sidecars()


async def open_profiles(page):
    if not await page.locator('#relay-profiles-dialog').evaluate('(d)=>d.open'):
        await page.locator('#connect-button').click()
    await page.locator('#relay-profiles-dialog').wait_for(state='visible')


async def add_profile(page, endpoint, token, remember=False):
    await open_profiles(page)
    parts = urlsplit(endpoint)
    await page.locator('#relay-profile-address').fill('127.0.0.1')
    await page.locator('#relay-profile-port').fill(str(parts.port))
    await page.locator('#relay-profile-token').fill(token)
    await page.locator('#relay-profile-remember').set_checked(remember)
    await page.locator('#relay-profile-form button[type=submit]').click()
    await page.locator('#relay-profile-connect').wait_for(state='visible')
    await page.wait_for_function("!document.querySelector('#relay-profile-connect').disabled")
    await page.locator('#relay-profile-connect').click()
    assert await page.locator('#relay-profile-error').inner_text() == ''
    assert await page.locator('#relay-profile-token').input_value() == token


async def server_barrier(page, host):
    await page.evaluate("""id=>new Promise(resolve=>{
      const ws=smaWorkspace.connections.get(id).ws,stamp='profile-test-barrier';
      const receive=event=>{if(typeof event.data==='string')return;
        const f=TerminalClient.unpack(new Uint8Array(event.data));
        if(f.op===11&&new TextDecoder().decode(f.payload)===stamp){ws.removeEventListener('message',receive);resolve();}};
      ws.addEventListener('message',receive);ws.send(TerminalClient.pack(10,new TextEncoder().encode(stamp)));
    })""", host)


async def wait_room(page, index):
    await page.wait_for_function("code=>[...smaWorkspace.connections.values()].some(h=>h.config.code===code&&h.connected&&h.catalog.length===2)", arg='profile-room-'+str(index))


async def room_menu(page, index):
    code = 'profile-room-'+str(index)
    host = await page.evaluate("code=>[...smaWorkspace.connections.values()].find(h=>h.config.code===code).id", code)
    await page.locator('#tree section').filter(has=page.locator('.workspace-host-edit')).evaluate_all("(sections,id)=>sections.find(s=>s.dataset.host===id).querySelector('.workspace-host-edit').click()", host)
    await page.locator('.room-menu').wait_for(state='visible')
    return host


def run(check):
    playwright = pytest.importorskip('playwright.async_api')
    if not EDGE.exists():
        pytest.skip('Local Edge required')
    asyncio.run(check(playwright))


def test_profiles_discover_multiple_tokens_deduplicate_and_remove_only_own_rooms():
    run(_check_profiles)


def test_confirmed_rooms_survive_relay_rejecting_a_second_directory_connection():
    async def check(playwright):
        async with fixture(playwright, single_directory=True) as (browser, url, endpoint, _, _, daemons, *_):
            page = await browser.new_page()
            await page.goto(url)
            await add_profile(page, endpoint, daemons[1].token)
            await wait_room(page, 1)
            assert '1 个房间' in await page.locator('.relay-profile-row').inner_text()
            await page.locator('#relay-profiles-close').click()
            assert await page.locator('.computer-tree .workspace-host-name').filter(
                has_text='Profile computer 1').count() == 1
    run(check)


def test_connected_relay_room_requires_explicit_current_scope_for_cockpit_enrollment():
    async def check(playwright):
        async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, _, _, sessions):
            page = await browser.new_page()
            secure = relay.replace('ws:', 'wss:', 1)
            room = 'profile-room-1'
            token = daemons[1].token
            context = json.dumps(dict(relay=relay, secure=secure, room=room, token=token))
            await page.add_init_script('''(() => {
              const fixture = ''' + context + ''';
              const Socket = window.WebSocket;
              window.WebSocket = class extends Socket {
                constructor(url, ...args) { super(url===fixture.secure?fixture.relay:url, ...args); }
              };
              const [id, name] = ['fixture-relay', 'Enrollment fixture'];
              localStorage.setItem('sma.workspace.hosts', JSON.stringify([{id,name,relay:fixture.secure,code:fixture.room,authMode:'manual'}]));
              sessionStorage.setItem('sma.workspace.host-token.'+id,fixture.token);
              sessionStorage.setItem('sma.workspace.host-token.'+id+'.target',JSON.stringify([fixture.secure,fixture.room]));
              window.enrollmentFixture = {calls:[], confirmations:[], enabled:false, confirm:false};
              window.confirm = prompt => {
                enrollmentFixture.confirmations.push(prompt);
                return enrollmentFixture.confirm;
              };
              window.pywebview = {api:{
                cockpit_feed_snapshot: async () => ({enabled:true,source_enrollment:1,messages:[],sources:[],
                  enrolled_sources:enrollmentFixture.enabled?[{source_id:'fixture-registered', endpoint:fixture.secure,
                    room:fixture.room, machine:'Enrollment fixture',status:'connected'}]:[]}),
                cockpit_feed_read:async () => ({ok:true}),
                cockpit_feed_enroll_source:async params => {
                  enrollmentFixture.calls.push(['enroll',params]);
                  enrollmentFixture.enabled=true;
                  return {ok:true};
                },
                cockpit_feed_remove_source:async params => {
                  enrollmentFixture.calls.push(['remove',params]);
                  enrollmentFixture.enabled=false;
                  return {ok:true};
                },
              }};
            })();''')
            await page.goto(url)
            await wait_room(page, 1)
            await page.wait_for_function(
                "fixture=>window.SmaCockpitFeed?.sourceEnrollment(fixture.secure,fixture.room)?.kind==='available'",
                arg=dict(secure=secure, room=room))
            await room_menu(page, 1)
            join = page.get_by_role('menuitem', name='加入终端群聊')
            await join.click()
            assert await page.evaluate('enrollmentFixture.calls.length') == 0
            await page.evaluate("""() => {
              window.confirm = () => {
                smaWorkspace.connections.get('fixture-relay').config.token='different-credential';
                return true;
              };
            }""")
            await room_menu(page, 1)
            await join.click()
            assert await page.evaluate('enrollmentFixture.calls.length') == 0
            await page.evaluate("""token => {
              smaWorkspace.connections.get('fixture-relay').config.token=token;
              window.confirm=() => true;
            }""", token)
            await room_menu(page, 1)
            await join.click()
            await page.get_by_text('已加入终端群聊。', exact=True).wait_for()
            calls = await page.evaluate('enrollmentFixture.calls')
            assert calls == [['enroll', dict(endpoint=secure, room=room, token=token,
                installation=daemons[1].journals.store.host_installation_id)]]
            await page.wait_for_function(
                "fixture=>window.SmaCockpitFeed?.sourceEnrollment(fixture.secure,fixture.room)?.kind==='enrolled'",
                arg=dict(secure=secure, room=room))
            await room_menu(page, 1)
            await page.get_by_role('menuitem', name='停止群聊监听').click()
            await page.get_by_text('已停止群聊监听。', exact=True).wait_for()
            assert (await page.evaluate('enrollmentFixture.calls'))[-1] == ['remove', dict(source_id='fixture-registered')]
            assert all(not terminal.pty.written for group in sessions for terminal in group)
    run(check)


def test_native_saved_connections_restore_across_origins_without_copying_transient_tokens():
    async def check(playwright):
        async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, *_):
            room = 'profile-room-1'
            token = daemons[1].token
            owned = daemons[0].token
            native = {'initialized': False, 'workspaces': [], 'profiles': []}
            updates = []

            def load():
                return {'ok': True, **deepcopy(native)}

            def update(change):
                updates.append(change)
                if 'seed' in change:
                    assert not native['initialized']
                    native.update(deepcopy(change['seed']), initialized=True)
                else:
                    key = 'workspaces' if change['kind'] == 'workspace' else 'profiles'
                    if 'remove' in change:
                        native[key] = [item for item in native[key] if item['id'] != change['remove']]
                    else:
                        entry = change['entry']
                        native[key] = [item for item in native[key] if item['id'] != entry['id']] + [entry]
                return {'ok': True}

            initial = json.dumps(dict(relay=relay, room=room, token=token, owned=owned))
            page = await browser.new_page(viewport={'width': 1200, 'height': 800})
            await page.expose_function('loadNativeConnectionsFixture', load)
            await page.expose_function('updateNativeConnectionsFixture', update)
            await page.add_init_script('''(() => {
              window.pywebview={api:{
                workspace_connections_load:()=>loadNativeConnectionsFixture(),
                workspace_connections_update:change=>updateNativeConnectionsFixture(change)
              }};
              if(new URLSearchParams(location.search).get('legacy')!=='1')return;
              const fixture=''' + initial + ''';
              const entries=[
                ['retained','Remembered legacy',fixture.room],
                ['transient','This page only','transient-room'],
                ['primary-copy','Default token legacy','unused-room'],
                ['unbound','Wrong route legacy','different-room'],
                ['account','Account legacy','account-room']
              ].map(([id,name,code])=>({id,name,code,relay:fixture.relay,authMode:id==='account'?'account':'manual'}));
              localStorage.setItem('sma.workspace.hosts',JSON.stringify(entries));
              for(const entry of entries){
                const store=entry.id==='transient'?sessionStorage:localStorage,key='sma.workspace.host-token.'+entry.id;
                store.setItem(key,entry.id==='primary-copy'?fixture.owned:fixture.token);
                store.setItem(key+'.target',JSON.stringify([fixture.relay,entry.id==='unbound'?'previous-room':entry.code]));
              }
              const profile={id:'legacy-profile',endpoint:fixture.relay,code:fixture.room,excludedRooms:[]};
              const key='sma.workspace.profile-token.'+profile.id;
              localStorage.setItem('sma.workspace.relay-profiles',JSON.stringify([profile]));
              localStorage.setItem(key,fixture.token);
              localStorage.setItem(key+'.target',JSON.stringify([fixture.relay,fixture.room]));
            })();''')
            base = url.replace('#token=', '&native_window=fixture&shell=desktop#token=')
            await page.goto(base.replace('#token=', '&legacy=1#token='))
            await wait_room(page, 1)
            assert len(updates) == 1
            seeded = {entry['id']: entry for entry in updates[0]['seed']['workspaces']}
            assert seeded['retained']['remembered_token'] == token
            assert 'remembered_token' not in seeded['transient']
            assert 'remembered_token' not in seeded['primary-copy']
            assert 'remembered_token' not in seeded['unbound']
            assert 'remembered_token' not in seeded['account']
            assert native['profiles'][0]['remembered_token'] == token
            await page.locator('#new-project').click()
            await page.locator('#relay-profiles-dialog summary').click()
            await page.locator('#relay-profiles-advanced').click()
            await page.locator('#workspace-name').fill('New native computer')
            await page.locator('#workspace-relay').fill(relay.replace('ws:', 'http:', 1))
            await page.locator('#workspace-code').fill(room)
            await page.locator('#workspace-token').fill(token)
            await page.locator('#workspace-remember').check()
            await page.locator('#workspace-form button[type=submit]').click()
            await page.locator('#workspace-dialog').wait_for(state='hidden')
            saved = next(entry for entry in native['workspaces'] if entry['name'] == 'New native computer')
            assert saved['remembered_token'] == token and saved['relay'] == relay
            assert await page.evaluate("id=>localStorage.getItem('sma.workspace.host-token.'+id)", saved['id']) is None
            await add_profile(page, relay, token, remember=False)
            await page.locator('.relay-profile-row').nth(1).wait_for()
            transient_profile = next(item for item in native['profiles'] if item['id'] != 'legacy-profile')
            assert 'remembered_token' not in transient_profile

            async with serve(daemons[0].handle_socket, '127.0.0.1', 0, process_request=daemons[0].serve_http) as fresh:
                old_origin = 'http://127.0.0.1:' + str(urlsplit(url).port)
                fresh_origin = 'http://127.0.0.1:' + str(fresh.sockets[0].getsockname()[1])
                await page.goto(base.replace(old_origin, fresh_origin, 1))
                await page.wait_for_function('id => smaWorkspace.connections.get(id)?.connected', arg=saved['id'])
                assert await page.evaluate("()=>smaWorkspace.connections.get('transient').config.token") == ''
                assert await page.evaluate("()=>smaWorkspace.connections.get('primary-copy').config.token") == ''
                await open_profiles(page)
                assert '需要填写 Token' in await page.locator('.relay-profile-row').nth(1).inner_text()
                await page.locator('.relay-profile-row').get_by_role('button', name='移除连接 1').click()
                await page.locator('.relay-profile-row').nth(1).wait_for(state='detached')
                assert native['profiles']==[transient_profile] and updates[-1] == {'kind': 'profile', 'remove': 'legacy-profile'}
                await page.locator('.relay-profile-row').get_by_role('button', name='移除连接 1').click()
                await page.locator('.relay-profile-row').wait_for(state='detached')
                assert not native['profiles'] and updates[-1] == {'kind': 'profile', 'remove': transient_profile['id']}
                await page.locator('#relay-profiles-close').click()
                await page.locator('.workspace-host[data-host="' + saved['id'] + '"] .workspace-host-edit').click()
                await page.get_by_role('menuitem', name='编辑工作区 New native computer').click()
                await page.locator('#workspace-remove').click()
                await page.locator('#workspace-dialog').wait_for(state='hidden')
                assert updates[-1] == {'kind': 'workspace', 'remove': saved['id']}
            # An initialized empty native store takes precedence over the original origin cache.
            native.update(workspaces=[], profiles=[])
            await page.goto(base)
            await page.wait_for_function("() => smaWorkspace.connections.get('local')?.connected")
            assert await page.evaluate("()=>[...smaWorkspace.connections.keys()]") == ['local']
            assert sum('seed' in item for item in updates) == 1
    run(check)


async def _check_profiles(playwright):
    async with fixture(playwright) as (browser, url, endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        page = await browser.new_page(viewport={'width': 1200, 'height': 800})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(url)
        await page.wait_for_function('window.smaWorkspace?.connected')
        for index in range(2):
            await add_profile(page, endpoint, daemons[index].token)
            await wait_room(page, index)
        await add_profile(page, endpoint, daemons[1].token)
        assert await page.locator('.relay-profile-row').count() == 2
        assert await page.locator('#relay-profiles-dialog #relay-code').count() == 0
        stored = await page.evaluate('JSON.stringify({...localStorage})')
        assert all(daemon.token not in stored for daemon in daemons)
        assert 'profile-room-' not in await page.evaluate('localStorage.getItem("sma.workspace.relay-profiles")')
        assert await page.evaluate('Object.keys(sessionStorage).filter(k=>k.startsWith("sma.workspace.profile-token.")&&!k.endsWith(".target")).length') == 2
        await page.locator('#relay-profiles-close').click()
        await page.locator('#new-project').click()
        assert await page.locator('#relay-profiles-dialog').evaluate('(d)=>d.open')
        await page.locator('#relay-profiles-close').click()
        await page.locator('#app-menu-toggle').click()
        await page.locator('#menu-connect').click()
        await page.locator('#relay-profiles-dialog summary').click()
        await page.locator('#relay-profiles-advanced').click()
        assert await page.locator('#connection-dialog').evaluate('(d)=>d.open')
        await page.locator('#connection-close').click()
        await page.reload()
        for index in range(2):
            await wait_room(page, index)
        await page.evaluate("sid=>{const h=[...smaWorkspace.connections.values()].find(h=>h.config.code==='profile-room-1');window.healthyProfileHost=h;smaWorkspace.openHostSession(h.id,sid,false);window.healthyProfilePane=smaWorkspace.panes.get(smaWorkspace.activeSession);window.staleProfileCallback=smaWorkspace.directories.values().next().value.ws.onmessage;}", sessions[1][0].id)
        await page.wait_for_function('!!healthyProfilePane')
        await open_profiles(page)
        await page.locator('.relay-profile-row').nth(0).locator('button').click()
        await page.wait_for_function("![...smaWorkspace.connections.values()].some(h=>h.config.code==='profile-room-0')")
        await page.wait_for_function("[...smaWorkspace.connections.values()].some(h=>h===healthyProfileHost&&h.connected)&&smaWorkspace.panes.get(healthyProfilePane.sid)===healthyProfilePane", timeout=4000)
        await page.evaluate("staleProfileCallback({data:JSON.stringify({op:'directory',revision:99999,capabilities:{token_discovery:true},hosts:[{code:'profile-room-0',online:true,token_index:0,machine:'Stale room'}]})})")
        assert not await page.evaluate("[...smaWorkspace.connections.values()].some(h=>h.config.code==='profile-room-0')")
        await add_profile(page, endpoint, daemons[1].token, remember=True)
        assert daemons[1].token in await page.evaluate('JSON.stringify({...localStorage})')
        await page.locator('.relay-profile-row').locator('button').click()
        stored = await page.evaluate('JSON.stringify({...localStorage})')
        assert all(daemon.token not in stored for daemon in daemons)
        assert all(session.id in daemon.hub.sessions for daemon, owned in zip(daemons, sessions) for session in owned)
        assert not errors


def test_profile_tokens_bound_to_endpoint_and_public_plaintext_refused():
    run(_check_binding)


async def _check_binding(playwright):
    async with fixture(playwright) as (browser, url, endpoint, trap, messages, daemons, *_):
        page = await browser.new_page()
        values = {'id': 'test-bound-profile', 'endpoint': trap}
        await page.add_init_script("localStorage.setItem('sma.workspace.relay-profiles',"+json.dumps(json.dumps([values]))+");sessionStorage.setItem('sma.workspace.profile-token.test-bound-profile',"+json.dumps(daemons[1].token)+");sessionStorage.setItem('sma.workspace.profile-token.test-bound-profile.target',"+json.dumps(endpoint)+");")
        await page.goto(url)
        await page.wait_for_function('window.smaWorkspace?.connected')
        await open_profiles(page)
        assert '需要填写 Token' in await page.locator('.relay-profile-row').inner_text()
        assert not messages
        await page.locator('#relay-profile-address').fill('http://203.0.113.9')
        await page.locator('#relay-profile-port').fill('8817')
        await page.locator('#relay-profile-token').fill(daemons[1].token)
        await page.locator('#relay-profile-form button[type=submit]').click()
        assert await page.locator('#relay-profile-error').inner_text()
        assert await page.locator('.relay-profile-row').count() == 1
        assert not messages


def test_room_actions_capture_target_windows_and_ignore_stale_generations():
    run(_check_room_actions)


async def _check_room_actions(playwright):
    async with fixture(playwright) as (browser, url, endpoint, _trap, _messages, daemons, ops, _windows, sessions):
        page = await browser.new_page(viewport={'width': 1200, 'height': 800})
        await page.goto(url)
        await page.wait_for_function('window.smaWorkspace?.connected')
        for index in range(2):
            await add_profile(page, endpoint, daemons[index].token)
            await wait_room(page, index)
        await page.locator('#relay-profiles-close').click()
        host = await room_menu(page, 0)
        await page.get_by_role('menuitem', name='新增窗口', exact=True).click()
        await eventually(lambda: len(daemons[0].hub.windows) == 3)
        assert len(daemons[1].hub.windows) == 2
        await page.wait_for_function('id=>smaWorkspace.connections.get(id).catalog.length===3', arg=host)
        await page.evaluate('([id,sid])=>smaWorkspace.openHostSession(id,sid,false)', [host, sessions[0][0].id])
        before = await page.evaluate('smaWorkspace.metrics.snapshots')
        await room_menu(page, 0)
        await page.get_by_role('menuitem', name='刷新所有窗口', exact=True).click()
        await page.wait_for_function('n=>smaWorkspace.metrics.snapshots>n', arg=before, timeout=4000)
        assert any(op==16 and body.get('refresh') is True for op, body, _ in ops[0])
        closed_before = [len([op for op, _, _ in log if op==9]) for log in ops]
        page.once('dialog', lambda dialog: dialog.dismiss())
        await room_menu(page, 0)
        await page.get_by_role('menuitem', name='关闭所有窗口', exact=True).click()
        await server_barrier(page, host)
        assert [len([op for op, _, _ in log if op==9]) for log in ops] == closed_before
        assert len(daemons[0].hub.windows) == 3
        await room_menu(page, 0)
        await page.evaluate('id=>smaWorkspace.connections.get(id).generation++', host)
        await page.get_by_role('menuitem', name='新增窗口', exact=True).click()
        await server_barrier(page, host)
        assert len(daemons[0].hub.windows) == 3
        # Restore validity through a real reconnect, then capture only current windows.
        await page.evaluate('id=>{const h=smaWorkspace.connections.get(id);h.generation--;window.beforeRoomReconnect=h.generation;h.ws.close();}', host)
        await page.wait_for_function('id=>{const h=smaWorkspace.connections.get(id);return h?.connected&&h.generation>beforeRoomReconnect;}', arg=host)
        await room_menu(page, 0)
        captured = set(daemons[0].hub.windows)
        extra = daemons[0].hub.open_window('Created after menu opened', owner=daemons[0].token)
        daemons[0].hub.open_cli(extra.id, 'cmd')
        page.once('dialog', lambda dialog: dialog.accept())
        await page.get_by_role('menuitem', name='关闭所有窗口', exact=True).click()
        await eventually(lambda: not captured.intersection(daemons[0].hub.windows))
        assert set(daemons[0].hub.windows) == {extra.id}
        assert len(daemons[1].hub.windows) == 2
        assert not any(op==9 for op, _, _ in ops[1])
        assert not any(session.pty.written for owned in sessions for session in owned)
