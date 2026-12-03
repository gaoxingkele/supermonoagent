"""Provider-bound desktop feed coverage with an isolated Codex file snapshot."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

import pytest
from websockets.asyncio.client import connect

from supermonoagent import conversation_sources
from supermonoagent.cockpit_feed_source import CockpitSource, _NO_PROXY
from supermonoagent.conversation_manager import ConversationManager
from test_client_integration import isolated_host
from test_conversation_sources import make_source
from test_worker_rpc import _hello, _request, _rpc


@pytest.mark.parametrize('version', ['0.166.0', '0.167.0', '0.170.0', '0.172.0'])
def test_native_codex_bound_final_reaches_cockpit(tmp_path, monkeypatch, version):
    profile = tmp_path / 'profile'
    profile.mkdir()
    home = profile / '.codex'
    rollout = make_source(home, version=version)
    history = home / 'thread_history_1.sqlite'
    with closing(sqlite3.connect(history)) as db, db:
        db.execute('ALTER TABLE thread_turns ADD COLUMN status TEXT')
        db.execute('ALTER TABLE thread_items ADD COLUMN item_id TEXT')
        db.execute('ALTER TABLE thread_items ADD COLUMN rollout_index INTEGER')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: profile))
    (home / 'auth.json').write_text('synthetic-private-credential', encoding='utf-8')
    root = 'root'
    index = 1  # Row 0 identifies the native session.

    def append_turn(turn, status, *messages):
        nonlocal index
        with closing(sqlite3.connect(history)) as db, db, rollout.open('a', encoding='utf-8') as stream:
            db.execute('INSERT INTO thread_turns VALUES(?,?,?)', (root, turn, status))
            for item_id, phase, text in messages:
                stream.write(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(),
                    'type': 'response_item', 'payload': {
                    'type': 'message', 'role': 'assistant', 'phase': phase,
                    'content': [{'type': 'output_text', 'text': text}]}}) + '\n')
                db.execute('INSERT INTO thread_items VALUES(?,?,?,?)', (root, turn, item_id, index))
                index += 1

    calls = []

    class FixtureAppServer:
        """Replace only the app-server process, using its private snapshot inputs."""

        def __init__(self, _binary, private):
            assert not (private / 'auth.json').exists()
            with closing(sqlite3.connect(private / 'state_5.sqlite')) as db:
                [(thread, filename)] = db.execute('SELECT id,rollout_path FROM threads').fetchall()
            assert thread == root and Path(filename).is_relative_to(private)
            self.records = [json.loads(line) for line in Path(filename).read_text(encoding='utf-8').splitlines()]
            assert self.records[0]['payload']['id'] == root
            self.history = private / 'thread_history_1.sqlite'

        def rpc(self, method, params):
            calls.append(method)
            if method == 'initialize':
                return {}
            assert params['threadId'] == root
            if method == 'thread/read':
                return {'thread': {'id': root}}
            with closing(sqlite3.connect(self.history)) as db:
                if method == 'thread/turns/list':
                    turns = db.execute('SELECT turn_id,status FROM thread_turns WHERE thread_id=? ORDER BY rowid',
                                       (root,)).fetchall()
                    return {'data': [{'id': turn, 'status': status} for turn, status in turns]}
                assert method == 'thread/items/list'
                items = db.execute('SELECT item_id,rollout_index FROM thread_items WHERE thread_id=? AND turn_id=? '
                                   'ORDER BY rollout_index', (root, params['turnId'])).fetchall()
            output = []
            for item, row in items:
                record = self.records[row]['payload']
                output.append({'item': {'id': item, 'type': 'agentMessage', 'phase': record['phase'],
                                        'text': record['content'][0]['text']}})
            return {'data': output}

        def close(self):
            pass

    passive_reader = conversation_sources.CodexPassiveReader

    def reader(home, state):
        return passive_reader(home, state, rpc_factory=FixtureAppServer,
                              binary_resolver=lambda version: tmp_path / 'fixture-app-server',
                              version_probe=lambda path: version)

    async def wait_for_explicit_reconcile(_manager):
        await asyncio.Future()

    monkeypatch.setattr(conversation_sources, 'CodexPassiveReader', reader)
    monkeypatch.setattr(ConversationManager, '_observe', wait_for_explicit_reconcile)

    async def run():
        append_turn('before-binding', 'completed', ('old-item', 'final_answer', 'Pre-binding final'))
        async with isolated_host() as (daemon, endpoint, _):
            window = daemon.hub.open_window('Native Codex fixture', owner=daemon.token)
            session = daemon.hub.open_cli(window.id, 'codex', 'project')
            journal = session.journal_id
            store = daemon.journals.store
            store.append_raw(journal, b'unverified terminal bytes claiming completion')
            source = CockpitSource('native-codex', endpoint, '', daemon.token)
            assert not await source.poll()

            async with connect(endpoint, **_NO_PROXY) as catalog_connection:
                await _hello(catalog_connection, daemon.token, relay=False, workers=0)
                catalog_reply = await _rpc(catalog_connection, 'list_sources', session_id=session.id, provider='codex')
                [catalog] = catalog_reply['sources']
                assert catalog_reply['diagnostics'] == {'root_records': 1, 'unavailable': 0, 'unverified': 0}
                assert catalog['provider_session_id'] == root and catalog['supported'] is True
                assert catalog['provider_version'] == version
                assert str(rollout) not in json.dumps(catalog)
            # The read-only catalog connection can close before the owner
            # confirms an exact selection from the terminal connection.
            async with connect(endpoint, **_NO_PROXY) as socket:
                await _hello(socket, daemon.token, relay=False, workers=0)
                params = {'session_id': session.id, 'source_ref': catalog['source_ref']}
                stale = await _request(socket, 'bind_source', **params, terminal_generation='stale-generation')
                assert stale['ok'] is False and stale['error'] == 'terminal_generation_mismatch'
                assert not daemon.journals.sources.status(journal)['bound']
                binding = await _rpc(socket, 'bind_source', **params, terminal_generation=session.process_generation)
                assert binding['journal_id'] == journal and binding['active'] is True
                assert not {'capability', 'path', 'terminal_generation'} & binding.keys()

            assert (await daemon.journals.sources.reconcile(binding['binding_id']))['recorded'] == 0
            assert not await source.poll()
            append_turn('unfinished', 'inProgress', ('progress-item', 'commentary', 'Still working'),
                        ('premature-item', 'final_answer', 'Unconfirmed tentative final'))
            append_turn('interrupted', 'interrupted', ('stopped-item', 'final_answer', 'Interrupted content'))
            await daemon.journals.sources.reconcile(binding['binding_id'])
            [outcome] = await source.poll()
            assert (outcome['kind'], outcome['state'], outcome['text']) == ('state', 'turn_interrupted', '')
            assert outcome['generation'] == session.process_generation

            final_text = 'Authoritative native final after binding'
            append_turn('verified', 'completed', ('final-item', 'final_answer', final_text))
            assert (await daemon.journals.sources.reconcile(binding['binding_id']))['recorded'] == 2
            [message] = await source.poll()
            assert (message['kind'], message['state'], message['text']) == ('final', 'completed', final_text)
            assert (message['window_id'], message['session_id'], message['generation'], message['journal_id']) == (
                window.id, session.id, session.process_generation, journal)
            [event] = store.read_page(daemon.journals.owner_scope(daemon.token), journal,
                                      projection='conversation')['events']
            assert event['event_id'] == message['event_id'] and event['proof'] == 'provider_final_phase'
            assert event['provider_turn_id'] == 'verified' and not session.pty.written
            assert not await source.poll()
            assert set(calls) == {'initialize', 'thread/read', 'thread/turns/list', 'thread/items/list'}
            # Let the fixture's EOF job finish before the isolated daemon closes.
            daemon.journals._drain_seconds = 0
            daemon.hub.close_window(window.id)
            owner = daemon.journals.owner_scope(daemon.token)
            async with asyncio.timeout(3):
                while store.status(owner, journal)['capture_state'] not in ('sealed', 'incomplete'):
                    await asyncio.sleep(.01)

    asyncio.run(run())
