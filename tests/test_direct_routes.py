"""Prove negotiated application traffic over a live Relay and the native peer."""
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import quote, urlsplit
from zipfile import ZipFile

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from supermonoagent.direct_peer import DirectPeerClosed
from supermonoagent.direct_routes import DirectRoutes, DirectSocket
from supermonoagent.direct_signaling import DirectBinding
from supermonoagent.protocol import (
    OP_DIRECT_SIGNAL, OP_HELLO, OP_HELLO_OK, OP_INPUT, OP_PING, OP_PONG, pack, pack_json,
)
from test_client_integration import isolated_host, receive_op


def test_shadow_direct_route_refuses_input_after_negotiated_hello():
    class Peer:
        def __init__(self):
            self.frames = iter([pack_json(OP_HELLO, {'multiplex': True}), pack(OP_INPUT, b'invalid-early-input')])

        async def recv(self):
            return next(self.frames)

    async def run():
        route = DirectSocket(Peer(), 'owner-token', DirectBinding('owner', 'room', 'runtime', object()),
                             'direct', lambda: True, lambda: True)
        assert await route.recv() == pack_json(OP_HELLO, {'multiplex': True})
        with pytest.raises(DirectPeerClosed):
            await route.recv()

    asyncio.run(run())


def test_native_direct_activation_and_relay_fallback():
    path = os.environ.get('SMA_QA_DIRECT_PEER')
    if not path or not Path(path).is_file():
        pytest.skip('Optional native direct responder is not configured')
    playwright = pytest.importorskip('playwright.async_api')
    asyncio.run(_check_routes(playwright, Path(path).resolve()))


def test_desktop_manual_direct_action_falls_back_in_the_same_workspace():
    path = os.environ.get('SMA_QA_DIRECT_PEER')
    if not path or not Path(path).is_file():
        pytest.skip('Optional native direct responder is not configured')
    from test_workspace_profile_rooms import add_profile, fixture, run, wait_room

    async def desktop(playwright):
        async with fixture(playwright, per_host_state=True) as (browser, url, relay, _, _, daemons, _, _, sessions):
            daemon = daemons[1]
            routes = daemon.direct_routes = DirectRoutes(daemon, Path(path))
            page = await browser.new_page()
            await page.goto(url)
            await add_profile(page, relay, daemon.token)
            await wait_room(page, 1)
            await page.locator('#relay-profiles-close').click()
            host_id = await page.evaluate("""() => [...smaWorkspace.connections.values()].find(
                host => host.config.code === 'profile-room-1').id""")
            pane_key = json.dumps([host_id, sessions[1][0].id], separators=(',', ':'))
            await page.evaluate('id=>smaWorkspace.openSession(id,false)', pane_key)
            marker_count = """marker=>{
                const buffer=smaWorkspace.activePane?.term.buffer.active;
                return buffer?Array.from({length:buffer.length},(_,i)=>buffer.getLine(i).translateToString(true))
                    .filter(line=>line.trim()===marker).length:0;
            }"""
            sessions[1][0].pty.inbox.put(b'BEFORE-CUTOVER\r\n')
            await page.wait_for_function('(' + marker_count + ') ("BEFORE-CUTOVER") === 1')
            await page.evaluate("""() => {
                const prepare=SmaDirectSwitch.prepare,open=SmaDirectTransport.open;
                window.shadowQA={history:[]};
                SmaDirectTransport.open=async args=>{
                    const result=await open(args);
                    result.socket.addEventListener('message',event=>{
                        const frame=TerminalClient.unpack(event.data);
                        if(frame.op===23){
                            const item=TerminalClient.historyPayload(frame.payload);
                            shadowQA.history.push({kind:item.context.kind,end:item.context.end_position,
                                epoch:item.context.epoch,size:item.bytes.length});
                        }
                    });
                    return result;
                };
                SmaDirectSwitch.prepare=async args=>{
                    shadowQA.cursor=Object.values(args.subscription.history_after||{}).map(x=>x.position);
                    const validator=args.validateCatalog;
                    args.validateCatalog=info=>{
                        shadowQA.ends=args.subscription.sessions.map(id=>info.controls?.[id]?.history_end);
                        return validator(info);
                    };
                    try{return await prepare(args);}catch(err){shadowQA.error=err.code;throw err;}
                };
            }""")
            await page.locator('#app-menu-toggle').click()
            assert not routes.peers
            await page.locator('#menu-direct').click()
            dialog = page.get_by_role('dialog', name='直连')
            try:
                await dialog.locator('button').filter(has_text='切换直连').click(timeout=14000)
            except Exception as error:
                raise AssertionError((await dialog.inner_text(), await page.evaluate('window.shadowQA'))) from error
            await page.wait_for_function('id=>{const h=smaWorkspace.connections.get(id);return h?.connected&&h.directSocket}',
                                         arg=host_id)
            assert len(routes.peers) == 1
            sessions[1][0].pty.inbox.put(b'WHILE-DIRECT\r\n')
            await page.wait_for_function('(' + marker_count + ') ("WHILE-DIRECT") === 1')
            await routes._close_peer(next(iter(routes.peers)))
            await page.wait_for_function('id=>{const h=smaWorkspace.connections.get(id);return h?.connected&&!h.directSocket}',
                                         arg=host_id)
            assert not routes.peers
            sessions[1][0].pty.inbox.put(b'BACK-ON-RELAY\r\n')
            await page.wait_for_function('(' + marker_count + ') ("BACK-ON-RELAY") === 1')
            assert await page.evaluate(marker_count, 'BEFORE-CUTOVER') == 1
            assert await page.evaluate(marker_count, 'WHILE-DIRECT') == 1

    run(desktop)


