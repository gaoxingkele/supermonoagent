import asyncio
from copy import deepcopy
import hashlib
import json
import ssl
from http import HTTPStatus
from pathlib import Path
from time import monotonic

import pytest
from websockets.asyncio.server import serve

from supermonoagent import cockpit_feed_source
from supermonoagent import conversation_store
from supermonoagent import cockpit_legacy_journal
from supermonoagent.cockpit_feed_source import CockpitSource
from supermonoagent.conversation_contract import decode_json
from supermonoagent.protocol import OP_HELLO, OP_HELLO_OK, OP_JOURNAL, pack_json, unpack
from test_client_integration import isolated_host


_FINAL = {'kind': 'assistant_final', 'state': 'confirmed', 'proof': 'provider_terminal_result'}


@pytest.mark.parametrize('use_relay', [False, True])
def test_real_journal_pagination_resume_and_terminal_outcome(use_relay):
    async def run():
        async with isolated_host() as (daemon, direct, relay):
            calls = []
            original = daemon._op

            async def observed(client, opcode, data):
                if opcode == OP_JOURNAL:
                    calls.append(decode_json(data))
                else:
                    assert opcode == OP_HELLO
                return await original(client, opcode, data)

            daemon._op = observed
            window = daemon.hub.open_window('Local fixture', owner=daemon.token)
            session = daemon.hub.open_cli(window.id, 'cmd')
            store = daemon.journals.store
            store.append_raw(session.journal_id, b'sensitive raw terminal output')
            store.append_event(session.journal_id, dict(kind='user_input', actor='human',
                state='accepted', proof='app_submission'), 'sensitive user input')
            store.append_event(session.journal_id, dict(kind='assistant_candidate', state='unknown'),
                'intermediate output')
            for index in range(15):
                store.append_event(session.journal_id, _FINAL, f'Final {index}')
            room, endpoint = ('local-test', relay) if use_relay else ('', direct)
            source = CockpitSource('fixture', endpoint, room, daemon.token)
            first = await source.poll()
            first_cursor = source._journals[session.journal_id].cursor
            second = await source.poll()
            tail_cursor = source._journals[session.journal_id].cursor
            assert tail_cursor and tail_cursor != first_cursor
            assert source.last_error is None
            assert source.host_installation_id == store.host_installation_id
            assert [entry['text'] for entry in first + second] == [f'Final {index}' for index in range(15)]
            assert all(entry['kind'] == 'final' and entry['state'] == 'confirmed' for entry in first + second)
            assert not await source.poll()
            late = store.append_event(session.journal_id, _FINAL, 'Late final ' + daemon.token)
            store.terminal_end(session.journal_id, outcome='interrupted')
            [final, stopped] = await source.poll()
            assert final['event_id'] == late['event_id'] and final['seq'] == late['seq']
            assert final['text'] == 'Late final [redacted]'
            assert stopped['kind'] == 'state' and stopped['state'] == 'interrupted'
            assert not await source.poll()
            for entry in (final, stopped, *first, *second):
                assert len(entry['text']) <= 1200 and type(entry['timestamp']) is float
                assert entry['host_installation_id'] == store.host_installation_id
                assert entry['source_id'] == 'fixture' and entry['window'] == window.title
                assert (entry['window_id'], entry['session_id'], entry['generation']) == (
                    window.id, session.id, session.process_generation)
                assert daemon.token not in str(entry)
                assert not {'token', 'room', 'endpoint'} & entry.keys()
            assert {call['action'] for call in calls} == {'list', 'read_page'}
            reads = [call['params'] for call in calls if call['action'] == 'read_page']
            assert all(read['projection'] == 'conversation' and read['limit'] <= 12 for read in reads)
            assert 'cursor' not in reads[0] and 'cursor' in reads[1]
            assert reads[2]['cursor'] == tail_cursor
            assert not session.pty.written

    asyncio.run(run())


