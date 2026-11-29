"""Bound one direct negotiation and one-time ticket to its Relay connection."""

import asyncio
from dataclasses import dataclass
import hashlib
import hmac
import secrets


MAX_SDP_BYTES = 32_768


class DirectSignalError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True, repr=False)
class DirectBinding:
    owner: str
    room: str
    runtime_epoch: str
    origin: object

    def matches(self, other):
        return (isinstance(other, DirectBinding) and self.origin is other.origin
                and (self.owner, self.room, self.runtime_epoch)
                == (other.owner, other.room, other.runtime_epoch))


@dataclass(slots=True, repr=False)
class _Attempt:
    direct_id: str
    binding: DirectBinding
    retired: asyncio.Future
    opener: asyncio.Task
    digest: bytes | None = None
    expires_at: float = 0
    timer: asyncio.TimerHandle | None = None
    close_after_open: bool = False


def _valid_sdp(sdp):
    if (not isinstance(sdp, str) or len(sdp) > MAX_SDP_BYTES or '\x00' in sdp
            or not sdp.startswith(('v=0\r\n', 'v=0\n'))):
        return False
    try:
        return len(sdp.encode('utf-8')) <= MAX_SDP_BYTES
    except UnicodeEncodeError:
        return False


class DirectSignaling:
    """Run on the Relay event loop. The caller supplies the live auth binding.

    ``open_peer(direct_id, sdp)`` returns answer SDP for a fresh physical peer.
    ``close_peer(direct_id)`` must tolerate partial or repeated cleanup. The
    peer handler supplies its own launch ID as ``peer_id`` to ``claim``, never
    an ID supplied by the remote peer. A successful claim transfers cleanup.
    """

    def __init__(self, open_peer, close_peer, *, timeout=10, ticket_ttl=10, max_attempts=8):
        if not 0 < timeout <= 10 or not 0 < ticket_ttl <= 30 or not 1 <= max_attempts <= 64:
            raise ValueError('invalid_direct_limits')
        self._open_peer = open_peer
        self._close_peer = close_peer
        self._timeout = timeout
        self._ticket_ttl = ticket_ttl
        self._max_attempts = max_attempts
        self._attempts = {}
        self._opening = {}
        self._closing = {}
        self._closed = False

    async def offer(self, binding, sdp):
        if self._closed:
            raise DirectSignalError('unavailable')
        if (not isinstance(binding, DirectBinding) or binding.origin is None or any(
                not isinstance(item, str) or not 1 <= len(item) <= 128
                for item in (binding.owner, binding.room, binding.runtime_epoch))):
            raise DirectSignalError('invalid_scope')
        if not _valid_sdp(sdp):
            raise DirectSignalError('invalid_sdp')
        if len(self._attempts.keys() | self._opening.keys() | self._closing.keys()) >= self._max_attempts:
            raise DirectSignalError('busy')

        previous = self._find_origin(binding.origin)
        if previous is not None:
            self._retire(previous)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        direct_id = secrets.token_hex(16)
        opener = loop.create_task(self._open_peer(direct_id, sdp))
        attempt = _Attempt(direct_id, binding, loop.create_future(), opener)
        self._attempts[direct_id] = attempt
        self._opening[direct_id] = opener
        opener.add_done_callback(lambda task: self._opened(attempt, task))

        try:
            await asyncio.wait((opener, attempt.retired), timeout=max(0, deadline - loop.time()),
                               return_when=asyncio.FIRST_COMPLETED)
            if attempt.retired.done():
                raise DirectSignalError('cancelled')
            if not opener.done() or loop.time() >= deadline:
                raise DirectSignalError('timed_out')
            if opener.cancelled() or opener.exception() is not None:
                raise DirectSignalError('unavailable')
            answer = opener.result()
            if not _valid_sdp(answer):
                raise DirectSignalError('unavailable')
            ticket = secrets.token_urlsafe(32)
            attempt.digest = hashlib.sha256(ticket.encode('ascii')).digest()
            attempt.expires_at = min(deadline, loop.time() + self._ticket_ttl)
            attempt.timer = loop.call_at(attempt.expires_at, self._retire, attempt)
            return {'direct_id': direct_id, 'sdp': answer, 'ticket': ticket}
        except (DirectSignalError, asyncio.CancelledError):
            self._retire(attempt)
            raise

    def claim(self, direct_id, ticket, *, peer_id, binding):
        if (not isinstance(direct_id, str) or len(direct_id) != 32 or direct_id != peer_id
                or not isinstance(ticket, str) or len(ticket) != 43 or not ticket.isascii()):
            raise DirectSignalError('invalid_ticket')
        attempt = self._attempts.get(direct_id)
        if attempt is None or attempt.digest is None or not attempt.binding.matches(binding):
            raise DirectSignalError('invalid_ticket')
        if asyncio.get_running_loop().time() >= attempt.expires_at:
            self._retire(attempt)
            raise DirectSignalError('invalid_ticket')
        if not hmac.compare_digest(attempt.digest, hashlib.sha256(ticket.encode('ascii')).digest()):
            raise DirectSignalError('invalid_ticket')
        del self._attempts[direct_id]
        attempt.timer.cancel()
        return attempt.binding

    async def cancel(self, binding, direct_id):
        attempt = self._attempts.get(direct_id) if isinstance(direct_id, str) else None
        if attempt is None or not attempt.binding.matches(binding):
            return False
        await asyncio.shield(self._retire(attempt))
        return True

    async def disconnect(self, origin):
        attempt = self._find_origin(origin)
        if attempt is not None:
            await asyncio.shield(self._retire(attempt))

    async def aclose(self):
        self._closed = True
        for attempt in tuple(self._attempts.values()):
            self._retire(attempt)
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._opening.values())),
                             return_exceptions=True)
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._closing.values())))

    def _find_origin(self, origin):
        return next((attempt for attempt in self._attempts.values() if attempt.binding.origin is origin), None)

    def _retire(self, attempt):
        direct_id = attempt.direct_id
        if self._attempts.pop(direct_id, None) is None:
            return None
        if attempt.timer is not None:
            attempt.timer.cancel()
        attempt.retired.set_result(None)
        if not attempt.opener.done():
            attempt.close_after_open = True
            attempt.opener.cancel()
        return self._request_close(direct_id)

    def _opened(self, attempt, opener):
        del self._opening[attempt.direct_id]
        if opener.cancelled():
            return
        opener.exception()
        if attempt.close_after_open:
            # A launcher that completed after cancellation may have created a
            # peer after the first cleanup started. Close again after it.
            self._request_close(attempt.direct_id)

    def _request_close(self, direct_id):
        earlier = self._closing.get(direct_id)

        async def close():
            try:
                if earlier is not None:
                    await earlier
                await self._close_peer(direct_id)
            except Exception:
                # Never expose an engine's diagnostics or peer material.
                pass
            finally:
                if self._closing.get(direct_id) is asyncio.current_task():
                    del self._closing[direct_id]

        task = asyncio.create_task(close())
        self._closing[direct_id] = task
        return task
