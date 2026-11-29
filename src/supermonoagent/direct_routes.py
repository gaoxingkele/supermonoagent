"""Owner-scoped WebRTC negotiation on an existing Relay attachment."""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import time
from types import SimpleNamespace

from .direct_peer import DirectPeer, DirectPeerClosed
from .direct_signaling import DirectBinding, DirectSignalError, DirectSignaling, MAX_SDP_BYTES
from .protocol import OP_DIRECT_SIGNAL, OP_HELLO, OP_PING, OP_SUBSCRIBE, ProtocolError, pack_json, unpack, unpack_json


_IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')


class DirectSocket:
    """Reuse the existing daemon receiver after the native peer claims its ticket."""

    def __init__(self, peer, token, binding, direct_id, authorized, origin_current):
        self.peer, self.binding, self.direct_id = peer, binding, direct_id
        self.authorized, self.origin_current = authorized, origin_current
        self.remote_address = None
        self.request = SimpleNamespace(path='/ws', headers={'Authorization': 'Bearer ' + token})
        self.hello_seen = False
        self.active = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except DirectPeerClosed:
            raise StopAsyncIteration from None

    async def recv(self):
        while self.authorized():
            record = await self.peer.recv()
            try:
                opcode, payload = unpack(record)
                if not self.hello_seen:
                    if opcode != OP_HELLO:
                        break
                    body = unpack_json(payload)
                    if any(key in body for key in ('token', 'channel', 'session', 'account')):
                        break
                    self.hello_seen = True
                    return record
                if opcode == OP_DIRECT_SIGNAL:
                    body = unpack_json(payload)
                    if (self.active or not self.origin_current()
                            or body != {'action': 'activate', 'direct_id': self.direct_id,
                                        'runtime_epoch': self.binding.runtime_epoch}):
                        break
                    self.active = True
                    await self.send(pack_json(OP_DIRECT_SIGNAL, {'action': 'active', 'direct_id': self.direct_id}))
                elif self.active or opcode in (OP_PING, OP_SUBSCRIBE):
                    return record
                else:
                    break
            except ProtocolError:
                break
        raise DirectPeerClosed('direct_scope_ended')

    async def send(self, record):
        if not self.authorized():
            raise DirectPeerClosed('direct_scope_ended')
        await self.peer.send(record)

    async def close(self, code=1000, reason=''):
        await self.peer.close()


class DirectRoutes:
    def __init__(self, daemon, executable, ice_servers=()):
        self.daemon = daemon
        self.executable = Path(executable).resolve(strict=True)
        if not self.executable.is_file():
            raise ValueError('invalid_direct_responder')
        self.ice_servers = tuple(ice_servers)
        if len(self.ice_servers) > 4 or any(not isinstance(uri, str) or len(uri) > 256
                or not re.fullmatch(r'stun:[A-Za-z0-9.\[\]:-]+', uri) for uri in self.ice_servers):
            raise ValueError('invalid_direct_stun')
        self.peers = {}
        self.jobs = set()
        self.launches = {}
        self.signals = DirectSignaling(self._open, self._close_peer)

    def binding(self, client):
        events = getattr(self.daemon.managed, 'events', None)
        return (DirectBinding('owner', client.relay_room, events.runtime_epoch, client)
                if events is not None and client.relay_room and not client.channel and not client.delegated
                and client.token == self.daemon.token and self.daemon.client_authorized(client) else None)

    def _launch_job(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.jobs.add(task)

        def settled(job):
            self.jobs.discard(job)
            if not job.cancelled():
                job.exception()

        task.add_done_callback(settled)
        return task

    async def _open(self, identity, sdp):
        peer, answer = await DirectPeer.negotiate(self.executable, sdp, self.ice_servers)
        self.peers[identity] = peer
        return answer

    async def _close_peer(self, identity):
        peer = self.peers.pop(identity, None)
        if peer is not None:
            await peer.close()

    def disconnect(self, origin):
        self._launch_job(self.signals.disconnect(origin))

    def offer(self, client, payload):
        if len(payload) > MAX_SDP_BYTES + 4096:
            return
        body = unpack_json(payload)
        request_id = body.get('request_id')
        if not isinstance(request_id, str) or not _IDENTIFIER.fullmatch(request_id):
            return
        binding = self.binding(client)
        if binding is None or not client.direct_webrtc:
            return
        action = body.get('action')
        if action == 'offer' and set(body) == {'action', 'request_id', 'sdp'}:
            if id(client) in self.launches or len(self.peers) + len(self.launches) >= 8:
                self._reply(client, request_id, error='busy')
                return
            job = self._launch_job(self._offer(binding, request_id, body['sdp']))
            self.launches[id(client)] = job
            job.add_done_callback(lambda _job: self.launches.pop(id(client), None))
        elif action == 'cancel' and set(body) == {'action', 'request_id', 'direct_id'}:
            direct_id = body['direct_id']
            if isinstance(direct_id, str) and _IDENTIFIER.fullmatch(direct_id):
                self._launch_job(self.signals.cancel(binding, direct_id))

    def _reply(self, client, request_id, **fields):
        if self.binding(client) is not None:
            self.daemon.hub._send(client, pack_json(OP_DIRECT_SIGNAL, {'request_id': request_id, **fields}))

    async def _offer(self, binding, request_id, sdp):
        started = time.monotonic()
        try:
            answer = await self.signals.offer(binding, sdp)
        except DirectSignalError as error:
            self._reply(binding.origin, request_id, error=error.code)
            return
        if not binding.matches(self.binding(binding.origin)):
            await self.signals.cancel(binding, answer['direct_id'])
            return
        self._reply(binding.origin, request_id, **answer, runtime_epoch=binding.runtime_epoch,
                    host_setup_ms=round((time.monotonic()-started)*1000))
        self._launch_job(self._admit(binding, answer['direct_id']))

    async def _admit(self, binding, identity):
        peer = self.peers.get(identity)
        if peer is None:
            return
        origin = binding.origin
        try:
            opcode, payload = unpack(await peer.recv())
            if opcode != OP_DIRECT_SIGNAL:
                return
            current = self.binding(origin)
            body = unpack_json(payload)
            if (not binding.matches(current) or set(body) != {'action', 'direct_id', 'ticket'}
                    or body['action'] != 'claim' or body['direct_id'] != identity):
                return
            self.signals.claim(identity, body['ticket'], peer_id=identity, binding=current)
            token = origin.token
            routed = DirectSocket(peer, token, binding, identity,
                                  lambda: token == self.daemon.token and self.daemon.allowed(token),
                                  lambda: binding.matches(self.binding(origin)))
            await routed.send(pack_json(OP_DIRECT_SIGNAL, {'action': 'claimed', 'direct_id': identity,
                                                         'runtime_epoch': binding.runtime_epoch}))
            await self.daemon.handle_socket(routed)
        except (DirectSignalError, DirectPeerClosed, ProtocolError):
            pass
        finally:
            await self._close_peer(identity)

    async def aclose(self):
        await self.signals.aclose()
        for job in tuple(self.jobs):
            job.cancel()
        await asyncio.gather(*tuple(self.jobs), return_exceptions=True)
        await asyncio.gather(*(self._close_peer(identity) for identity in tuple(self.peers)))