@pytest.mark.parametrize('capability', [None, True, 1])
def test_only_negotiated_verified_turn_outcomes_emit_state_and_resume_once(capability):
    async def run():
        manifest = {'journal_id': 'journal', 'window_id': 'window', 'session_id': 'session',
                    'process_generation': 'generation', 'host_installation_id': 'fixture-installation',
                    'last_seq': 8, 'terminal_state': 'running'}
        base = {'kind': 'turn_outcome', 'actor': 'system', 'origin': 'native_cli',
                'binding_id': 'binding', 'provider_thread_id': 'root', 'provider_turn_id': 'turn',
                'proof': 'provider_terminal_result', 'observed_at': 1700000000.0}
        submission = '00000000-0000-0000-0000-000000000014'
        managed = {**base, 'origin': 'managed', 'provider_thread_id': None, 'provider_turn_id': None,
                   'state': 'blocked', 'proof': None, 'source_record_id': 'managed-outcome:' + submission,
                   'metadata': {'outcome': 'blocked', 'submission_id': submission}}
        events = [
            {**base, 'seq': 1, 'event_id': 'native-failed', 'source_record_id': '1' * 64, 'state': 'failed'},
            {**base, 'seq': 2, 'event_id': 'native-interrupted', 'source_record_id': '2' * 64,
             'state': 'interrupted'},
            {**managed, 'seq': 3, 'event_id': 'managed-blocked'},
            {**managed, 'seq': 4, 'event_id': 'managed-fake', 'source_record_id': 'wrong-origin'},
            {**base, 'seq': 5, 'event_id': 'unproven', 'source_record_id': '3' * 64,
             'state': 'failed', 'proof': None},
            {**base, 'seq': 6, 'event_id': 'ambiguous', 'source_record_id': '4' * 64, 'state': 'ambiguous'},
            {**base, 'seq': 7, 'event_id': 'raw', 'source_record_id': '5' * 64,
             'kind': 'raw_output', 'state': 'blocked', 'preview': 'Fake completion'},
            {**base, 'seq': 8, 'event_id': 'legacy-final', 'source_record_id': '6' * 64,
             'kind': 'assistant_final', 'state': 'confirmed', 'preview': 'Original final'},
        ]
        reads = []

        async def fixture(socket):
            assert unpack(await socket.recv())[0] == OP_HELLO
            caps = {'conversation_journal': 1}
            if capability is not None:
                caps['cockpit_turn_outcomes'] = capability
            await socket.send(pack_json(OP_HELLO_OK, {'capabilities': caps, 'machine': 'Fixture',
                'service': {'owner_authenticated': True}, 'host_installation_id': manifest['host_installation_id'],
                'windows': [{'id': 'window', 'title': 'Fixture', 'sessions': [{
                    'id': 'session', 'process_generation': 'generation', 'journal_id': 'journal'}]}]}))
            async for wire in socket:
                op, data = unpack(wire)
                assert op == OP_JOURNAL
                request = decode_json(data)
                if request['action'] == 'list':
                    result = {'journals': []}
                else:
                    assert request['action'] == 'read_page'
                    reads.append(request['params'])
                    # Replay deliberately on reconnect to test the persisted sequence fence.
                    result = {'events': events, 'journal': manifest, 'next_cursor': None,
                              'resume_cursor': 'fixture-eof-cursor'}
                await socket.send(pack_json(OP_JOURNAL, {'ok': True, 'request_id': request['request_id'],
                                                          'result': result}))

        async with serve(fixture, '127.0.0.1', 0) as listener:
            endpoint = f'ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
            reader = CockpitSource('fixture', endpoint, '', 'fixture-token')
            rows = await reader.poll()
            accepted = [('final', 'confirmed', 'legacy-final', 'Original final')]
            enabled = type(capability) is int and capability == 1
            if enabled:
                accepted[:0] = [('state', 'turn_failed', 'native-failed', ''),
                                ('state', 'turn_interrupted', 'native-interrupted', ''),
                                ('state', 'turn_blocked', 'managed-blocked', '')]
            assert [(row['kind'], row['state'], row['event_id'], row['text']) for row in rows] == accepted
            assert all(row['session_id'] == 'session' and row['generation'] == 'generation' for row in rows)
            restarted = CockpitSource('fixture', endpoint, '', 'fixture-token')
            assert restarted.restore_checkpoint(reader.checkpoint())
            assert not await restarted.poll()
            params = {'journal_id': 'journal', 'projection': 'conversation', 'limit': 12}
            if enabled:
                params['include_outcomes'] = True
            assert reads == [params, {**params, 'cursor': 'fixture-eof-cursor'}]
            assert restarted.last_error is None

    asyncio.run(run())


def test_large_legacy_journal_resumes_empty_batches_without_holding_other_windows(monkeypatch):
    monkeypatch.setattr(conversation_store, '_COCKPIT_INLINE_INDEX_MAX', 4)
    monkeypatch.setattr(conversation_store, '_COCKPIT_SCAN_ROWS', 4)

    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            store = daemon.journals.store
            backlog = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            live = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            for _ in range(10):
                store.append_raw(backlog.journal_id, b'private intermediate output')
            event = store.append_event(backlog.journal_id, _FINAL, 'Recovered final')
            store.append_event(live.journal_id, _FINAL, 'Other window final')
            options = dict(projection='conversation', include_outcomes=True, bounded_scan=True)
            with pytest.raises(cockpit_feed_source.JournalError, match='not_found'):
                store.read_page('another-owner', backlog.journal_id, **options)

            owner = daemon.journals.owner_scope(daemon.token)
            pages = []
            original = store.read_page

            def observed(owner_scope, journal_id, **params):
                response = original(owner_scope, journal_id, **params)
                if journal_id == backlog.journal_id:
                    assert all(params[key] == value for key, value in options.items())
                    pages.append((params.get('cursor'), response['next_cursor'], response['resume_cursor'],
                                  len(response['events'])))
                return response

            store.read_page = observed
            first_reader = CockpitSource('fixture', endpoint, '', daemon.token)
            assert [entry['text'] for entry in await first_reader.poll()] == ['Other window final']
            assert first_reader.last_error is None and pages[0][3] == 0
            assert pages[0][1] == pages[0][2] and pages[0][1]
            checkpoint = first_reader.checkpoint()

            reader = CockpitSource('fixture', endpoint, '', daemon.token)
            assert reader.restore_checkpoint(checkpoint) and not await reader.poll()
            [recovered] = await reader.poll()
            assert recovered['text'] == 'Recovered final' and recovered['event_id'] == event['event_id']
            assert not await reader.poll() and reader.last_error is None
            assert [page[3] for page in pages] == [0, 0, 1, 0]
            assert all(page[0] == prior[2] for prior, page in zip(pages, pages[1:]))
            db = store._dbs[backlog.journal_id]
            assert conversation_store._COCKPIT_INDEX not in {item[1] for item in db.execute('PRAGMA index_list(events)')}
            assert store.status(owner, backlog.journal_id)['terminal_state'] == 'running'
            assert not backlog.pty.written and not live.pty.written

    asyncio.run(run())