def test_signed_android_assets_switch_and_recover_through_native_peer():
    responder = os.environ.get('SMA_QA_DIRECT_PEER')
    apk = os.environ.get('SMA_QA_ANDROID_APK')
    if not responder or not apk or not Path(responder).is_file() or not Path(apk).is_file():
        pytest.skip('Optional Android QA artifact and native responder are not configured')
    playwright = pytest.importorskip('playwright.async_api')
    asyncio.run(_check_android_package(playwright, Path(responder), Path(apk)))


async def _check_android_package(playwright, responder, apk):
    from supermonoagent import web

    with ZipFile(apk) as package:
        names = frozenset(package.namelist())
        async with isolated_host() as (daemon, _, relay_url):
            routes = daemon.direct_routes = DirectRoutes(daemon, responder)
            window = daemon.hub.open_window('Android direct fixture', owner=daemon.token)
            session = daemon.hub.open_cli(window.id, 'cmd')

            async def http(connection, request):
                path = urlsplit(request.path).path
                asset = 'assets' + path
                if path.startswith('/mobile/') and asset in names:
                    mime = {'.css': 'text/css', '.html': 'text/html', '.js': 'text/javascript',
                            '.json': 'application/json'}.get(Path(path).suffix, 'text/plain')
                    return web.text_response(connection, 200, package.read(asset).decode('utf-8'), mime + '; charset=utf-8')
                return await daemon.serve_http(connection, request)

            async with serve(daemon.handle_socket, '127.0.0.1', 0, process_request=http) as server:
                url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mobile/index.html'
                config = dict(endpoint=relay_url.replace('ws:', 'http:').removesuffix('/ws'),
                              code='local-test', token=daemon.token, renderer='dom')
                async with playwright.async_playwright() as runtime:
                    browser = await runtime.chromium.launch(channel='msedge', headless=True)
                    try:
                        page = await browser.new_page(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True)
                        await page.goto(url + '#' + quote(json.dumps(config)))
                        await page.wait_for_function('window.MobileTerminal?.ready')
                        assert await page.evaluate('MobileTerminal.transport') == 'relay' and not routes.peers
                        await page.locator('#options').click()
                        action = page.locator('#mobile-direct-primary')
                        await action.click()
                        await page.wait_for_function("document.getElementById('mobile-direct-primary').textContent==='切换直连'")
                        assert await page.evaluate('MobileTerminal.transport') == 'relay'
                        await action.click()
                        await page.wait_for_function("MobileTerminal.connected && MobileTerminal.transport==='direct'")
                        await routes._close_peer(next(iter(routes.peers)))
                        await page.wait_for_function("MobileTerminal.connected && MobileTerminal.transport==='relay'")
                        assert await page.evaluate('MobileTerminal.active') == session.id
                        assert not routes.peers
                    finally:
                        await browser.close()


