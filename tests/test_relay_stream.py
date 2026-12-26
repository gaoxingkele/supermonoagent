"""Tests for relay built-in per-session stream queue, single-upload fan-out, compression, and control lane."""
from __future__ import annotations

import asyncio
import json
import struct
import zlib

import pytest
import websockets
from websockets.asyncio.server import serve

from supermonoagent.daemon import Daemon, RelayUplinkScheduler, relay_uplink
from supermonoagent.history_context import pack_history_context
from supermonoagent.hub import Hub
from supermonoagent.protocol import OP_HELLO, OP_HELLO_OK, OP_OUTPUT, OP_PING, OP_PONG, OP_SUBSCRIBE, pack, pack_json, unpack
from supermonoagent.relay import Relay
from supermonoagent.relay_stream import (
    FANOUT_PHONE_ID,
    PriorityFrameQueue,
    SessionStreamBuffer,
    pack_fanout,
    unpack_fanout,
)
from test_client_integration import ControlledPty


def test_pack_unpack_fanout_compression_and_zip_bomb_guard():
    payload = ('\x1b[32mINFO\x1b[0m line output repeated many times ' * 200).encode('utf-8')
    frame = pack_history_context('s1', {'v': 2, 'kind': 'output', 'cols': 100, 'rows': 30, 'epoch': 1, 'partial': False, 'reason': '', 'end_position': len(payload), 'stream_id': '0123456789abcdef01234567'}, payload)
    packed = pack_fanout([1, 2, 3, 4, 5], frame, compress=True)
    assert struct.unpack_from('<I', packed, 0)[0] == FANOUT_PHONE_ID
    # Single compressed fan-out frame should be vastly smaller than 5 raw copies.
    assert len(packed) * 15 < len(frame) * 5

    targets, restored, meta = unpack_fanout(packed[4:])
    assert targets == [1, 2, 3, 4, 5]
    assert restored == frame
    assert meta['s'] == 's1' and meta['z'] == 1 and meta['seq'] == len(payload)

    # Zip-bomb (> 1 MiB decompressed) must be rejected.
    bomb = zlib.compress(b'A' * (1200 * 1024), level=9)
    bad_meta = json.dumps({'t': [1], 'z': 1}).encode('utf-8')
    with pytest.raises(ValueError, match='size limit'):
        unpack_fanout(struct.pack('<H', len(bad_meta)) + bad_meta + bomb)


def test_priority_queue_and_bounded_stream_buffer():
    q = PriorityFrameQueue(maxsize=4)
    for i in range(4):
        q.put_nowait(pack(OP_OUTPUT, f'chunk-{i}'.encode()))
    assert q.full()
    # Control frame jumps ahead even when data queue is full!
    pong = pack(OP_PONG, b'123')
    q.put_nowait(pong)
    assert q.get_nowait() == pong
    assert q.get_nowait() == pack(OP_OUTPUT, b'chunk-0')

    buf = SessionStreamBuffer(session_max_bytes=200, room_max_bytes=300, max_sessions=4)
    for seq in range(1, 6):
        buf.record('s1', seq * 50, 1, 'output', b'x' * 50, wire_bytes=20, deliveries=5)
    assert buf.stats()['buffered_bytes'] <= 200
    assert buf.stats()['fanout_deliveries'] == 25
    assert len(buf.replay_after('s1', 150, 1)) >= 1


def test_scheduler_coalesces_identical_live_frames_in_fifo_order():
    async def run():
        sched = RelayUplinkScheduler()
        f1 = pack(OP_OUTPUT, b's1\0hello')
        f2 = pack(OP_OUTPUT, b's1\0world')
        c1, c2, c3 = object(), object(), object()
        sched.put(1, c1, f1)
        sched.put(2, c2, f1)
        sched.put(3, c3, f1)
        sched.put(1, c1, f2)
        sched.put(2, c2, f2)

        t1, frame1 = await sched.get_batch()
        assert frame1 == f1
        assert [pid for pid, _ in t1] == [1, 2, 3]
        t2, frame2 = await sched.get_batch()
        assert frame2 == f2
        assert [pid for pid, _ in t2] == [1, 2]
    asyncio.run(run())