def test_local_legacy_reader_collects_only_verified_finals_and_rechecks_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(cockpit_legacy_journal, '_RAW_PAGE', 4)

    async def run():
        root = tmp_path / 'journal'
        with conversation_store.JournalStore(root) as store:
            owner = 'owner-' + hashlib.sha256((store.host_installation_id + ':host-owner').encode()).hexdigest()
            fields = dict(room='local', window_id='window', session_id='session',
                          process_generation='generation', source_epoch='epoch')
            journal = store.create(owner, **fields)['journal_id']
            foreign = store.create('foreign-owner', **fields)['journal_id']
            store.append_raw(journal, b'intermediate fixture output')
            store.append_event(journal, dict(kind='user_input', state='accepted', actor='human',
                                             proof='app_submission'), 'user fixture prompt')
            store.append_event(journal, dict(kind='assistant_candidate', state='unknown'), 'partial fixture output')
            store.append_event(foreign, _FINAL, 'foreign fixture data')
            authorized, expose, generation = True, journal, 'generation'
            calls = []

            async def old_daemon(socket):
                async for wire in socket:
                    op, raw = unpack(wire)
                    assert op == OP_HELLO and decode_json(raw)['token'] == 'local-owner-test-token'
                    calls.append(op)
                    await socket.send(pack_json(OP_HELLO_OK, {'machine': 'Local fixture',
                        'capabilities': {'conversation_journal': 1}, 'service': {'owner_authenticated': authorized},
                        'windows': [{'id': 'window', 'title': 'Owner window', 'sessions': [{'id': 'session',
                            'process_generation': generation, 'journal_id': expose}]}]}))

            async with serve(old_daemon, '127.0.0.1', 0) as listener:
                endpoint = f'ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws'
                def reader():
                    return CockpitSource('local', endpoint, '', 'local-owner-test-token', legacy_journal_root=str(root))

                source = reader()
                assert not await source.poll() and source.last_error is None
                before_final = source.checkpoint()
                final = store.append_event(journal, _FINAL, 'confirmed final fixture')
                after_reopen = reader()
                assert after_reopen.restore_checkpoint(before_final)
                [event] = await after_reopen.poll()
                assert event['text'] == 'confirmed final fixture' and event['event_id'] == final['event_id']
                assert event['session_id'] == 'session' and event['host_installation_id'] == store.host_installation_id
                assert not await after_reopen.poll()
                assert len(calls) == 6  # Owner confirmation before and after each successful read.

                source = reader()
                assert source.restore_checkpoint(before_final)
                original = source._legacy.page

                def revoke_after_read(*args):
                    nonlocal authorized
                    page = original(*args)
                    authorized = False
                    return page

                source._legacy.page = revoke_after_read
                assert not await source.poll() and source.last_error == 'source_unauthorized'
                assert source.checkpoint() == before_final
                authorized = True
                expose = foreign
                rejected = reader()
                assert not await rejected.poll() and rejected.last_error == 'source_identity_changed'
                expose = journal
                generation = 'different-generation'
                assert not await rejected.poll() and rejected.last_error == 'source_identity_changed'

                with pytest.raises(ValueError):
                    CockpitSource('remote', 'wss://example.org/ws', 'room', 'test-token', legacy_journal_root=str(root))

    asyncio.run(run())


@pytest.mark.parametrize('legacy_eof', [False, True])
def test_checkpoint_resumes_eof_after_restart(legacy_eof):
    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            window = daemon.hub.open_window('Title with ' + daemon.token, owner=daemon.token)
            session = daemon.hub.open_cli(window.id, 'cmd')
            store = daemon.journals.store
            journal = session.journal_id
            original = daemon.journals.request
            cursors = []

            def page(owner, action, params, **kwargs):
                result = original(owner, action, params, **kwargs)
                if action == 'read_page':
                    cursors.append(params.get('cursor'))
                    if legacy_eof:
                        result.pop('resume_cursor', None)
                return result

            daemon.journals.request = page
            for index in range(15):
                store.append_event(journal, _FINAL, f'Final {index}')
            store.append_raw(journal, b'old trailing raw output')
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            assert len(await source.poll()) == 12
            assert len(await source.poll()) == 3
            payload = json.loads(json.dumps(source.checkpoint()))
            assert daemon.token not in str(payload) and endpoint not in str(payload)
            [saved] = payload['journals']
            assert (saved['window_id'], saved['session_id'], saved['generation']) == (
                window.id, session.id, session.process_generation)
            assert saved['window'] == 'Title with [redacted]'
            assert saved['cursor'] and saved['seq'] >= 15
            if legacy_eof:
                assert saved['cursor'] == cursors[-1]
            else:
                assert saved['cursor'] != cursors[-1]

            restored = CockpitSource('fixture', endpoint, '', daemon.token)
            assert restored.restore_checkpoint(payload)
            assert restored.checkpoint() == payload
            assert not await restored.poll() and cursors[-1] == saved['cursor']
            assert restored.host_installation_id == store.host_installation_id
            fresh = store.append_event(journal, _FINAL, 'Reply after restart')
            store.terminal_end(journal, outcome='interrupted')
            [final, stopped] = await restored.poll()
            assert final['event_id'] == fresh['event_id'] and stopped['state'] == 'interrupted'
            terminal_payload = restored.checkpoint()
            [terminal] = terminal_payload['journals']
            assert terminal['notice'] == 'interrupted' and terminal['archive_until'] > stopped['timestamp']
            restarted = CockpitSource('fixture', endpoint, '', daemon.token)
            assert restarted.restore_checkpoint(terminal_payload)
            assert not await restarted.poll() and restarted.last_error is None

    asyncio.run(run())


