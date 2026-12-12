"""Relay uplink scheduler keeps pings/live output ahead of bulk history replays."""
import asyncio

from supermonoagent.daemon import RelayUplinkScheduler, _frame_priority
from supermonoagent.history_context import pack_history_context
from supermonoagent.protocol import (
    OP_DAEMON_LOGS,
    OP_HELLO_OK,
    OP_OUTPUT,
    OP_PONG,
    OP_SESSIONS,
    OP_SNAPSHOT,
    pack,
)


def _history_frame(kind: str, data: bytes) -> bytes:
    meta = {
        'v': 2,
        'kind': kind,
        'cols': 80,
        'rows': 24,
        'epoch': 1,
        'partial': False,
        'reason': '',
        'end_position': len(data),
        'stream_id': '0' * 24,
    }
    return pack_history_context('s1', meta, data)


def test_frame_priority_classification():
    assert _frame_priority(pack(OP_PONG, b'1')) == 0
    assert _frame_priority(pack(OP_HELLO_OK, b'{}')) == 0
    assert _frame_priority(pack(OP_SESSIONS, b'{}')) == 0
    assert _frame_priority(pack(OP_DAEMON_LOGS, b'{}')) == 0
    assert _frame_priority(pack(OP_OUTPUT, b'hi')) == 1
    assert _frame_priority(_history_frame('output', b'live')) == 1
    assert _frame_priority(pack(OP_SNAPSHOT, b'snap')) == 2
    assert _frame_priority(_history_frame('snapshot', b'chunk')) == 2
    assert _frame_priority(_history_frame('resume', b'chunk')) == 2


def test_scheduler_prioritizes_control_and_live_over_bulk_and_preserves_order():
    async def run():
        sched = RelayUplinkScheduler()
        c1, c2 = object(), object()

        # Client 1 queues bulk history chunks, then its own live output, then a pong.
        b1_a = _history_frame('snapshot', b'c1-a')
        b1_b = _history_frame('resume', b'c1-b')
        live_1 = pack(OP_OUTPUT, b'c1-live')
        pong_1 = pack(OP_PONG, b'p1')

        # Client 2 queues bulk history, live output (on a different client), and sessions/pong.
        b2_a = _history_frame('snapshot', b'c2-a')
        live_2 = pack(OP_OUTPUT, b'c2-live')
        sessions_2 = pack(OP_SESSIONS, b'{"ok":true}')
        pong_2 = pack(OP_PONG, b'p2')

        sched.put(1, c1, b1_a)
        sched.put(1, c1, b1_b)
        sched.put(1, c1, live_1)  # must stay behind c1's own bulk frames
        sched.put(2, c2, live_2)  # c2 has no bulk yet -> jumps ahead of c1's bulk!
        sched.put(2, c2, b2_a)
        sched.put(1, c1, pong_1)  # control -> jumps ahead of everything
        sched.put(2, c2, sessions_2)
        sched.put(2, c2, pong_2)  # preserves FIFO with sessions_2

        order = [await sched.get() for _ in range(8)]
        frames = [(pid, frame) for pid, _client, frame in order]

        # 1. All control frames first, in FIFO order.
        assert frames[:3] == [(1, pong_1), (2, sessions_2), (2, pong_2)]
        # 2. Client 2's live output before any bulk frames.
        assert frames[3] == (2, live_2)
        # 3. Bulk frames interleave round-robin across clients, while c1's live_1 stays after c1's bulk.
        assert frames[4:] == [(1, b1_a), (2, b2_a), (1, b1_b), (1, live_1)]

    asyncio.run(run())


def test_scheduler_remove_purges_disconnected_client_only():
    async def run():
        sched = RelayUplinkScheduler()
        c1, c2 = object(), object()
        keep_ctrl = pack(OP_PONG, b'keep')
        keep_bulk = _history_frame('snapshot', b'keep')

        sched.put(1, c1, pack(OP_PONG, b'drop'))
        sched.put(1, c1, _history_frame('snapshot', b'drop'))
        sched.put(2, c2, keep_ctrl)
        sched.put(2, c2, keep_bulk)
        sched.remove(c1)

        first = await sched.get()
        second = await sched.get()
        assert first == (2, c2, keep_ctrl)
        assert second == (2, c2, keep_bulk)

    asyncio.run(run())