def test_relay_stream_fanout_control_lane_and_legacy_host_compat(tmp_path):
    async def run():
        relay = Relay(development=True)
        async with serve(relay.handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            url = f'ws://127.0.0.1:{port}/ws'

            # 1. Start a modern host using relay_uplink -> negotiates fanout + control_channel
            daemon = Daemon('tok-modern')
            daemon.hub = Hub(pty_factory=lambda *_: ControlledPty())
            daemon.hub.persist = False
            hub = daemon.hub
            daemon.relay_targets = [{'url': url, 'code': 'room-new', 'owner_secret': ''}]
            hub.attach_loop(asyncio.get_running_loop())
            win = hub.open_window('Codex', owner='tok-modern')
            session = hub.open_cli(win.id, 'cmd')
            uplink_task = asyncio.create_task(relay_uplink(daemon, url, 'room-new', '0'))

            try:
                async with asyncio.timeout(5):
                    while 'room-new' not in relay.rooms or relay.rooms['room-new'].host_ctrl is None:
                        await asyncio.sleep(0.02)
                room = relay.rooms['room-new']
                assert room.stream_fanout is True
                assert room.control_channel is True
                assert room.host_ctrl is not None

                # Invalid ctrl_token must be rejected with 4001.
                async with websockets.connect(url) as bad_ctrl:
                    await bad_ctrl.send(json.dumps({'op': 'host_ctrl', 'code': 'room-new', 'ctrl_token': 'wrong'}))
                    with pytest.raises(websockets.exceptions.ConnectionClosed) as exc:
                        await bad_ctrl.recv()
                    assert exc.value.code == 4001

                # Connect 4 legacy/standard desktop clients to room-new!
                clients = []
                for _ in range(4):
                    c = await websockets.connect(url)
                    await c.send(json.dumps({'op': 'phone', 'code': 'room-new', 'token': 'tok-modern', 'reliable': True}))
                    assert json.loads(await c.recv())['op'] == 'ready'
                    await c.send(pack_json(OP_HELLO, {'token': 'tok-modern', 'multiplex': True, 'history_context': 1, 'history_resume': 1}))
                    while True:
                        raw = await c.recv()
                        if isinstance(raw, bytes) and unpack(raw)[0] == OP_HELLO_OK:
                            break
                    await c.send(pack_json(OP_SUBSCRIBE, {'sessions': [session.id]}))
                    # Drain initial snapshot
                    while True:
                        raw = await asyncio.wait_for(c.recv(), timeout=3)
                        if isinstance(raw, bytes) and unpack(raw)[0] == 23:
                            break
                    clients.append(c)

                try:
                    # Emit a realistic 12 KiB burst -> host uploads 1 compressed fan-out frame, all 4 clients receive full text!
                    before_stats = room.stream_buffer.stats()
                    burst = ('\x1b[38;2;148;226;213mCODEX_BURST_LINE\x1b[0m ' * 300 + '\r\n').encode('utf-8')
                    session.pty.inbox.put(burst)
                    for c in clients:
                        received = bytearray()
                        async with asyncio.timeout(5):
                            while b'CODEX_BURST_LINE' not in received:
                                raw = await c.recv()
                                if isinstance(raw, bytes):
                                    received.extend(raw)
                        assert b'CODEX_BURST_LINE' in received

                    after_stats = room.stream_buffer.stats()
                    assert after_stats['fanout_frames'] > before_stats['fanout_frames']
                    assert after_stats['raw_bytes_fanned'] > after_stats['wire_bytes_in'] * 5

                    # Ping traverses host_ctrl and still works seamlessly if host_ctrl drops!
                    await clients[0].send(pack(OP_PING, b'ctrl-ping-1'))
                    async with asyncio.timeout(3):
                        while True:
                            raw = await clients[0].recv()
                            if isinstance(raw, bytes) and unpack(raw) == (OP_PONG, b'ctrl-ping-1'):
                                break

                    # Drop host_ctrl -> fallback to main host socket still replies OP_PONG!
                    if room.host_ctrl is not None:
                        await room.host_ctrl.close()
                        await asyncio.sleep(0.05)
                    await clients[0].send(pack(OP_PING, b'fallback-ping-2'))
                    async with asyncio.timeout(3):
                        while True:
                            raw = await clients[0].recv()
                            if isinstance(raw, bytes) and unpack(raw) == (OP_PONG, b'fallback-ping-2'):
                                break
                finally:
                    for c in clients:
                        await c.close()

                # 2. Legacy host (no stream_fanout / no control_channel) stays 100% compatible!
                async with websockets.connect(url) as legacy_host:
                    await legacy_host.send(json.dumps({'op': 'host', 'code': 'room-legacy', 'tokens': ['tok-old']}))
                    ack = json.loads(await legacy_host.recv())
                    assert ack['op'] == 'ready' and 'stream_fanout' not in ack and 'ctrl_token' not in ack
                    async with websockets.connect(url) as phone:
                        await phone.send(json.dumps({'op': 'phone', 'code': 'room-legacy', 'token': 'tok-old'}))
                        join = json.loads(await legacy_host.recv())
                        assert join['op'] == 'join'
                        assert json.loads(await phone.recv())['op'] == 'ready'
                        await legacy_host.send(struct.pack('<I', join['id']) + pack(OP_PONG, b'legacy-ok'))
                        assert unpack(await phone.recv()) == (OP_PONG, b'legacy-ok')
            finally:
                uplink_task.cancel()
                await asyncio.gather(uplink_task, return_exceptions=True)
                hub.close_session(session.id)

    asyncio.run(run())