def test_invalid_checkpoint_does_not_change_positions_or_pin():
    token = 'fixture-secret'
    source = CockpitSource('fixture', 'ws://127.0.0.1:9/ws', '', token)
    empty = source.checkpoint()
    assert source.restore_checkpoint(empty)
    journal = {'journal_id': 'journal-id', 'window_id': 'window-id', 'session_id': 'session-id',
               'generation': 'generation-1', 'window': 'Title', 'cursor': 'opaque-cursor',
               'seq': 12, 'notice': 'ended', 'archive_until': 1234.5}
    previous = {**empty, 'host_installation_id': 'host-id', 'journals': [journal],
                'next_index': 4, 'archive_index': 3}
    assert source.restore_checkpoint(previous)
    bad = [None, [], {**previous, 'version': True}, {**previous, 'source_id': 'other'},
           {**previous, 'token': token}, {**previous, 'next_index': False},
           {**previous, 'archive_index': 500}, {**previous, 'host_installation_id': None},
           {**previous, 'host_installation_id': 'different-installation'},
           {**previous, 'journals': [journal] * 129}, {**previous, 'journals': [journal, journal]}]
    for key, value in [('generation', 'other-generation'), ('journal_id', '..'), ('seq', -1),
                       ('archive_until', float('nan')), ('notice', None), ('cursor', '四' * 2048),
                       ('cursor', '\ud800'), ('cursor', f'opaque-{token}'), ('window', f'Title {token}'),
                       ('endpoint', 'ws://127.0.0.1:9/ws')]:
        bad.append({**previous, 'journals': [{**journal, key: value}]})
    for checkpoint in bad:
        assert not source.restore_checkpoint(checkpoint)
        assert source.checkpoint() == previous

    copied = source.checkpoint()
    copied['journals'][0]['cursor'] = 'mutated'
    assert source.checkpoint() == previous
    assert source.restore_checkpoint(empty)
    assert source.checkpoint() == {**empty, 'host_installation_id': 'host-id'}


def test_wire_cursor_with_owner_credential_never_enters_checkpoint():
    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            session = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            daemon.journals.store.append_event(session.journal_id, _FINAL, 'Test reply')
            original = daemon.journals.request

            def bad_cursor(owner, action, params, **kwargs):
                result = original(owner, action, params, **kwargs)
                if action == 'read_page':
                    result['resume_cursor'] = 'opaque-' + daemon.token
                return result

            source = CockpitSource('fixture', endpoint, '', daemon.token)
            before = deepcopy(source.checkpoint())
            daemon.journals.request = bad_cursor
            assert not await source.poll()
            assert source.checkpoint() == before
            assert daemon.token not in str(source.checkpoint())

    asyncio.run(run())


@pytest.mark.parametrize('relay_route', [False, True])
def test_rejected_token_is_unauthorized_without_installation(relay_route):
    async def run():
        async with isolated_host() as (_, direct, relay):
            endpoint, room = (relay, 'local-test') if relay_route else (direct, '')
            source = CockpitSource('fixture', endpoint, room, 'invalid-fixture-token')
            assert not await source.poll()
            assert source.last_error == 'source_unauthorized' and source.host_installation_id is None

    asyncio.run(run())


@pytest.mark.parametrize('reason, expected', [
    ('', 'source_access_unknown'),
    ('Credentials revoked', 'source_unauthorized'),
])
def test_relay_pre_ready_close_with_cached_installation(reason, expected):
    async def run():
        async def room_is_unavailable(socket):
            hello = decode_json(await socket.recv())
            assert hello['op'] == 'phone'
            await socket.close(code=4001, reason=reason)

        async with serve(room_is_unavailable, '127.0.0.1', 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'ws://127.0.0.1:{port}/ws', 'qa-room', 'fixture-token')
            assert source.restore_checkpoint({**source.checkpoint(), 'host_installation_id': 'known-host'})
            assert await source.poll() == []
            assert source.last_error == expected
            assert source.host_installation_id == 'known-host'

    asyncio.run(run())


def test_connection_loss_keeps_unreturned_cursors_and_generation_pin():
    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            sessions = [daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
                        for _ in range(2)]
            for index, session in enumerate(sessions):
                daemon.journals.store.append_event(session.journal_id, _FINAL, f'Final {index}')
            original = daemon._op
            lose_reply = True

            async def disconnected(client, opcode, data):
                nonlocal lose_reply
                if opcode == OP_JOURNAL and lose_reply:
                    body = decode_json(data)
                    if body['params'].get('journal_id') == sessions[1].journal_id:
                        lose_reply = False
                        return [], 1011
                return await original(client, opcode, data)

            daemon._op = disconnected
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            assert [item['text'] for item in await source.poll()] == ['Final 0']
            assert source.last_error is None
            assert [item['text'] for item in await source.poll()] == ['Final 1']
            old_generation = sessions[0].process_generation
            sessions[0].process_generation = 'replaced-generation'
            try:
                assert not await source.poll() and source.last_error == 'source_identity_changed'
            finally:
                sessions[0].process_generation = old_generation
            assert not await source.poll() and source.last_error is None

    asyncio.run(run())


