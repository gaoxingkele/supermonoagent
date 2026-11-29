import asyncio

import pytest

from supermonoagent.direct_signaling import DirectBinding, DirectSignalError, DirectSignaling


OFFER = 'v=0\r\ns=offer\r\n'
ANSWER = 'v=0\r\ns=answer\r\n'


def binding(origin=None, *, owner='owner', room='room', epoch='epoch'):
    return DirectBinding(owner, room, epoch, object() if origin is None else origin)


def test_ticket_is_scoped_to_physical_peer_origin_and_runtime_and_consumed_once():
    async def exercise():
        launched = []
        closed = []

        async def open_peer(direct_id, sdp):
            launched.append((direct_id, sdp))
            return ANSWER

        async def close_peer(direct_id):
            closed.append(direct_id)

        signaling = DirectSignaling(open_peer, close_peer)
        scope = binding()
        answer = await signaling.offer(scope, OFFER)
        direct_id = answer['direct_id']
        assert answer['sdp'] == ANSWER and launched == [(direct_id, OFFER)]
        for wrong in (binding(), binding(scope.origin, owner='other'),
                      binding(scope.origin, room='other'), binding(scope.origin, epoch='new-epoch')):
            with pytest.raises(DirectSignalError, match='invalid_ticket'):
                signaling.claim(direct_id, answer['ticket'], peer_id=direct_id, binding=wrong)
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(direct_id, answer['ticket'], peer_id='other-peer', binding=scope)
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(direct_id, 'A' * 43, peer_id=direct_id, binding=scope)
        assert signaling.claim(direct_id, answer['ticket'], peer_id=direct_id, binding=scope) is scope
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(direct_id, answer['ticket'], peer_id=direct_id, binding=scope)
        await signaling.aclose()
        assert closed == []  # The physical peer now belongs to the authenticated data route.

    asyncio.run(exercise())


def test_disconnect_and_replacement_invalidate_before_cleanup():
    async def exercise():
        close_gate = asyncio.Event()
        closed = asyncio.Queue()

        async def open_peer(direct_id, sdp):
            return ANSWER

        async def close_peer(direct_id):
            await closed.put(direct_id)
            await close_gate.wait()

        signaling = DirectSignaling(open_peer, close_peer)
        scope = binding()
        first = await signaling.offer(scope, OFFER)
        replacement = await signaling.offer(scope, OFFER)
        assert first['direct_id'] != replacement['direct_id']
        assert await asyncio.wait_for(closed.get(), 1) == first['direct_id']
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(first['direct_id'], first['ticket'], peer_id=first['direct_id'], binding=scope)

        cleanup = asyncio.create_task(signaling.disconnect(scope.origin))
        assert await asyncio.wait_for(closed.get(), 1) == replacement['direct_id']
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(replacement['direct_id'], replacement['ticket'],
                            peer_id=replacement['direct_id'], binding=scope)
        close_gate.set()
        await cleanup
        await signaling.aclose()

    asyncio.run(exercise())


def test_offer_validation_and_attempt_limit_precede_peer_creation():
    async def exercise():
        launched = []

        async def open_peer(direct_id, sdp):
            launched.append(direct_id)
            return ANSWER

        async def close_peer(direct_id):
            pass

        signaling = DirectSignaling(open_peer, close_peer, max_attempts=1)
        for invalid in ('', 'x' * 100_000, 'v=0\n\x00', 'v=0\n\ud800', 'v=0\n' + '汉' * 11_000, None):
            with pytest.raises(DirectSignalError, match='invalid_sdp'):
                await signaling.offer(binding(), invalid)
        assert launched == []
        await signaling.offer(binding(), OFFER)
        with pytest.raises(DirectSignalError, match='busy'):
            await signaling.offer(binding(), OFFER)
        assert len(launched) == 1
        await signaling.aclose()

    asyncio.run(exercise())


def test_inflight_disconnect_prevents_the_offer_from_returning_a_ticket():
    async def exercise():
        opened = asyncio.Queue()
        release = asyncio.Event()
        closed = asyncio.Queue()

        async def open_peer(direct_id, sdp):
            await opened.put(direct_id)
            await release.wait()
            return ANSWER

        async def close_peer(direct_id):
            await closed.put(direct_id)

        signaling = DirectSignaling(open_peer, close_peer)
        scope = binding()
        negotiating = asyncio.create_task(signaling.offer(scope, OFFER))
        assert await asyncio.wait_for(opened.get(), 1)
        await signaling.disconnect(scope.origin)
        with pytest.raises(DirectSignalError, match='cancelled'):
            await asyncio.wait_for(negotiating, 1)
        assert closed.qsize() == 1
        await signaling.aclose()

    asyncio.run(exercise())


def test_offer_timeout_is_hard_and_late_peer_is_cleaned_up():
    async def exercise():
        cancelled = asyncio.Event()
        release = asyncio.Event()
        closed = asyncio.Queue()

        async def open_peer(direct_id, sdp):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return ANSWER

        async def close_peer(direct_id):
            await closed.put(direct_id)

        signaling = DirectSignaling(open_peer, close_peer, timeout=.02, max_attempts=1)
        with pytest.raises(DirectSignalError, match='timed_out'):
            await asyncio.wait_for(signaling.offer(binding(), OFFER), .5)
        await asyncio.wait_for(cancelled.wait(), 1)
        first_close = await asyncio.wait_for(closed.get(), 1)
        with pytest.raises(DirectSignalError, match='busy'):
            await signaling.offer(binding(), OFFER)
        release.set()
        assert await asyncio.wait_for(closed.get(), 1) == first_close
        await signaling.aclose()

    asyncio.run(exercise())


def test_unclaimed_ticket_expires_and_cancel_requires_exact_binding():
    async def exercise():
        closed = asyncio.Queue()

        async def open_peer(direct_id, sdp):
            return ANSWER

        async def close_peer(direct_id):
            await closed.put(direct_id)

        signaling = DirectSignaling(open_peer, close_peer, ticket_ttl=.02)
        scope = binding()
        first = await signaling.offer(scope, OFFER)
        assert not await signaling.cancel(binding(), first['direct_id'])
        assert await asyncio.wait_for(closed.get(), 1) == first['direct_id']
        with pytest.raises(DirectSignalError, match='invalid_ticket'):
            signaling.claim(first['direct_id'], first['ticket'], peer_id=first['direct_id'], binding=scope)
        second = await signaling.offer(scope, OFFER)
        assert await signaling.cancel(scope, second['direct_id'])
        assert await asyncio.wait_for(closed.get(), 1) == second['direct_id']
        assert not await signaling.cancel(scope, second['direct_id'])
        await signaling.aclose()

    asyncio.run(exercise())


def test_shutdown_awaits_in_progress_launcher_cleanup():
    async def exercise():
        started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closed = []

        async def open_peer(direct_id, sdp):
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cleaning.set()
                await release.wait()
                return ANSWER

        async def close_peer(direct_id):
            closed.append(direct_id)

        signaling = DirectSignaling(open_peer, close_peer)
        offering = asyncio.create_task(signaling.offer(binding(), OFFER))
        await asyncio.wait_for(started.wait(), 1)
        shutdown = asyncio.create_task(signaling.aclose())
        await asyncio.wait_for(cleaning.wait(), 1)
        await asyncio.sleep(0)
        assert not shutdown.done()
        release.set()
        await asyncio.wait_for(shutdown, 1)
        assert len(closed) == 2 and closed[0] == closed[1]
        await asyncio.gather(offering, return_exceptions=True)

    asyncio.run(exercise())
