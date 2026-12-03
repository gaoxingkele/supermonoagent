"""Read verified conversation metadata over a configured owner's SMP connection."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import re
import time
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, replace
from inspect import signature
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .conversation_contract import JournalError, checked_id, checked_integer, checked_label, decode_json
from .protocol import MAX_FRAME, OP_HELLO, OP_HELLO_OK, OP_JOURNAL, ProtocolError, pack_json, unpack


_PAGE_SIZE = 12
_POLL_JOURNALS = 8
_ARCHIVE_JOURNALS = 2
_MAX_TRACKED = 128
_POLL_TIMEOUT = 12
_PAGE_TIMEOUT = 7
_ARCHIVE_TIMEOUT = 1
_ARCHIVE_BACKOFF = 120
_RECENT_ARCHIVE_SECONDS = 1800
_LIST_INTERVAL = 30
_MAX_TIMESTAMP = 253402300799
_CURSOR_BYTES = 2048
_INSPECT_LIMIT = 24
_INSPECT_TIMEOUT = 11.5
_INSPECT_STATUS_TIMEOUT = 1.0
_INSPECT_RECONNECTS = 4
_INSPECT_STATUS_RETRIES = 2
_TERMINAL = ('ended', 'interrupted')
_FINAL_PROOFS = frozenset({'provider_final_phase', 'provider_terminal_result', 'user_attestation'})
_PROVIDERS = ('codex', 'claude', 'claude-code')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]')
_PATH_LABEL = re.compile(r'[a-z]:[\\/]|\\\\|(?:^|[\s(])/(?:[^\s/])|file://', re.IGNORECASE)
_NO_PROXY = {'proxy': None} if 'proxy' in signature(connect).parameters else {}
_CHECKPOINT_FIELDS = frozenset({'version', 'source_id', 'host_installation_id', 'journals',
                               'next_index', 'archive_index'})
_JOURNAL_FIELDS = frozenset({'journal_id', 'window_id', 'session_id', 'generation', 'window',
                            'cursor', 'seq', 'notice', 'archive_until'})


class _PinnedSocket(connect):
    def process_redirect(self, exc):
        # Never forward an owner credential to a redirect target.
        return exc


def _loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _endpoint(value, room):
    if (not isinstance(value, str) or not 0 < len(value) <= 512
            or any(ord(ch) <= 32 or ord(ch) == 127 or ch in '\\?#' for ch in value)):
        raise ValueError
    uri = urlsplit(value)
    host = uri.hostname or ''
    local = _loopback(host)
    if (not host or uri.username is not None or uri.password is not None
            or uri.port == 0 or uri.scheme not in {'ws', 'wss'} or uri.scheme == 'ws' and not local
            or not room and not local):
        raise ValueError
    path = '/ws' if room and uri.path in ('', '/') else uri.path or '/'
    return urlunsplit((uri.scheme, uri.netloc, path, '', ''))


@dataclass(frozen=True)
class _Journal:
    journal_id: str
    window_id: str
    session_id: str
    generation: str
    window: str
    cursor: str | None = None
    seq: int = 0
    notice: str | None = None
    archive_until: float | None = None

    @property
    def target(self):
        return self.window_id, self.session_id, self.generation


def _stamp(value):
    if type(value) not in (int, float) or not 0 < value <= _MAX_TIMESTAMP or not math.isfinite(value):
        raise JournalError('invalid_source_response')
    return float(value)


def _display(value, size, token):
    if not isinstance(value, str):
        return ''
    bounded = _CONTROL.sub('', value).replace(token, '[redacted]').strip()[:size]
    return '' if token in bounded else bounded


def _source_id(value, token):
    identifier = checked_id(value)
    if token in identifier:
        raise JournalError('invalid_source_response')
    return identifier


def _checked_cursor(value, token):
    if value is not None:
        checked_label(value, _CURSOR_BYTES)
        if len(value.encode('utf-8')) > _CURSOR_BYTES or token in value:
            raise JournalError('invalid_source_response')
    return value


_NETWORK_ERRORS = (WebSocketException, ProtocolError, OSError, TimeoutError, UnicodeError)


def _authority_refused(exc):
    return (isinstance(exc, JournalError) and exc.code in ('source_unauthorized', 'source_identity_changed')
            or isinstance(exc, ConnectionClosed) and exc.rcvd is not None and exc.rcvd.code == 4001)


async def _receive(socket, opcode, request_id=None):
    for _ in range(32):
        frame = await socket.recv()
        if not isinstance(frame, bytes):
            continue
        op, body = unpack(frame)
        if op != opcode:
            continue
        value = decode_json(body)
        if request_id is None or value.get('request_id') == request_id:
            return value
    raise JournalError('invalid_source_response')


async def _request(socket, action, params):
    request_id = uuid4().hex
    await socket.send(pack_json(OP_JOURNAL, {'request_id': request_id, 'action': action, 'params': params}))
    reply = await _receive(socket, OP_JOURNAL, request_id)
    if reply.get('ok') is not True:
        error = reply.get('error')
        if error == 'not_found':
            return None
        if error in ('permission_denied', 'owner_required'):
            raise JournalError('source_unauthorized')
        if action == 'list' and error == 'invalid_cursor':
            raise JournalError('invalid_cursor')
        raise JournalError('source_unavailable')
    if not isinstance(reply.get('result'), dict):
        raise JournalError('invalid_source_response')
    return reply['result']


def _live_journals(hello, token):
    result = {}
    windows = hello.get('windows', [])
    if not isinstance(windows, list):
        raise JournalError('invalid_source_response')
    for window in windows:
        if not isinstance(window, dict) or not isinstance(window.get('sessions'), list):
            raise JournalError('invalid_source_response')
        for session in window['sessions']:
            if not isinstance(session, dict) or not session.get('journal_id'):
                continue
            journal = _Journal(_source_id(session['journal_id'], token), _source_id(window.get('id'), token),
                               _source_id(session.get('id'), token), _source_id(session.get('process_generation'), token),
                               _display(window.get('title'), 128, token))
            if journal.journal_id in result:
                raise JournalError('invalid_source_response')
            result[journal.journal_id] = journal
            if len(result) == _MAX_TRACKED:
                return result
    return result


def _diagnostic_label(value, token):
    label = _display(value, 128, token)
    return '' if _PATH_LABEL.search(label) else label


def _diagnostic_windows(hello, token):
    windows = hello.get('windows', [])
    if not isinstance(windows, list):
        raise JournalError('invalid_source_response')
    machine = _diagnostic_label(hello.get('machine'), token)
    rows, sessions, journals = [], set(), set()
    for window in windows:
        if not isinstance(window, dict) or not isinstance(window.get('sessions'), list):
            raise JournalError('invalid_source_response')
        title = _diagnostic_label(window.get('title'), token)
        for session in window['sessions']:
            if not isinstance(session, dict):
                continue
            window_id = _source_id(window.get('id'), token)
            session_id = _source_id(session.get('id'), token)
            journal_id = _source_id(session['journal_id'], token) if session.get('journal_id') else None
            generation = (_source_id(session['process_generation'], token)
                          if session.get('process_generation') else None)
            if session_id in sessions or journal_id is not None and journal_id in journals:
                raise JournalError('source_identity_changed')
            sessions.add(session_id)
            if journal_id is not None:
                journals.add(journal_id)
            if len(rows) < _INSPECT_LIMIT:
                rows.append(dict(journal_id=journal_id, machine=machine, window=title, window_id=window_id,
                                 session_id=session_id, generation=generation, state='unavailable'))
    return len(sessions), rows


def _recording_state(manifest):
    storage = manifest.get('storage')
    if (not isinstance(storage, dict) or storage.get('available') is not True
            or storage.get('closed') is True):
        return 'unavailable', None
    error = storage.get('error')
    if error == 'capture_gap' or not error and manifest.get('local_error') == 'capture_gap':
        return 'capture_gap', None
    if error:
        return 'unavailable', None
    source = manifest.get('source')
    if not isinstance(source, dict):
        return 'unverified', None
    provider = source.get('provider')
    safe_provider = provider if provider in _PROVIDERS else None
    if source.get('bound') is False and provider is None and source.get('origin') != 'managed':
        return 'unbound', None
    if source.get('bound') is True and source.get('healthy') is True and source.get('supported') is True:
        if source.get('origin') != 'managed':
            return 'bound', safe_provider
        if source.get('provider_root_confirmed') is True:
            return 'managed', safe_provider
    return 'unverified', safe_provider


class CockpitSource:
    def __init__(self, source_id: str, endpoint: str, room: str, token: str, *, legacy_journal_root=None):
        try:
            self.source_id = checked_id(source_id)
            self.room = checked_label(room, 128, empty=True)
            self._token = checked_label(token, 4096)
            self.endpoint = _endpoint(endpoint, room)
            # The protocol encoder must never see malformed UTF-16 from local configuration.
            for value in (self.room, self._token, self.endpoint):
                value.encode('utf-8')
            if any(self._token in value for value in (self.source_id, self.endpoint, self.room)):
                raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise ValueError('invalid_source') from None
        self._legacy = None
        if legacy_journal_root is not None:
            uri = urlsplit(self.endpoint)
            if uri.scheme != 'ws' or uri.hostname != '127.0.0.1' or self.room:
                raise ValueError('invalid_source')
            from .cockpit_legacy_journal import LegacyJournalReader
            self._legacy = LegacyJournalReader(legacy_journal_root)
        self.last_error = None
        self.catching_up = False
        self._installation = None
        self._journals = {}
        self._next_index = 0
        self._archive_index = 0
        self._archive_after = 0.0
        self._list_after = 0.0
        self._list_cursor = None
        self._lock = asyncio.Lock()

    @property
    def host_installation_id(self):
        return self._installation

    def pin_installation(self, installation):
        self._installation = self._check_installation(installation, self._installation)

    async def verify_enrollment(self, expected=None):
        """Prove the relay owner and installation before saving a new subscription."""
        async with asyncio.timeout(_PAGE_TIMEOUT):
            async with _PinnedSocket(self.endpoint, open_timeout=3, close_timeout=.25,
                    max_size=MAX_FRAME + 4, max_queue=8, **_NO_PROXY) as socket:
                hello = await self._owner_hello(socket)
                installation = hello.get('host_installation_id')
                if installation is None:
                    journal = next(iter(_live_journals(hello, self._token).values()), None)
                    if journal is None:
                        raise JournalError('source_identity_unknown')
                    manifest = await _request(socket, 'status', {'journal_id': journal.journal_id})
                    if (not manifest or manifest.get('journal_id') != journal.journal_id or
                            tuple(manifest.get(key) for key in ('window_id', 'session_id', 'process_generation')) != journal.target):
                        raise JournalError('source_identity_changed')
                    installation = manifest.get('host_installation_id')
                self.pin_installation(self._check_installation(installation, expected))
                return self._installation, _display(hello.get('machine'), 128, self._token)

    def checkpoint(self) -> dict:
        """Export bounded positions, with no endpoint or owner credential."""
        verified = self._installation is not None
        return {'version': 1, 'source_id': self.source_id, 'host_installation_id': self._installation,
                'journals': [asdict(item) for item in self._journals.values()] if verified else [],
                'next_index': self._next_index if verified else 0,
                'archive_index': self._archive_index if verified else 0}

    def restore_checkpoint(self, payload) -> bool:
        """Restore a checkpoint for the same configured route, without weakening its pin."""
        if (self._lock.locked() or not isinstance(payload, dict) or payload.keys() != _CHECKPOINT_FIELDS
                or type(payload['version']) is not int or payload['version'] != 1
                or payload['source_id'] != self.source_id or not isinstance(payload['journals'], list)
                or len(payload['journals']) > _MAX_TRACKED):
            return False
        try:
            next_index, archive_index = (checked_integer(payload[key], 0, _MAX_TRACKED + _POLL_JOURNALS)
                                         for key in ('next_index', 'archive_index'))
            installation = payload['host_installation_id']
            if installation is None:
                if payload['journals'] or next_index or archive_index:
                    return False
                installation = self._installation  # A failed initial write can roll back positions.
            else:
                installation = self._check_installation(installation, self._installation)
            journals = {}
            for item in payload['journals']:
                journal = self._restore_journal(item)
                prior = self._journals.get(journal.journal_id)
                if journal.journal_id in journals or prior is not None and prior.target != journal.target:
                    return False
                journals[journal.journal_id] = journal
        except (JournalError, UnicodeError):
            return False
        self._installation, self._journals = installation, journals
        self._next_index, self._archive_index = next_index, archive_index
        self._list_cursor = None
        self._list_after = 0.0
        return True

    def _restore_journal(self, item):
        if not isinstance(item, dict) or item.keys() != _JOURNAL_FIELDS:
            raise JournalError('invalid_checkpoint')
        for key in ('journal_id', 'window_id', 'session_id', 'generation'):
            _source_id(item[key], self._token)
        window = item['window']
        if (not isinstance(window, str) or len(window) > 128 or _CONTROL.search(window)
                or self._token in window):
            raise JournalError('invalid_checkpoint')
        _checked_cursor(item['cursor'], self._token)
        checked_integer(item['seq'])
        notice, until = item['notice'], item['archive_until']
        if (notice is None) != (until is None) or notice is not None and notice not in _TERMINAL:
            raise JournalError('invalid_checkpoint')
        if until is not None and (type(until) not in (int, float)
                or not 0 < until <= _MAX_TIMESTAMP + _RECENT_ARCHIVE_SECONDS):
            raise JournalError('invalid_checkpoint')
        return _Journal(**item)

    async def poll(self) -> list[dict]:
        async with self._lock:
            self.catching_up = False
            try:
                return await self._poll()
            except JournalError as exc:
                self.last_error = exc.code if exc.code in {
                    'source_unsupported', 'source_unauthorized', 'source_identity_changed',
                    'invalid_source_response', 'source_slow', 'source_access_unknown',
                } else 'source_unavailable'
            except ConnectionClosed as exc:
                self.last_error = ('source_unauthorized' if exc.rcvd is not None and exc.rcvd.code == 4001
                                   else 'source_unavailable')
            except _NETWORK_ERRORS:
                self.last_error = 'source_unavailable'
            return []

    async def _poll(self):
        async with _PinnedSocket(self.endpoint, open_timeout=3, close_timeout=1,
                                 max_size=MAX_FRAME + 4, max_queue=8, **_NO_PROXY) as socket:
            out = []
            async with asyncio.timeout(_PAGE_TIMEOUT):
                installation, machine, live, projection_options = await self._identify(socket)
            journals = self._tracked_journals(live)
            deadline = time.monotonic() + _POLL_TIMEOUT
            selected, index = self._selection(list(live), self._next_index, _POLL_JOURNALS)
            installation, read, interrupted = await self._read_journals(
                socket, journals, selected, installation, machine, out, deadline, projection_options=projection_options)
            next_index = index + read
            if interrupted and not read:
                # One stalled journal must not starve other live windows.
                self._next_index = next_index + 1
                raise JournalError(interrupted)

            if not interrupted and time.monotonic() < deadline:
                installation = await self._poll_archives(
                    socket, journals, live, installation, machine, out, deadline, projection_options=projection_options)
            if projection_options.get('legacy'):
                # The owner token may have been revoked during a disk read.
                # Confirm the same live connection before committing its page.
                async with asyncio.timeout(_PAGE_TIMEOUT):
                    await self._owner_hello(socket)

        self._journals, self._installation = journals, installation
        self._next_index = next_index
        self.last_error = None
        return sorted(out, key=lambda item: (item['timestamp'], item['journal_id'], item['seq']))

    async def _identify(self, socket):
        hello = await self._owner_hello(socket)
        installation = hello.get('host_installation_id')
        installation = (self._check_installation(installation, self._installation)
                        if installation is not None else self._installation)
        capabilities = hello['capabilities']
        outcome_capability = capabilities.get('cockpit_turn_outcomes')
        scan_capability = capabilities.get('cockpit_bounded_scan')
        options = {}
        if type(outcome_capability) is int and outcome_capability == 1:
            options['include_outcomes'] = True
            if type(scan_capability) is int and scan_capability == 1:
                options['bounded_scan'] = True
        elif self._legacy is not None:
            installation = self._check_installation(self._legacy.installation, installation)
            options['legacy'] = True
        return installation, _display(hello.get('machine'), 128, self._token), _live_journals(hello, self._token), options

    async def _owner_hello(self, socket):
        if self.endpoint.startswith('ws:'):
            peer = socket.remote_address
            if not isinstance(peer, tuple) or not peer or not _loopback(peer[0]):
                raise JournalError('source_unauthorized')
        if self.room:
            await socket.send(json.dumps({'op': 'phone', 'code': self.room,
                                          'token': self._token, 'reliable': True}))
            try:
                ready = await socket.recv()
            except ConnectionClosed as error:
                # Existing relays use a bare 4001 for both absent rooms and
                # bad tokens. Keep previously authorized local history, but
                # treat current source authorization as unverified.
                close = error.rcvd
                if self._installation is not None and close and close.code == 4001 and not close.reason:
                    raise JournalError('source_access_unknown') from None
                raise
            if decode_json(ready).get('op') != 'ready':
                raise JournalError('source_unavailable')
        await socket.send(pack_json(OP_HELLO, dict(token=self._token, multiplex=True, reliable=True,
            conversation_journal=1, managed_conversation=1, managed_events=1)))
        hello = await _receive(socket, OP_HELLO_OK)
        capabilities = hello.get('capabilities')
        if not isinstance(capabilities, dict) or type(capabilities.get('conversation_journal')) is not int or (
                capabilities['conversation_journal'] != 1):
            raise JournalError('source_unsupported')
        service = hello.get('service')
        if not isinstance(service, dict) or service.get('owner_authenticated') is not True:
            raise JournalError('source_unauthorized')
        return hello

    async def _inspection_socket(self, stack, expected):
        socket = await stack.enter_async_context(_PinnedSocket(self.endpoint, open_timeout=3, close_timeout=.25,
            max_size=MAX_FRAME + 4, max_queue=8, **_NO_PROXY))
        hello = await self._owner_hello(socket)
        identity = hello.get('host_installation_id')
        verified = self._check_installation(identity, expected) if identity is not None else None
        return socket, verified, _diagnostic_windows(hello, self._token)

    async def inspect_recording(self):
        """Inspect live recording metadata over a new, read-only owner connection."""
        rows, live_count, checked = [], 0, 0
        connected, installation = False, None
        expected = self._installation
        status = 'offline'
        timed_out = False
        try:
            async with asyncio.timeout(_INSPECT_TIMEOUT):
                async with AsyncExitStack() as stack:
                    socket, installation, (live_count, rows) = await self._inspection_socket(stack, expected)
                    connection_installation = installation
                    connected = True
                    current_roster, reconnects = None, 0
                    pending = deque((row, False) for row in rows)
                    retry_pass, scheduled_retries = False, 0
                    while pending:
                        row, retry = pending.popleft()
                        if retry and not retry_pass:
                            # Recheck the owner's authority and exact target on a
                            # fresh connection after inspecting the other windows.
                            socket = None
                            retry_pass = True
                        if row['journal_id'] is None or row['generation'] is None:
                            continue
                        target = row['window_id'], row['session_id'], row['generation']
                        if socket is None:
                            if reconnects >= _INSPECT_RECONNECTS:
                                break
                            reconnects += 1
                            await stack.aclose()
                            socket, connection_installation, (_, live_rows) = await self._inspection_socket(
                                stack, installation or expected)
                            installation = connection_installation or installation
                            current_roster = {item['journal_id']: (item['window_id'], item['session_id'], item['generation'])
                                              for item in live_rows if item['journal_id'] is not None}
                        if current_roster is not None:
                            fresh_target = current_roster.get(row['journal_id'])
                            if fresh_target is None:
                                continue
                            if fresh_target != target:
                                raise JournalError('source_identity_changed')
                        prior = self._journals.get(row['journal_id'])
                        if prior is not None and prior.target != target:
                            raise JournalError('source_identity_changed')
                        try:
                            async with asyncio.timeout(_INSPECT_STATUS_TIMEOUT):
                                manifest = await _request(socket, 'status', {'journal_id': row['journal_id']})
                        except TimeoutError:
                            # A sidecar request may still occupy this socket's queue.
                            socket = None
                            timed_out = True
                            if not retry and scheduled_retries < _INSPECT_STATUS_RETRIES:
                                pending.append((row, True))
                                scheduled_retries += 1
                            continue
                        if manifest is None:
                            continue
                        if (manifest.get('journal_id') != row['journal_id']
                                or tuple(manifest.get(key) for key in ('window_id', 'session_id', 'process_generation')) != target):
                            raise JournalError('source_identity_changed')
                        if manifest.get('host_installation_id') is not None:
                            installation = connection_installation = self._check_installation(
                                manifest['host_installation_id'], installation or expected)
                        elif connection_installation is None and (installation or expected):
                            continue
                        row['state'], provider = _recording_state(manifest)
                        if provider is not None and self._token not in provider:
                            row['provider'] = provider
                        if row['state'] != 'unavailable':
                            checked += 1
                    status = 'connected' if checked == live_count else 'partial'
        except (JournalError, *_NETWORK_ERRORS) as exc:
            if _authority_refused(exc):
                return {'status': 'unauthorized', 'live_count': 0, 'windows': []}
            if isinstance(exc, JournalError) and exc.code == 'source_unsupported':
                return {'status': 'unsupported', 'live_count': 0, 'windows': []}
            if isinstance(exc, TimeoutError):
                status = 'partial' if checked else 'slow'
            else:
                status = 'partial' if connected else 'offline'
        if timed_out and not checked:
            status = 'slow'
        if installation is not None:
            if self._installation is not None and installation != self._installation:
                return {'status': 'unauthorized', 'live_count': 0, 'windows': []}
            for row in rows:
                row['host_installation_id'] = installation
        return {'status': status, 'live_count': live_count, 'windows': rows}

    def _tracked_journals(self, live):
        journals = {}
        for journal_id, journal in live.items():
            prior = self._journals.get(journal_id)
            if prior is not None and prior.target != journal.target:
                raise JournalError('source_identity_changed')
            journals[journal_id] = replace(prior, window=journal.window) if prior else journal
        now = time.time()
        for key, item in self._journals.items():
            if len(journals) == _MAX_TRACKED:
                break
            if key not in journals and (item.archive_until is None or item.archive_until > now):
                journals[key] = item
        return journals

    @staticmethod
    def _selection(ids, index, limit):
        index = index % len(ids) if ids else 0
        return (ids[index:] + ids[:index])[:limit], index

    async def _read_journals(self, socket, journals, selected, installation, machine, out, deadline, *,
                             projection_options, archive=False):
        read = 0
        for journal_id in selected:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                async with asyncio.timeout(min(remaining, _PAGE_TIMEOUT)):
                    updated, seen_installation, entries = await self._read_page(
                        socket, journals[journal_id], installation, machine, **projection_options)
            except (JournalError, *_NETWORK_ERRORS) as exc:
                if _authority_refused(exc):
                    raise
                return installation, read, 'source_slow' if isinstance(exc, TimeoutError) else 'source_unavailable'
            read += 1
            if updated is not None:
                journals[journal_id] = updated
                installation = seen_installation
                out.extend(entries)
            elif archive:
                del journals[journal_id]
        return installation, read, None

    async def _poll_archives(self, socket, journals, live, installation, machine, out, deadline, *, projection_options):
        if time.monotonic() >= self._archive_after:
            archive = [key for key in journals if key not in live]
            selected, index = self._selection(archive, self._archive_index, _ARCHIVE_JOURNALS)
            installation, read, interrupted = await self._read_journals(
                socket, journals, selected, installation, machine, out, deadline,
                projection_options=projection_options, archive=True)
            self._archive_index = index + read
            if interrupted:
                self._archive_index += 1
                self._archive_after = time.monotonic() + _ARCHIVE_BACKOFF
                return installation

        # Legacy list scans every journal on the host. Schedule it after live
        # pages and revisit only after a bounded wait and retry interval.
        remaining = deadline - time.monotonic()
        if projection_options.get('legacy') or time.monotonic() < self._list_after or remaining <= 0 or len(journals) >= _MAX_TRACKED:
            return installation
        try:
            async with asyncio.timeout(min(remaining, _ARCHIVE_TIMEOUT)):
                cursor = await self._add_recent(socket, journals, installation)
        except (JournalError, *_NETWORK_ERRORS) as exc:
            if _authority_refused(exc):
                raise
            if isinstance(exc, JournalError) and exc.code in {'invalid_cursor', 'invalid_source_response'}:
                self._list_cursor = None
            self._list_after = time.monotonic() + _ARCHIVE_BACKOFF
        else:
            self._list_cursor = cursor
            if cursor is None:
                self._list_after = time.monotonic() + _LIST_INTERVAL
            else:
                self.catching_up = True
        return installation

    async def _add_recent(self, socket, journals, installation):
        # A bounded recent read covers a session that closes between catalog polls.
        params = {'limit': _PAGE_SIZE}
        if self._list_cursor is not None:
            params['cursor'] = self._list_cursor
        result = await _request(socket, 'list', params)
        if result is None or not isinstance(result.get('journals'), list) or len(result['journals']) > _PAGE_SIZE:
            raise JournalError('invalid_source_response')
        cursor = _checked_cursor(result.get('next_cursor'), self._token)
        if cursor is not None and (cursor == self._list_cursor or not result['journals']):
            raise JournalError('invalid_source_response')
        since = time.time() - _RECENT_ARCHIVE_SECONDS
        for manifest in result['journals']:
            if len(journals) >= _MAX_TRACKED:
                break
            if (not isinstance(manifest, dict) or manifest.get('terminal_state') not in _TERMINAL
                    or _stamp(manifest.get('terminal_ended_at')) < since):
                continue
            self._check_installation(manifest.get('host_installation_id'), installation)
            journal_id = _source_id(manifest.get('journal_id'), self._token)
            if journal_id not in journals:
                journals[journal_id] = _Journal(journal_id, _source_id(manifest.get('window_id'), self._token),
                    _source_id(manifest.get('session_id'), self._token),
                    _source_id(manifest.get('process_generation'), self._token),
                    _display(manifest.get('title'), 128, self._token))
        return cursor

    def _check_installation(self, value, expected):
        actual = checked_id(value)
        if self._token in actual or expected is not None and actual != expected:
            raise JournalError('source_identity_changed')
        return actual

    async def _read_page(self, socket, journal, installation, machine, *, include_outcomes=False, bounded_scan=False,
                         legacy=False):
        if legacy:
            from .conversation_sources import joined_io
            page = await joined_io(self._legacy.page, journal.journal_id, journal.target, journal.cursor, _PAGE_SIZE)
            self.catching_up |= page['next_cursor'] is not None
            return self._apply_page(page, journal, installation, machine, include_outcomes=False, bounded_scan=True)
        params = {'journal_id': journal.journal_id, 'projection': 'conversation', 'limit': _PAGE_SIZE}
        if include_outcomes:
            params['include_outcomes'] = True
        if bounded_scan:
            params['bounded_scan'] = True
        if journal.cursor is not None:
            params['cursor'] = journal.cursor
        page = await _request(socket, 'read_page', params)
        if page is None:
            return None, installation, []
        return self._apply_page(page, journal, installation, machine, include_outcomes=include_outcomes,
                                bounded_scan=bounded_scan)

    def _apply_page(self, page, journal, installation, machine, *, include_outcomes, bounded_scan):
        if include_outcomes:
            from .conversation_contract import cockpit_outcome_state
        events, manifest = page.get('events'), page.get('journal')
        if (not isinstance(events, list) or len(events) > _PAGE_SIZE or not isinstance(manifest, dict)
                or manifest.get('journal_id') != journal.journal_id
                or tuple(manifest.get(key) for key in ('window_id', 'session_id', 'process_generation')) != journal.target):
            raise JournalError('source_identity_changed')
        installation = self._check_installation(manifest.get('host_installation_id'), installation)
        cursor = _checked_cursor(page.get('next_cursor'), self._token)
        resume = _checked_cursor(page.get('resume_cursor'), self._token)
        if cursor is not None:
            if cursor == journal.cursor or not events and not (bounded_scan and resume == cursor):
                raise JournalError('invalid_source_response')
        if resume is not None:
            if cursor is not None and resume != cursor:
                raise JournalError('invalid_source_response')
        latest = checked_integer(manifest.get('last_seq'))
        item_base = dict(source_id=self.source_id, host_installation_id=installation,
                        journal_id=journal.journal_id, machine=machine, window=journal.window,
                        window_id=journal.window_id, session_id=journal.session_id, generation=journal.generation)
        if any(self._token in value for value in (journal.journal_id, *journal.target)):
            raise JournalError('invalid_source_response')
        out, previous = [], 0
        for event in events:
            if not isinstance(event, dict):
                raise JournalError('invalid_source_response')
            previous = checked_integer(event.get('seq'), previous + 1, latest)
            if previous <= journal.seq:
                continue
            outcome = cockpit_outcome_state(event) if include_outcomes else None
            if outcome in ('failed', 'interrupted', 'blocked'):
                try:
                    event_id = _source_id(event.get('event_id'), self._token)
                    timestamp = _stamp(event.get('observed_at'))
                except JournalError:
                    continue
                out.append(dict(item_base, seq=previous, event_id=event_id, kind='state',
                    state='turn_' + outcome, text='', timestamp=timestamp))
                continue
            if event.get('kind') != 'assistant_final' or (
                    event.get('state') not in ('confirmed', 'completed')):
                continue
            proof = event.get('proof')
            if isinstance(proof, dict):
                proof = proof.get('kind')
            if not isinstance(proof, str) or proof not in _FINAL_PROOFS:
                continue
            event_id = checked_id(event.get('event_id'))
            if self._token in event_id:
                raise JournalError('invalid_source_response')
            text = _display(event.get('preview'), 1200, self._token)
            if text:
                out.append(dict(item_base, seq=previous, event_id=event_id, kind='final',
                    state=event['state'], text=text, timestamp=_stamp(event.get('observed_at'))))
        notice, archive_until = journal.notice, journal.archive_until
        state = manifest.get('terminal_state')
        if cursor is None and state in _TERMINAL and state != notice:
            timestamp = _stamp(manifest.get('terminal_ended_at'))
            identity = f'{installation}:{journal.journal_id}:{state}:{timestamp}'
            event_id = 'terminal-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]
            out.append(dict(item_base, seq=latest, event_id=event_id, kind='state', state=state,
                            text='', timestamp=timestamp))
            notice = state
            archive_until = timestamp + _RECENT_ARCHIVE_SECONDS
        # New hosts can advance past filtered rows at EOF. Legacy hosts keep
        # the tail page's start cursor and suppress already seen descriptors.
        through = latest if cursor is None and resume is not None else previous
        updated = replace(journal, cursor=resume or cursor or journal.cursor, seq=max(journal.seq, through),
                          notice=notice, archive_until=archive_until)
        return updated, installation, out