def test_slow_archive_does_not_delay_live_pages_or_retry_the_scan(monkeypatch):
    monkeypatch.setattr(cockpit_feed_source, '_ARCHIVE_TIMEOUT', .12)

    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            session = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            store = daemon.journals.store
            store.append_event(session.journal_id, _FINAL, 'First live reply')
            actions = []
            original = daemon._op

            async def slow_archive(client, opcode, data):
                if opcode == OP_JOURNAL:
                    action = decode_json(data)['action']
                    actions.append(action)
                    if action == 'list':
                        await asyncio.Future()  # The client must stop waiting.
                return await original(client, opcode, data)

            daemon._op = slow_archive
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            started = monotonic()
            first = await asyncio.wait_for(source.poll(), 2)
            assert monotonic() - started < 2
            assert [item['text'] for item in first] == ['First live reply']
            assert source.last_error is None and actions == ['read_page', 'list']

            store.append_event(session.journal_id, _FINAL, 'Second reply before window closed')
            daemon.hub.close_window(session.window_id)
            second = await source.poll()
            assert [item['text'] for item in second if item['kind'] == 'final'] == [
                'Second reply before window closed']
            assert actions == ['read_page', 'list', 'read_page'] and source.last_error is None

    asyncio.run(run())


def test_live_budget_returns_completed_pages_and_rotates_to_unread_windows(monkeypatch):
    monkeypatch.setattr(cockpit_feed_source, '_POLL_TIMEOUT', .7)
    monkeypatch.setattr(cockpit_feed_source, '_PAGE_TIMEOUT', .6)

    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            sessions = [daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
                        for _ in range(3)]
            for index, session in enumerate(sessions):
                daemon.journals.store.append_event(session.journal_id, _FINAL, f'Final {index}')
            original = daemon._op
            selected = []
            blocked = False

            async def delay_once(client, opcode, payload):
                nonlocal blocked
                if opcode == OP_JOURNAL:
                    journal_id = decode_json(payload)['params'].get('journal_id')
                    if journal_id:
                        selected.append(journal_id)
                    if journal_id == sessions[0].journal_id and not blocked:
                        await asyncio.sleep(.2)
                    if journal_id == sessions[1].journal_id and not blocked:
                        blocked = True
                        await asyncio.Future()
                return await original(client, opcode, payload)

            daemon._op = delay_once
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            first = await asyncio.wait_for(source.poll(), 2)
            assert [item['text'] for item in first] == ['Final 0'] and source.last_error is None
            second = await asyncio.wait_for(source.poll(), 2)
            assert [item['text'] for item in second] == ['Final 1', 'Final 2']
            assert selected[:3] == [sessions[0].journal_id, sessions[1].journal_id, sessions[1].journal_id]

    asyncio.run(run())


def test_recently_archived_window_discovers_pages_without_live_catalog_target():
    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            session = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            store = daemon.journals.store
            store.append_event(session.journal_id, _FINAL, 'Reply before monitoring started')
            store.terminal_end(session.journal_id, outcome='exited')
            daemon.hub.close_window(session.window_id)
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            assert not await source.poll()  # Discovery is separate from the page budget.
            final, ended = await source.poll()
            assert (final['kind'], final['text'], ended['kind'], ended['state']) == (
                'final', 'Reply before monitoring started', 'state', 'ended')

    asyncio.run(run())


@pytest.mark.parametrize('retry', [None, 'disconnect', 'invalid_cursor'])
def test_recently_closed_window_is_collected_behind_newer_running_windows(monkeypatch, retry):
    monkeypatch.setattr(cockpit_feed_source, '_PAGE_SIZE', 2)
    monkeypatch.setattr(cockpit_feed_source, '_ARCHIVE_BACKOFF', 0)

    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            old = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            store = daemon.journals.store
            store.append_event(old.journal_id, _FINAL, 'Final from the window that closed between polls')
            store.terminal_end(old.journal_id, outcome='exited')
            daemon.hub.close_window(old.window_id)
            for _ in range(3):
                daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            cursor_arguments = []
            original = daemon._op
            interrupted = False

            async def observe(client, opcode, data):
                nonlocal interrupted
                if opcode == OP_JOURNAL:
                    body = decode_json(data)
                    if body['action'] == 'list':
                        cursor = body['params'].get('cursor')
                        cursor_arguments.append(cursor)
                        if retry and cursor and not interrupted:
                            interrupted = True
                            if retry == 'disconnect':
                                return [], 1011
                            return [pack_json(OP_JOURNAL, {'request_id': body['request_id'],
                                'ok': False, 'error': 'invalid_cursor'})], None
                return await original(client, opcode, data)

            daemon._op = observe
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            assert not await source.poll()
            assert source.catching_up
            replies = []
            for _ in range(5):
                replies.extend(await source.poll())
                if replies:
                    break
            assert [row['text'] for row in replies if row['kind'] == 'final'] == [
                'Final from the window that closed between polls']
            assert all(row['session_id'] == old.id for row in replies)
            assert cursor_arguments[0] is None and cursor_arguments[1]
            if retry == 'disconnect':
                assert cursor_arguments[1:] == [cursor_arguments[1], cursor_arguments[1]]
            elif retry == 'invalid_cursor':
                assert len(cursor_arguments) == 4 and cursor_arguments[2] is None and cursor_arguments[3]
            else:
                assert len(cursor_arguments) == 2
            assert not await source.poll()

    asyncio.run(run())