def test_hub_chunk_queue_paces_by_backpressure_and_cancels_on_unsubscribe():
    from supermonoagent.hub import CHUNK_INFLIGHT_LIMIT, Hub
    from supermonoagent.history_context import unpack_history_context
    from supermonoagent.protocol import unpack
    from test_client_integration import ControlledPty

    async def run():
        hub = Hub(pty_factory=lambda *_: ControlledPty())
        hub.persist = False
        hub.attach_loop(asyncio.get_running_loop())
        w_big = hub.open_window('Big', owner='tok')
        s_big = hub.open_cli(w_big.id, 'cmd')
        w_small = hub.open_window('Small', owner='tok')
        s_small = hub.open_cli(w_small.id, 'cmd')

        s_big.pump.remember(b'B' * (320 * 1024))
        s_small.pump.remember(b'S' * 4096)

        inflight = 0
        q: asyncio.Queue = asyncio.Queue(64)
        client = hub.attach(q, token='tok')
        client.multiplex = True
        client.history_context = True
        client.history_resume = True
        client.history_chunks = True
        client.backpressure = lambda: inflight

        # Subscribe to big first, then small: small (single chunk) still finishes immediately,
        # while big is paced at CHUNK_INFLIGHT_LIMIT instead of dumping all chunks at once.
        hub.set_subscriptions(client, [s_big.id, s_small.id])
        assert q.qsize() <= CHUNK_INFLIGHT_LIMIT + 1
        assert s_big.id in client.chunk_queues
        assert len(client.chunk_queues[s_big.id]) > 0

        # Simulate relay uplink holding CHUNK_INFLIGHT_LIMIT frames in-flight: hub must pause draining.
        inflight = CHUNK_INFLIGHT_LIMIT
        drained_before = []
        while not q.empty():
            drained_before.append(q.get_nowait())
        await asyncio.sleep(0.02)
        assert q.empty()

        # Verify small session's complete snapshot already arrived without waiting for big's remaining chunks.
        decoded = [unpack_history_context(unpack(f)[1]) for f in drained_before]
        assert any(sid == s_small.id and data == b'S' * 4096 for sid, _meta, data in decoded)

        # Unsubscribing big cancels all remaining unsent chunks immediately.
        hub.set_subscriptions(client, [s_small.id])
        assert s_big.id not in client.chunk_queues
        inflight = 0
        await asyncio.sleep(0.02)
        assert q.empty()
        hub.detach(client.key)

    asyncio.run(run())


def test_hub_live_output_stays_ordered_behind_pending_chunks():
    from supermonoagent.hub import Hub
    from supermonoagent.history_context import unpack_history_context
    from supermonoagent.protocol import unpack
    from test_client_integration import ControlledPty

    async def run():
        hub = Hub(pty_factory=lambda *_: ControlledPty())
        hub.persist = False
        hub.attach_loop(asyncio.get_running_loop())
        win = hub.open_window('Ordered', owner='tok')
        sess = hub.open_cli(win.id, 'cmd')
        sess.pump.remember(b'H' * (160 * 1024))

        q: asyncio.Queue = asyncio.Queue(64)
        client = hub.attach(q, token='tok')
        client.multiplex = True
        client.history_context = True
        client.history_resume = True
        client.history_chunks = True

        hub.set_subscriptions(client, [sess.id])
        assert sess.id in client.chunk_queues  # still draining chunks

        # Emit live output while snapshot chunks are still queued.
        sess.pty.inbox.put(b'LIVE-TAIL')

        received = []
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            while not q.empty():
                received.append(unpack_history_context(unpack(q.get_nowait())[1]))
            if any(meta['kind'] == 'output' and data == b'LIVE-TAIL' for _sid, meta, data in received):
                break
            await asyncio.sleep(0.01)

        assert received[-1][1]['kind'] == 'output'
        assert received[-1][2] == b'LIVE-TAIL'
        positions = [meta['end_position'] for _sid, meta, _data in received]
        assert positions == sorted(positions)
        assert b''.join(data for _sid, meta, data in received if meta['kind'] != 'output') == b'H' * (160 * 1024)
        hub.detach(client.key)

    asyncio.run(run())
