"""P6 negotiation gates and Relay/Worker continuity on isolated loopback sockets."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import time

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosedError

from supermonoagent.daemon import relay_uplink
from supermonoagent.direct_peer import DirectPeer, DirectPeerClosed
from supermonoagent.direct_routes import DirectRoutes
from supermonoagent.direct_signaling import DirectSignaling
from supermonoagent.protocol import (
    OP_DIRECT_SIGNAL, OP_HELLO, OP_HELLO_OK, OP_OUTPUT, OP_PING, OP_PONG, OP_SUBSCRIBE,
    pack, pack_json, unpack, unpack_json,
)
from supermonoagent.relay import Relay
from test_client_integration import isolated_host, receive_op
from test_managed_conversation import FakeDriver
from test_worker_rpc import _repository, _rpc


OFFER = 'v=0\r\ns=P6 synthetic offer\r\n'
ANSWER = 'v=0\r\ns=P6 synthetic answer\r\n'
STUN = 'stun:example.test:3478'
DIRECT_OFFER = {'action': 'offer', 'request_id': 'p6-offer', 'sdp': OFFER}
WORKER_FLAGS = {'conversation_journal': 1, 'managed_conversation': 1, 'bots': 1, 'workers': 1}


class FixturePeer:
    def __init__(self):
        self.closed = asyncio.Event()

    async def recv(self):
        await self.closed.wait()
        raise DirectPeerClosed('test_peer_closed')

    async def close(self):
        self.closed.set()


class Responder:
    def __init__(self, monkeypatch, *, blocked=False):
        self.calls = []
        self.peer = FixturePeer()
        self.opening = asyncio.Event()
        self.interrupted = asyncio.Event()

        async def negotiate(_cls, path, sdp, ice_servers):
            self.calls.append((path, sdp, ice_servers))
            self.opening.set()
            if blocked:
                try:
                    await asyncio.Future()
                finally:
                    self.interrupted.set()
            return self.peer, ANSWER

        monkeypatch.setattr(DirectPeer, 'negotiate', classmethod(negotiate))


def include_responder(daemon, *, timeout=None):
    routes = daemon.direct_routes = DirectRoutes(daemon, Path(__file__), [STUN])
    if timeout is not None:
        routes.signals = DirectSignaling(routes._open, routes._close_peer, timeout=timeout)
    return routes


async def hello(socket, token, direct=True, room='local-test'):
    await socket.send(json.dumps(dict(op='phone', code=room, token=token, reliable=True)))
    assert json.loads(await socket.recv())['op'] == 'ready'
    flags = {'direct_webrtc': 1} if direct else {}
    await socket.send(pack_json(OP_HELLO, dict(token=token, multiplex=True, reliable=True,
                                              **WORKER_FLAGS, **flags)))
    return json.loads(await receive_op(socket, OP_HELLO_OK))


async def relay_ping(socket):
    marker = b'p6-relay-still-attached'
    await socket.send(pack(OP_PING, marker))
    async with asyncio.timeout(5):
        while True:
            frame = await socket.recv()
            if isinstance(frame, bytes):
                opcode, payload = unpack(frame)
                assert opcode != OP_DIRECT_SIGNAL, 'Unexpected OP27 on a Relay connection'
                if opcode == OP_PONG:
                    assert payload == marker
                    return


@asynccontextmanager
async def open_other_room(daemon):
    relay = Relay(development=True)
    async with serve(relay.handler, '127.0.0.1', 0) as server:
        address = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws'
        uplink = asyncio.create_task(relay_uplink(daemon, address, 'other-room', 'P6 other room'))
        try:
            async with asyncio.timeout(5):
                while address not in daemon.relay_live:
                    await asyncio.sleep(.01)
            yield address
        finally:
            uplink.cancel()
            await asyncio.gather(uplink, return_exceptions=True)


@pytest.mark.parametrize(('host_enabled', 'client_offer_flag'), [(False, True), (True, False), (True, True)],
                         ids=['default-off-host', 'legacy-viewer', 'both-opt-in'])
def test_mixed_hello_requires_both_opt_ins_and_an_explicit_offer(monkeypatch, host_enabled, client_offer_flag):
    responder = Responder(monkeypatch)

    async def run():
        async with isolated_host() as (daemon, _, relay_url):
            assert daemon.direct_routes is None
            routes = include_responder(daemon) if host_enabled else None
            async with connect(relay_url) as owner:
                info = await hello(owner, daemon.token, direct=client_offer_flag)
                negotiated = host_enabled and client_offer_flag
                assert (info['capabilities'].get('direct_webrtc') == 1) is negotiated
                assert ('direct_runtime_epoch' in info) is negotiated
                await relay_ping(owner)
                assert info['capabilities']['workers'] == 1
                assert not (await _rpc(owner, 'bot_list'))['workers']
                assert not responder.calls
                if routes is not None:
                    assert not routes.peers and not routes.launches
                    assert routes.ice_servers == (STUN,)
                if not negotiated:
                    await owner.send(pack_json(OP_DIRECT_SIGNAL, DIRECT_OFFER))
                    await relay_ping(owner)
                    assert not responder.calls

    asyncio.run(run())


def test_invalid_relay_token_and_valid_delegation_never_negotiate_direct(monkeypatch):
    responder = Responder(monkeypatch)

    async def run():
        async with isolated_host() as (daemon, _, relay_url):
            routes = include_responder(daemon)
            async with connect(relay_url) as unauthorized:
                await unauthorized.send(json.dumps(dict(op='phone', code='local-test', token='wrong', reliable=True)))
                with pytest.raises(ConnectionClosedError) as error:
                    await unauthorized.recv()
                assert error.value.rcvd.code == 4001

            daemon.relay_bindings.bind(relay_url, 'local-test', 'delegated-account', daemon.token)
            delegated = daemon.delegated_client(relay_url, 'local-test', daemon._relay_generations[relay_url], 731,
                {'account': 'delegated-account', 'expires': time.time() + 30}, 'p6-delegated-fixture')
            assert delegated is not None and daemon.client_authorized(delegated)
            try:
                _, payload = unpack(pack_json(OP_HELLO, dict(multiplex=True, reliable=True, direct_webrtc=1,
                                                            **WORKER_FLAGS)))
                response, close = await daemon._op(delegated, OP_HELLO, payload)
                assert close is None
                opcode, payload = unpack(response[0])
                assert opcode == OP_HELLO_OK
                capabilities = unpack_json(payload)['capabilities']
                assert capabilities['multiplex'] and 'direct_webrtc' not in capabilities and 'workers' not in capabilities
                _, offer = unpack(pack_json(OP_DIRECT_SIGNAL, DIRECT_OFFER))
                assert await daemon._op(delegated, OP_DIRECT_SIGNAL, offer) == ([], None)
                assert await daemon._op(delegated, OP_PING, b'delegated-relay') == ([pack(OP_PONG, b'delegated-relay')], None)
                assert not routes.peers and not routes.launches and not responder.calls
            finally:
                daemon.forget_relay_client(delegated)

    asyncio.run(run())


def test_cancelling_one_direct_candidate_preserves_relay_siblings_and_live_worker(tmp_path, monkeypatch):
    repo, _ = _repository(tmp_path)
    responder = Responder(monkeypatch)

    async def run():
        async with isolated_host() as (daemon, _, relay_url):
            routes = include_responder(daemon)
            drivers = []
            cancellation_checks = asyncio.Queue()
            original_cancel = routes.signals.cancel

            async def observe_cancel(binding, identity):
                result = await original_cancel(binding, identity)
                cancellation_checks.put_nowait((binding.room, result))
                return result

            routes.signals.cancel = observe_cancel

            def create_driver(*args, **kwargs):
                driver = FakeDriver(*args, **kwargs)
                drivers.append(driver)
                return driver

            daemon.managed.driver_factory = create_driver
            window = daemon.hub.open_window('PTY sibling', owner=daemon.token)
            session = daemon.hub.open_cli(window.id, 'cmd')
            async with (open_other_room(daemon) as other_room_url, connect(relay_url) as owner,
                        connect(relay_url) as sibling, connect(other_room_url) as other_room):
                info = await hello(owner, daemon.token)
                assert (await hello(sibling, daemon.token))['capabilities']['direct_webrtc'] == 1
                assert (await hello(other_room, daemon.token, room='other-room'))['capabilities']['direct_webrtc'] == 1
                await sibling.send(pack_json(OP_SUBSCRIBE, {'sessions': [session.id]}))
                await relay_ping(sibling)

                bot = (await _rpc(owner, 'bot_create_bot', name='P6 Worker', repo=str(repo),
                                  provider='codex', nonce='p6-bot'))['bot']
                item = (await _rpc(owner, 'bot_propose', bot_id=bot['bot_id'], title='P6 task',
                                   task='Read the fixture file', nonce='p6-item'))['work_item']
                start = dict(work_item_id=item['work_item_id'], nonce='p6-worker', approved=True)
                worker = (await _rpc(owner, 'bot_start', **start))['worker']
                async with asyncio.timeout(5):
                    while not drivers or not drivers[0].sent:
                        await asyncio.sleep(.01)

                assert not responder.calls
                await owner.send(pack_json(OP_DIRECT_SIGNAL, DIRECT_OFFER))
                answer = json.loads(await receive_op(owner, OP_DIRECT_SIGNAL))
                assert answer['runtime_epoch'] == info['direct_runtime_epoch']
                assert answer['sdp'] == ANSWER and len(answer['ticket']) == 43
                assert responder.calls == [(Path(__file__).resolve(), OFFER, (STUN,))]
                assert routes.peers[answer['direct_id']] is responder.peer

                cancel = dict(action='cancel', request_id='p6-cancel', direct_id=answer['direct_id'])
                for unrelated, room in ((sibling, 'local-test'), (other_room, 'other-room')):
                    await unrelated.send(pack_json(OP_DIRECT_SIGNAL, cancel))
                    assert await asyncio.wait_for(cancellation_checks.get(), 5) == (room, False)
                    await relay_ping(unrelated)
                    assert not responder.peer.closed.is_set()
                session.pty.inbox.put(b'while-direct-negotiating')
                assert (await receive_op(sibling, OP_OUTPUT)).endswith(b'while-direct-negotiating')

                await owner.send(pack_json(OP_DIRECT_SIGNAL, cancel))
                assert await asyncio.wait_for(cancellation_checks.get(), 5) == ('local-test', True)
                await asyncio.wait_for(responder.peer.closed.wait(), 5)
                await relay_ping(owner)
                await relay_ping(other_room)
                assert relay_url in daemon.relay_live and other_room_url in daemon.relay_live
                assert not routes.peers
                assert (await _rpc(sibling, 'bot_start', **start))['worker']['worker_id'] == worker['worker_id']
                workers = (await _rpc(other_room, 'bot_list'))['workers']
                assert [entry['worker_id'] for entry in workers] == [worker['worker_id']]
                assert len(drivers) == len(drivers[0].sent) == 1
                assert len(responder.calls) == 1

    asyncio.run(run())


def test_direct_timeout_does_not_close_relay_or_disable_worker_rpc(monkeypatch):
    responder = Responder(monkeypatch, blocked=True)

    async def run():
        async with isolated_host() as (daemon, _, relay_url):
            routes = include_responder(daemon, timeout=.2)
            async with connect(relay_url) as owner, connect(relay_url) as sibling:
                await hello(owner, daemon.token)
                await hello(sibling, daemon.token, direct=False)
                assert not responder.calls
                await owner.send(pack_json(OP_DIRECT_SIGNAL, DIRECT_OFFER))
                await asyncio.wait_for(responder.opening.wait(), 5)
                await relay_ping(sibling)
                result = json.loads(await receive_op(owner, OP_DIRECT_SIGNAL))
                assert result == {'request_id': 'p6-offer', 'error': 'timed_out'}
                await asyncio.wait_for(responder.interrupted.wait(), 5)
                await relay_ping(owner)
                await relay_ping(sibling)
                assert not (await _rpc(owner, 'bot_list'))['workers']
                assert relay_url in daemon.relay_live and not routes.peers
                assert len(responder.calls) == 1

    asyncio.run(run())