@pytest.mark.parametrize('endpoint,room', [
    ('ws://private.example.test/ws', 'machine'), ('http://127.0.0.1/ws', ''),
    ('wss://private.example.test/ws', ''), ('wss://user@private.example.test/ws', 'machine'),
    ('ws://localhost:99999/ws', ''), ('ws://localhost/ws?token=unsafe', ''),
    ('ws://localhost/ws#fragment', ''), ('ws://localhost\\other/ws', ''),
])
def test_transport_validation_rejects_unsafe_source_configs(endpoint, room):
    with pytest.raises(ValueError, match='^invalid_source$'):
        CockpitSource('fixture', endpoint, room, 'synthetic-token')


@pytest.mark.parametrize('capability,owner,error', [
    (None, True, 'source_unsupported'), (True, True, 'source_unsupported'),
    (1, False, 'source_unauthorized'),
])
def test_legacy_and_non_owner_never_read_journal(capability, owner, error):
    async def run():
        sent = []

        async def server(socket):
            sent.append(unpack(await socket.recv())[0])
            await socket.send(pack_json(OP_HELLO_OK, {'capabilities': {'conversation_journal': capability},
                'service': {'owner_authenticated': owner}}))
            await socket.wait_closed()

        async with serve(server, '127.0.0.1', 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'ws://127.0.0.1:{port}', '', 'synthetic-token')
            assert not await source.poll() and source.last_error == error
            report = await source.inspect_recording()
            assert report == {'status': error.removeprefix('source_'), 'live_count': 0, 'windows': []}
            assert source.last_error == error
        assert sent == [OP_HELLO, OP_HELLO]

    asyncio.run(run())


@pytest.mark.parametrize('use_relay', [False, True])
def test_recording_inspection_only_reads_live_status_and_preserves_checkpoint(use_relay):
    async def run():
        async with isolated_host() as (daemon, direct, relay):
            daemon.hub.set_identity(f'Fixture {daemon.token}', 'Private fixture')
            kinds = ['unbound', 'bound', 'managed', 'starting-managed', 'unverified', 'unavailable',
                     'capture_gap', 'persisted-gap']
            sessions = {}
            for kind in kinds:
                window = daemon.hub.open_window('C:\\private-fixture\\working' if kind == 'managed' else kind,
                                                owner=daemon.token)
                session = daemon.hub.open_cli(window.id, 'cmd')
                sessions[session.journal_id] = kind, session
            room, endpoint = ('local-test', relay) if use_relay else ('', direct)
            source = CockpitSource('fixture', endpoint, room, daemon.token)
            assert not await source.poll()
            before = source.checkpoint(), source._list_after, source._archive_after
            source.last_error = 'independent_poll_state'
            asks = []
            request = daemon.journals.request

            def observed(owner, action, params, **kwargs):
                asks.append((action, params))
                assert action == 'status' and set(params) == {'journal_id'}
                result = request(owner, action, params, **kwargs)
                kind, _session = sessions[params['journal_id']]
                if kind == 'unavailable':
                    result['storage']['error'] = 'private-fixture-storage-reason'
                elif kind == 'capture_gap':
                    result['storage']['error'] = 'capture_gap'
                elif kind == 'persisted-gap':
                    result['local_error'] = 'capture_gap'
                elif kind != 'unbound':
                    result['source'] = dict(bound=True, supported=True, healthy=True, provider='codex',
                        binding_id='private-fixture-binding', path='C:\\private-fixture\\reply.txt',
                        reason='private-fixture-source-reason')
                    if kind in {'managed', 'starting-managed'}:
                        result['source'].update(origin='managed', provider='claude', provider_root_confirmed=kind == 'managed')
                    elif kind == 'unverified':
                        result['source'].update(supported=False, healthy=False, provider='claude-code')
                return result

            daemon.journals.request = observed
            report = await source.inspect_recording()
            assert report['status'] == 'partial' and report['live_count'] == len(kinds)
            rows = {row['journal_id']: row for row in report['windows']}
            assert (source.checkpoint(), source._list_after, source._archive_after) == before
            assert source.last_error == 'independent_poll_state'
            assert set(rows) == set(sessions) == {params['journal_id'] for _, params in asks}
            assert len(asks) == len(kinds)
            for journal_id, (kind, session) in sessions.items():
                row = rows[journal_id]
                expected = {'starting-managed': 'unverified', 'persisted-gap': 'capture_gap'}.get(kind, kind)
                assert row['state'] == expected
                assert (row['window_id'], row['session_id'], row['generation']) == (
                    session.window_id, session.id, session.process_generation)
                assert row['host_installation_id'] == daemon.journals.store.host_installation_id
                assert row['machine'] == 'Fixture [redacted]'
                assert row['window'] == ('' if kind == 'managed' else kind)
                assert not session.pty.written
            assert daemon.token not in json.dumps(report)
            assert 'private-fixture' not in json.dumps(report)
            assert rows[next(j for j, (k, _) in sessions.items() if k == 'managed')]['provider'] == 'claude'

    asyncio.run(run())