async def _check_routes(playwright, executable):
    async with isolated_host() as (daemon, _, relay_url):
        routes = daemon.direct_routes = DirectRoutes(daemon, executable)

        async def hello(conn, direct):
            await conn.send(json.dumps({'op': 'phone', 'code': 'local-test', 'token': daemon.token, 'reliable': True}))
            assert json.loads(await conn.recv())['op'] == 'ready'
            await conn.send(pack_json(OP_HELLO, {'token': daemon.token, 'multiplex': True, 'reliable': True,
                                                 **({'direct_webrtc': 1} if direct else {})}))
            return json.loads(await receive_op(conn, OP_HELLO_OK))

        async with connect(relay_url) as staging, connect(relay_url) as other:
            info = await hello(staging, True)
            assert info['capabilities']['direct_webrtc'] == 1
            assert 'direct_webrtc' not in (await hello(other, False))['capabilities']
            assert not routes.peers
            epoch = info['direct_runtime_epoch']

            async def exchange(offer):
                await staging.send(pack_json(OP_DIRECT_SIGNAL, {'action': 'offer', 'request_id': 'qa-1', 'sdp': offer}))
                answer = json.loads(await receive_op(staging, OP_DIRECT_SIGNAL, timeout=12))
                assert answer['request_id'] == 'qa-1' and answer['runtime_epoch'] == epoch
                await other.send(pack(OP_PING, b'separate Relay viewer'))
                assert await receive_op(other, OP_PONG) == b'separate Relay viewer'
                return answer

            assets = Path(__file__).resolve().parents[1] / 'src/supermonoagent/static'
            async with playwright.async_playwright() as runtime:
                browser = await runtime.chromium.launch(channel='msedge', headless=True)
                try:
                    page = await browser.new_page()
                    await page.add_script_tag(path=assets / 'terminal-client.js')
                    await page.add_script_tag(path=assets / 'direct-transport.js')
                    await page.expose_function('exchangeDirect', exchange)
                    result = await page.evaluate('''async (epoch) => {
                        const {socket,signal} = await SmaDirectTransport.open({exchange: window.exchangeDirect});
                        const C=TerminalClient, encode=new TextEncoder(), decode=new TextDecoder();
                        const make=(op,value)=>C.pack(op,encode.encode(typeof value==='string'?value:JSON.stringify(value)));
                        const expect=(op)=>new Promise((resolve,reject)=>{
                            const timeout=setTimeout(()=>reject(new Error('Direct test reply timed out')),4000);
                            socket.onmessage=event=>{
                                const frame=C.unpack(event.data);
                                if(frame.op===op){clearTimeout(timeout);resolve(decode.decode(frame.payload));}
                            };
                        });
                        const request=async(op,value,responseOp=op)=>{
                            const response=expect(responseOp);
                            socket.send(make(op,value));
                            return await response;
                        };
                        const target={direct_id:signal.direct_id,runtime_epoch:epoch};
                        const claim=JSON.parse(await request(27,{action:'claim',direct_id:signal.direct_id,ticket:signal.ticket}));
                        const hello=JSON.parse(await request(1,{multiplex:true,reliable:true},2));
                        const before=await request(10,'shadow ping',11);
                        const active=JSON.parse(await request(27,{action:'activate',...target}));
                        window.direct=socket;
                        window.directPing=()=>request(10,'active ping',11);
                        return {claim,active,before,multiplex:hello.capabilities.multiplex};
                    }''', epoch)
                    assert result['claim']['runtime_epoch'] == epoch
                    assert result['before'] == 'shadow ping' and result['active']['action'] == 'active'
                    assert result['multiplex']
                    await staging.close()
                    assert await page.evaluate('window.directPing()') == 'active ping'
                    await page.evaluate('window.direct.close()')
                    async with connect(relay_url) as restored:
                        assert (await hello(restored, True))['direct_runtime_epoch'] == epoch
                        await restored.send(pack(OP_PING, b'back on Relay'))
                        assert await receive_op(restored, OP_PONG) == b'back on Relay'
                finally:
                    await browser.close()