def test_recording_inspection_keeps_a_bounded_roster_after_timeout(monkeypatch):
    monkeypatch.setattr(cockpit_feed_source, '_INSPECT_STATUS_TIMEOUT', .1)
    monkeypatch.setattr(cockpit_feed_source, '_INSPECT_TIMEOUT', .8)

    async def run():
        queries = []

        async def server(socket):
            assert unpack(await socket.recv())[0] == OP_HELLO
            windows = [dict(id=f'window-{index}', title=f'Fixture {index}', sessions=[{
                'id': f'session-{index}', 'process_generation': 'generation-1',
                **({'journal_id': f'journal-{index}'} if index != 1 else {}),
            }]) for index in range(27)]
            await socket.send(pack_json(OP_HELLO_OK, {'windows': windows, 'machine': 'Fixture',
                'capabilities': {'conversation_journal': 1}, 'service': {'owner_authenticated': True}}))
            async for message in socket:
                opcode, body = unpack(message)
                ask = decode_json(body)
                assert opcode == OP_JOURNAL and ask['action'] == 'status'
                queries.append(ask['params']['journal_id'])
                key = ask['params']['journal_id']
                if key in ('journal-0', 'journal-3'):
                    index = key.rsplit('-', 1)[1]
                    await socket.send(pack_json(OP_JOURNAL, {'request_id': ask['request_id'], 'ok': True,
                        'result': dict(journal_id=key, window_id=f'window-{index}', session_id=f'session-{index}',
                            process_generation='generation-1', storage={'available': True}, source={'bound': False})}))

        async with serve(server, '127.0.0.1', 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'ws://127.0.0.1:{port}', '', 'synthetic-token')
            started = monotonic()
            report = await source.inspect_recording()
            assert monotonic() - started < 2
        assert queries[:3] == ['journal-0', 'journal-2', 'journal-3']
        assert report['status'] == 'partial' and report['live_count'] == 27
        assert len(report['windows']) == 24 and report['windows'][0]['state'] == 'unbound'
        assert report['windows'][1]['journal_id'] is None
        assert report['windows'][3]['state'] == 'unbound'
        assert all(row['state'] == 'unavailable' for index, row in enumerate(report['windows']) if index not in (0, 3))
        assert all('host_installation_id' not in row for row in report['windows'])
        assert source.host_installation_id is None and source.checkpoint()['journals'] == []

    asyncio.run(run())


@pytest.mark.parametrize('scenario', [
    'recovered', 'bounded', 'not_found', 'missing', 'generation', 'owner', 'identity', 'budget', 'retry_timeout',
])
def test_recording_inspection_retries_only_timed_out_rows_after_the_first_pass(monkeypatch, scenario):
    monkeypatch.setattr(cockpit_feed_source, '_INSPECT_STATUS_TIMEOUT', .1)
    if scenario == 'budget':
        monkeypatch.setattr(cockpit_feed_source, '_INSPECT_RECONNECTS', 2)

    async def run():
        names = ('a', 'b', 'c', 'd', 'e') if scenario == 'bounded' else ('a', 'b', 'c', 'd')
        timeout = {'a', 'b', 'c'} if scenario == 'bounded' else {'a', 'b'}
        reconnect_for_retry = len(timeout) + 2
        connections, reads = [], []
        pin, token = 'fixture-installation', 'synthetic-token'

        async def fixture(socket):
            connection = len(connections) + 1
            assert unpack(await socket.recv())[0] == OP_HELLO
            connections.append(connection)
            retry_pass = connection == reconnect_for_retry
            windows = [dict(id=f'window-{key}', sessions=[dict(id=f'session-{key}', journal_id=f'journal-{key}',
                        process_generation='changed' if retry_pass and scenario == 'generation' and key == 'a' else 'gen')])
                       for key in names if not (retry_pass and scenario == 'missing' and key == 'a')]
            identity = 'other-installation' if retry_pass and scenario == 'identity' else pin
            await socket.send(pack_json(OP_HELLO_OK, {'windows': windows, 'host_installation_id': identity,
                'capabilities': {'conversation_journal': 1},
                'service': {'owner_authenticated': not (retry_pass and scenario == 'owner')}}))
            async for frame in socket:
                op, body = unpack(frame)
                request = decode_json(body)
                assert op == OP_JOURNAL and request['action'] == 'status'
                assert set(request['params']) == {'journal_id'}
                _, key = request['params']['journal_id'].split('-', 1)
                reads.append((connection, key))
                if (key in timeout and not retry_pass) or (retry_pass and scenario == 'retry_timeout' and key == 'b'):
                    continue
                if key == 'd' and scenario in ('not_found', 'bounded'):
                    await socket.send(pack_json(OP_JOURNAL, dict(ok=False, request_id=request['request_id'],
                                                                 error='not_found')))
                    continue
                await socket.send(pack_json(OP_JOURNAL, dict(ok=True, request_id=request['request_id'], result={
                    'host_installation_id': pin, 'journal_id': f'journal-{key}', 'window_id': f'window-{key}',
                    'session_id': f'session-{key}', 'process_generation': 'gen', 'storage': {'available': True},
                    'source': {'bound': False}})))

        async with serve(fixture, '127.0.0.1', 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'ws://127.0.0.1:{port}', '', token)
            source.pin_installation(pin)
            before = source.checkpoint()
            report = await source.inspect_recording()
            assert source.checkpoint() == before

        expected_first = [(min(index + 1, len(timeout) + 1), key) for index, key in enumerate(names)]
        expected_connection_count = reconnect_for_retry - (scenario == 'budget')
        assert connections == list(range(1, expected_connection_count + 1))
        if scenario in ('owner', 'generation', 'identity'):
            assert report == {'status': 'unauthorized', 'live_count': 0, 'windows': []}
            assert reads == expected_first
            return
        assert report['live_count'] == len(names)
        retried = {'missing': ('b',), 'budget': ()}.get(scenario, ('a', 'b'))
        assert reads == expected_first + [(reconnect_for_retry, key) for key in retried]
        unavailable = {'bounded': {'c', 'd'}, 'not_found': {'d'}, 'missing': {'a'}, 'budget': {'a', 'b'},
                       'retry_timeout': {'b'}}.get(scenario, set())
        assert report['status'] == ('partial' if unavailable else 'connected')
        assert [row['journal_id'] for row in report['windows']] == [f'journal-{key}' for key in names]
        assert [row['state'] for row in report['windows']] == [
            'unavailable' if key in unavailable else 'unbound' for key in names]
        assert {row['host_installation_id'] for row in report['windows']} == {pin}

    asyncio.run(run())


def test_recording_inspection_rejects_a_returned_status_for_a_different_generation():
    async def run():
        async with isolated_host() as (daemon, endpoint, _):
            window = daemon.hub.open_window('Local fixture', owner=daemon.token)
            daemon.hub.open_cli(window.id, 'cmd')
            request = daemon.journals.request

            def stale(owner, action, params, **kwargs):
                result = request(owner, action, params, **kwargs)
                assert action == 'status'
                result['process_generation'] = 'different-generation'
                return result

            daemon.journals.request = stale
            source = CockpitSource('fixture', endpoint, '', daemon.token)
            assert await source.inspect_recording() == {'status': 'unauthorized', 'live_count': 0, 'windows': []}
            assert source.host_installation_id is None and source.last_error is None

    asyncio.run(run())


def test_recording_inspection_discards_earlier_results_when_reconnect_loses_owner(monkeypatch):
    monkeypatch.setattr(cockpit_feed_source, '_INSPECT_STATUS_TIMEOUT', .06)

    async def run():
        connections = 0
        checked = []

        async def fixture(socket):
            nonlocal connections
            connections += 1
            assert unpack(await socket.recv())[0] == OP_HELLO
            windows = [dict(id=f'window-{i}', sessions=[dict(id=f'session-{i}', journal_id=f'journal-{i}',
                                                            process_generation='gen')]) for i in range(3)]
            await socket.send(pack_json(OP_HELLO_OK, {'windows': windows, 'host_installation_id': 'fixture',
                'capabilities': {'conversation_journal': 1}, 'service': {'owner_authenticated': connections == 1}}))
            async for frame in socket:
                op, body = unpack(frame)
                request = decode_json(body)
                assert op == OP_JOURNAL and request['action'] == 'status'
                journal = request['params']['journal_id']
                checked.append(journal)
                if journal == 'journal-0':
                    await socket.send(pack_json(OP_JOURNAL, dict(ok=True, request_id=request['request_id'], result={
                        'journal_id': journal, 'window_id': 'window-0', 'session_id': 'session-0',
                        'process_generation': 'gen', 'storage': {'available': True}, 'source': {'bound': False}})))

        async with serve(fixture, '127.0.0.1', 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'ws://127.0.0.1:{port}', '', 'synthetic-token')
            assert await source.inspect_recording() == {'status': 'unauthorized', 'live_count': 0, 'windows': []}
            assert checked == ['journal-0', 'journal-1'] and connections == 2

    asyncio.run(run())


def test_wss_verifies_certificate_before_relay_owner_handshake(monkeypatch):
    async def run():
        requests = []

        async def server(socket):
            requests.append(decode_json(await socket.recv()))
            await socket.send('{"op":"ready"}')
            assert unpack(await socket.recv())[0] == OP_HELLO
            await socket.send(pack_json(OP_HELLO_OK, {'capabilities': {}}))

        certificates = Path(__file__).parent / 'fixtures'
        certificate = certificates / 'tls-loopback-cert.pem'
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, certificates / 'tls-loopback-key.pem')
        async with serve(server, '127.0.0.1', 0, ssl=context) as listener:
            port = listener.sockets[0].getsockname()[1]
            source = CockpitSource('fixture', f'wss://127.0.0.1:{port}/', 'exact Room', 'synthetic-token')
            assert source.endpoint.endswith('/ws')
            assert not await source.poll() and source.last_error == 'source_unavailable'
            assert not requests
            monkeypatch.setenv('SSL_CERT_FILE', str(certificate))
            monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
            monkeypatch.setenv('NO_PROXY', '')
            assert not await source.poll() and source.last_error == 'source_unsupported'
        assert requests == [{'op': 'phone', 'code': 'exact Room', 'token': 'synthetic-token', 'reliable': True}]

    asyncio.run(run())


def test_rejects_redirect_without_contacting_second_socket():
    async def run():
        redirected = []

        async def target(socket):
            redirected.append(socket)

        async with serve(target, '127.0.0.1', 0) as second:
            location = f'ws://127.0.0.1:{second.sockets[0].getsockname()[1]}'

            def redirect(connection, request):
                response = connection.respond(HTTPStatus.TEMPORARY_REDIRECT, 'Fixture redirect')
                response.headers['Location'] = location
                return response

            async with serve(target, '127.0.0.1', 0, process_request=redirect) as first:
                address = f'ws://127.0.0.1:{first.sockets[0].getsockname()[1]}'
                source = CockpitSource('fixture', address, '', 'synthetic-token')
                assert not await source.poll() and source.last_error == 'source_unavailable'
        assert not redirected

    asyncio.run(run())
