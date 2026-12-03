import asyncio
from contextlib import closing
import json
import sqlite3
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from websockets.asyncio.client import connect

from supermonoagent import cockpit_feed, cockpit_feed_native, cockpit_feed_store
from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.cockpit_feed_store import CockpitFeedError
from supermonoagent.coordinator_contract import digest
from supermonoagent.coordinator_service import CoordinatorService
from supermonoagent.conversation_contract import JournalError
from supermonoagent.runtime_store import RuntimeStore
from test_client_integration import isolated_host
from test_cockpit_feed_store import checkpoint, message
from test_coordinator_rpc import hello
from test_coordinator_service import FakeProvider, until
from test_worker_rpc import _request, _rpc


def _migration_sources(tmp_path):
    (tmp_path / 'first-token').write_text('synthetic-original-credential', encoding='utf-8')
    (tmp_path / 'second-token').write_text('synthetic-added-credential', encoding='utf-8')
    (tmp_path / 'changed-token').write_text('synthetic-rotated-credential', encoding='utf-8')
    first = dict(source_id='original', endpoint='ws://127.0.0.1:6769/ws', room='', token_file='first-token')
    second = dict(source_id='added', endpoint='ws://127.0.0.1:6770/ws', room='', token_file='second-token')
    return first, second


def _migration_config(tmp_path, name, sources):
    path = tmp_path / name
    path.write_text(json.dumps(sources), encoding='utf-8')
    return path


def test_enrolled_relay_is_owner_pinned_and_does_not_expand_prior_auto_policy(tmp_path, monkeypatch):
    first, _ = _migration_sources(tmp_path)
    settings = _migration_config(tmp_path, 'base.json', [first])
    owner = 'desktop-owner'
    token = 'synthetic-relay-key'
    calls = []

    async def prove(source, expected):
        calls.append(expected)
        if expected != 'verified-installation':
            raise JournalError('source_identity_changed')
        source.pin_installation(expected)
        return expected, 'Verified station'

    async def idle(feed, source_id, source):
        feed.status[source_id]['status'] = 'connected'
        await asyncio.Future()

    monkeypatch.setattr(cockpit_feed.CockpitSource, 'verify_enrollment', prove)
    monkeypatch.setattr(cockpit_feed.CockpitFeed, '_follow', idle)
    configure = {'endpoint': 'wss://relay.example.test/ws', 'room': 'verified-room',
                 'token': token, 'installation': 'verified-installation'}
    model = _ScopedAutoCoordinator()

    async def run():
        folder = tmp_path / 'private'
        feed = cockpit_feed.CockpitFeed(settings, folder)
        feed.store.set_auto_settings(owner, 'glm_api', model='glm-5')
        feed.start(owner=owner)
        try:
            with pytest.raises(AnalysisError, match='permission_denied'):
                await feed.enroll_source('different-owner', configure, authorized=lambda: True)
            with pytest.raises(AnalysisError, match='source_identity_changed'):
                await feed.enroll_source(owner, {**configure, 'installation': 'wrong-host'}, authorized=lambda: True)
            [base] = (await feed.snapshot(owner, None))['sources']
            enrolled = await feed.enroll_source(owner, configure, authorized=lambda: True)
            assert await feed.enroll_source(owner, configure, authorized=lambda: True) == enrolled
            assert calls == ['wrong-host', 'verified-installation']
            added = enrolled['source_id']
            await asyncio.sleep(0)
            feed.store.append(message(source_id=added, endpoint=configure['endpoint'], room=configure['room'],
                                      host_installation_id='verified-installation', text='Confirmed from newly enrolled source'))
            data = await feed.snapshot(owner, None)
            assert data['sources'] == [base] and data['enrolled_sources'][0]['source_id'] == added
            assert data['enrolled_sources'][0]['machine'] == 'Verified station'
            assert data['messages'][0]['source_id'] == added and token not in json.dumps(data)
            assert not (await feed.snapshot('different-owner', None))['messages']
            assert not await feed._automatic_once(owner, lambda: True, model) and not model.requests
            assert await feed.remove_source(owner, 'original', authorized=lambda: True) == {'ok': False, 'error': 'not_found'}
        finally:
            await feed.aclose()
        restored = cockpit_feed.CockpitFeed(settings, folder)
        restored.start(owner=owner)
        try:
            assert restored.sources[added].host_installation_id == 'verified-installation'
            assert (await restored.snapshot(owner, None))['messages'][0]['source_id'] == added
            assert await restored.remove_source(owner, added, authorized=lambda: True) == {'ok': True}
            assert not (await restored.snapshot(owner, None))['messages']
            assert not restored.store.enrolled_sources(owner)
        finally:
            await restored.aclose()
    asyncio.run(run())


def test_slow_sources_back_off_until_a_successful_poll(monkeypatch):
    source = SimpleNamespace(last_error=None)
    errors = iter(['source_slow'] * 5 + [None, 'source_slow'])
    observed = []
    status = {}
    feed = SimpleNamespace(status={'fixture': status}, _auto_wake=asyncio.Event())

    async def collect(source_id, current):
        assert source_id == 'fixture' and current is source
        source.last_error = next(errors)
        return []

    async def sleep(delay):
        observed.append((status['status'], delay))
        if len(observed) == 7:
            raise asyncio.CancelledError

    feed._collect = collect
    monkeypatch.setattr(cockpit_feed.asyncio, 'sleep', sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_feed.CockpitFeed._follow(feed, 'fixture', source))
    assert observed == [('slow', delay) for delay in (12, 24, 48, 60, 60)] + [('connected', 8), ('slow', 12)]


def test_additive_scope_migration_keeps_history_and_original_explicit_consent(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cockpit_feed_store, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    first, second = _migration_sources(tmp_path)
    previous = _migration_config(tmp_path, 'existing.json', [first])
    current = _migration_config(tmp_path, 'expanded.json', [second, first])
    directory = tmp_path / 'feeds'
    original = cockpit_feed.CockpitFeed(previous, directory)
    expected_scope = digest([(first['source_id'], first['endpoint'], first['room'],
                              digest(['source-credential', 'synthetic-original-credential']))])[:32]
    assert original.store.path.parent == directory / expected_scope
    owner, provider, model = 'fixture-owner', 'glm_api', 'glm-5'
    policy = original.store.set_auto_settings(owner, provider, model=model, sources=['original'])
    entry = message(source_id='original', endpoint=first['endpoint'], room=first['room'])
    message_id = original.store.append(entry)
    assert original.store.claim_auto_suggestion(owner, message_id, provider=provider, enabled_at=policy['enabled_at'])
    assert original.store.mark_read(owner, message_id)
    assert original.store.save_suggestion(owner, message_id, text='Confirm the result.', provider=dict(provider=provider, model=model))
    original.store.save_checkpoint('original', checkpoint('original'))
    before = original.store.path.read_bytes()

    expanded = cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert expanded.store.path != original.store.path and original.store.path.read_bytes() == before
    assert expanded.store.get(owner, message_id) == original.store.get(owner, message_id)
    assert expanded.sources['original'].checkpoint() == checkpoint('original')
    assert expanded.store.load_checkpoint('added') is None
    assert original.store.auto_settings(owner) == policy
    assert expanded.store.auto_settings(owner) == policy
    with closing(sqlite3.connect(expanded.store.path)) as db:
        assert db.execute('SELECT COUNT(*) FROM feed_auto_claims WHERE message_id=?', (message_id,)).fetchone() == (1,)

    clock[0] = 1001.0
    own_event = expanded.store.append(message(source_id='added', journal_id='added-journal',
        endpoint=second['endpoint'], room='', text='A new source final.'))
    preserved_event = expanded.store.append(message(2, source_id='original', endpoint=first['endpoint'],
        room='', text='An already authorized source final.'))
    late_old_event = original.store.append(message(3, source_id='original', endpoint=first['endpoint'], room=''))
    coordinator = _ScopedAutoCoordinator()

    async def verify_automatic():
        expanded.start(owner=owner)
        try:
            for status in expanded.status.values():
                status['status'] = 'connected'
            assert await expanded._automatic_once(owner, lambda: True, coordinator)
            assert not await expanded._automatic_once(owner, lambda: True, coordinator)
        finally:
            await expanded.aclose()

    async def skip_network(self, source_id, source):
        pass

    monkeypatch.setattr(cockpit_feed.CockpitFeed, '_follow', skip_network)
    asyncio.run(verify_automatic())
    assert len(coordinator.requests) == 1
    assert coordinator.requests[0]['question'].endswith('An already authorized source final.')
    assert expanded.store.get(owner, preserved_event)['suggestion']['text'] == 'Fixture suggestion.'
    assert 'suggestion' not in expanded.store.get(owner, own_event)
    new_policy = expanded.store.set_auto_settings(owner, provider, model=model)
    assert new_policy['enabled_at'] > policy['enabled_at']
    reopened = cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert reopened.store.path == expanded.store.path == cockpit_feed.CockpitFeed(current, directory).store.path
    assert reopened.store.get(owner, own_event) is not None
    assert reopened.store.get(owner, late_old_event) is None
    assert reopened.store.auto_settings(owner) == new_policy
    assert not list(expanded.store.path.parent.glob('.cockpit-feed-migration-*'))


@pytest.mark.parametrize('scope', [None, '[]', '{', '["original","original"]', '["unknown"]',
                                  '["original","added"]', '["original","added-enrolled"]'])
def test_additive_migration_does_not_continue_unscoped_or_unverified_consent(tmp_path, scope):
    first, second = _migration_sources(tmp_path)
    previous = _migration_config(tmp_path, 'existing.json', [first])
    current = _migration_config(tmp_path, 'expanded.json', [first, second])
    directory = tmp_path / 'feeds'
    original = cockpit_feed.CockpitFeed(previous, directory)
    owner = 'fixture-owner'
    original.store.save_enrolled_source(owner, 'added-enrolled', 'wss://relay.example.test/ws', 'archive',
                                       'synthetic-enrolled-token', 'enrolled-installation', 'Fixture relay')
    original.store.set_auto_settings(owner, 'glm_api', model='glm-5')
    with closing(sqlite3.connect(original.store.path)) as db, db:
        db.execute('UPDATE feed_auto_settings SET sources=?', (scope,))
    before = original.store.path.read_bytes()
    expanded = cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert expanded.store.auto_settings(owner) == {'enabled': False, 'provider': None, 'model': None, 'enabled_at': None}
    assert expanded.store.enrolled_sources(owner) == original.store.enrolled_sources(owner)
    assert original.store.path.read_bytes() == before


@pytest.mark.parametrize('old_field', ['sources', 'model'])
def test_additive_migration_old_policy_schema_requires_fresh_consent(tmp_path, old_field):
    first, second = _migration_sources(tmp_path)
    previous = _migration_config(tmp_path, 'existing.json', [first])
    current = _migration_config(tmp_path, 'expanded.json', [first, second])
    directory = tmp_path / 'feeds'
    original = cockpit_feed.CockpitFeed(previous, directory)
    owner = 'fixture-owner'
    original.store.set_auto_settings(owner, 'glm_api', model='glm-5', sources=['original'])
    with closing(sqlite3.connect(original.store.path)) as db, db:
        db.execute(f'ALTER TABLE feed_auto_settings DROP COLUMN {old_field}')
    before = original.store.path.read_bytes()
    expanded = cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert expanded.store.auto_settings(owner) == {'enabled': False, 'provider': None, 'model': None, 'enabled_at': None}
    assert original.store.path.read_bytes() == before


@pytest.mark.parametrize('change', ['equal', 'removed', 'endpoint', 'room', 'credential', 'source_id'])
def test_migration_refuses_nonexpanding_or_changed_scope_before_creating_target(tmp_path, change):
    first, second = _migration_sources(tmp_path)
    previous = _migration_config(tmp_path, 'existing.json', [first, second] if change == 'removed' else [first])
    updated = dict(first)
    if change == 'endpoint':
        updated['endpoint'] = 'ws://127.0.0.1:6769/ws/'
    elif change == 'room':
        updated['room'] = 'rotated-room'
    elif change == 'credential':
        updated['token_file'] = 'changed-token'
    elif change == 'source_id':
        updated['source_id'] = 'renamed'
    current = _migration_config(tmp_path, 'updated.json', [updated] if change in {'equal', 'removed'} else [updated, second])
    directory = tmp_path / 'feeds'
    with pytest.raises(CockpitFeedError, match='migration_scope_mismatch'):
        cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert not directory.exists()


@pytest.mark.parametrize('prior_database', ['missing', 'corrupt'])
def test_cockpit_migration_fail_closed_without_publishing_a_partial_database(tmp_path, prior_database):
    first, second = _migration_sources(tmp_path)
    current = _migration_config(tmp_path, 'updated.json', [first, second])
    previous = _migration_config(tmp_path, 'existing.json', [first])
    directory = tmp_path / 'feeds'
    old_path = None
    if prior_database == 'corrupt':
        original = cockpit_feed.CockpitFeed(previous, directory)
        old_path = original.store.path
        old_path.write_bytes(b'synthetic-corrupt-database')
    with pytest.raises(CockpitFeedError, match='migration_unavailable'):
        cockpit_feed.CockpitFeed(current, directory, previous_settings=previous)
    assert list(directory.glob('*/cockpit-feed.sqlite3')) == ([old_path] if old_path else [])
    assert not list(directory.glob('*/.cockpit-feed-migration-*'))
    if old_path is not None:
        assert old_path.read_bytes() == b'synthetic-corrupt-database'


class _ScopedAutoCoordinator:
    profiles = [{'provider': 'glm_api', 'model': 'glm-5'}]

    def __init__(self):
        self.requests = []

    @staticmethod
    def enabled():
        return True

    def preview(self, request, current):
        assert current(request) == []
        return {'provider': self.profiles[0], 'revision': 1}

    async def submit(self, owner, request, current):
        assert current(request) == []
        self.requests.append(request)
        return {'status': 'ready', 'provider': self.profiles[0], 'result': {'summary': 'Fixture suggestion.'}}


def test_automatic_suggestion_failure_can_be_manually_retried_once(tmp_path):
    first, _ = _migration_sources(tmp_path)
    settings = _migration_config(tmp_path, 'source.json', [first])
    feed = cockpit_feed.CockpitFeed(settings, tmp_path / 'private')
    owner = 'fixture-owner'
    feed._auto_owner = owner
    feed.status['original']['status'] = 'connected'

    async def run():
        provider = FakeProvider()
        provider.release.set()
        provider.error = 'provider_rejected'
        coordinator = CoordinatorService(provider, RuntimeStore(tmp_path / 'analysis'))
        allowed = lambda: True
        try:
            await feed.set_automatic(owner, {'enabled': True, 'confirmed': True,
                **provider.capabilities(), 'sources': ['original']}, coordinator, authorized=allowed)
            identity = feed.store.append(message(source_id='original', endpoint=first['endpoint'], room='',
                                                timestamp=time.time(), text='Approved synthetic final'))
            assert await feed._automatic_once(owner, allowed, coordinator)
            assert feed.store.get(owner, identity)['auto_suggestion'] == 'failed'
            assert (await feed.history_updates(owner, [identity], feed._history_epoch()))['messages'][0][
                'auto_suggestion'] == 'failed'
            assert not await feed._automatic_once(owner, allowed, coordinator) and len(provider.requests) == 1
            assert 'auto_suggestion' not in feed.store.get('other-owner', identity)
            provider.error = None
            params = {'id': identity, 'provider': 'synthetic'}
            preview = await feed.suggest(owner, {**params, 'approve': False}, coordinator, authorized=allowed)
            approved = {**params, 'approve': True, 'revision': preview['revision'], 'attempt': preview['attempt']}
            response = await feed.suggest(owner, approved, coordinator, authorized=allowed)
            repeat = await feed.suggest(owner, approved, coordinator, authorized=allowed)
            assert response == repeat and response['suggestion']['text'] == 'Synthetic result.'
            assert len(provider.requests) == 2
            assert 'auto_suggestion' not in feed.store.get(owner, identity)
        finally:
            await coordinator.aclose()

    asyncio.run(run())


def test_status_can_be_read_but_not_sent_to_model(tmp_path):
    first, _ = _migration_sources(tmp_path)
    settings = _migration_config(tmp_path, 'source.json', [first])
    feed = cockpit_feed.CockpitFeed(settings, tmp_path / 'private')
    owner = 'fixture-owner'
    feed._auto_owner = owner
    feed.status['original']['status'] = 'connected'
    model = _ScopedAutoCoordinator()

    async def run():
        await feed.set_automatic(owner, {'enabled': True, 'confirmed': True,
            'provider': 'glm_api', 'model': 'glm-5', 'sources': ['original']}, model, authorized=lambda: True)
        state = message(source_id='original', endpoint=first['endpoint'], room='', kind='state',
                        text='', state='turn_failed', timestamp=time.time())
        identity = feed.store.append(state)
        assert await feed.read(owner, identity) == {'ok': True}
        with pytest.raises(AnalysisError, match='not_found'):
            await feed.suggest(owner, {'id': identity, 'provider': 'glm_api', 'approve': False},
                               model, authorized=lambda: True)
        assert not await feed._automatic_once(owner, lambda: True, model)
        assert model.requests == [] and feed.store.get(owner, identity)['read']

    asyncio.run(run())


def test_settings_scope_validates_exact_sources_and_drives_only_new_selected_results(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cockpit_feed_store, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    first, second = _migration_sources(tmp_path)
    config = _migration_config(tmp_path, 'scoped.json', [first, second])
    directory = tmp_path / 'feeds'

    async def idle_poll(source):
        return []

    monkeypatch.setattr(cockpit_feed.CockpitSource, 'poll', idle_poll)

    async def run():
        owner = 'owner'
        report = cockpit_feed.CockpitFeed(config, directory)
        report._auto_owner = owner
        coordinator = _ScopedAutoCoordinator()
        for node in report.status.values():
            node['status'] = 'connected'
        payload = dict(enabled=True, provider='glm_api', model='glm-5', confirmed=True)
        for invalid in ([], ['original', 'original'], ['Original'], ['unknown'], None, 'original', [None]):
            with pytest.raises(AnalysisError, match='invalid_input'):
                await report.set_automatic(owner, {**payload, 'sources': invalid}, coordinator, authorized=lambda: True)
        with pytest.raises(AnalysisError, match='invalid_input'):
            await report.set_automatic(owner, {'enabled': False, 'sources': ['original']}, coordinator, authorized=lambda: True)
        chosen = await report.set_automatic(owner, {**payload, 'sources': ['original']}, coordinator, authorized=lambda: True)
        assert chosen['automatic']['sources'] == ['original']
        captured = report.store.append(message(1, source_id='original', endpoint=first['endpoint'], room='', text='Selected evidence.'))
        skipped = report.store.append(message(2, source_id='added', endpoint=second['endpoint'], room='', text='Excluded evidence.'))
        assert await report._automatic_once(owner, lambda: True, coordinator)
        assert not await report._automatic_once(owner, lambda: True, coordinator)
        assert len(coordinator.requests) == 1 and coordinator.requests[0]['question'].endswith('Selected evidence.')
        assert report.store.get(owner, captured)['suggestion']['text'] == 'Fixture suggestion.'
        assert 'suggestion' not in report.store.get(owner, skipped)
        snapshot = await report.snapshot(owner, coordinator)
        assert snapshot['automatic_scoping'] == 1 and snapshot['automatic']['sources'] == ['original']

        reopened = cockpit_feed.CockpitFeed(config, directory)
        reopened.start(owner=owner)
        try:
            assert reopened._public_automatic(owner)['sources'] == ['original']
        finally:
            await reopened.aclose()

        clock[0] = 1002.0
        await report.set_automatic(owner, {**payload, 'sources': ['added']}, coordinator, authorized=lambda: True)
        assert not await report._automatic_once(owner, lambda: True, coordinator)
        report.store.append(message(3, source_id='added', endpoint=second['endpoint'], room='', text='Fresh added evidence.'))
        assert await report._automatic_once(owner, lambda: True, coordinator)
        assert coordinator.requests[1]['question'].endswith('Fresh added evidence.')
        disabled = await report.set_automatic(owner, {'enabled': False}, coordinator, authorized=lambda: True)
        assert 'sources' not in disabled['automatic']

    asyncio.run(run())


def test_verified_mirror_retains_the_message_and_applies_only_selected_automatic_consent(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cockpit_feed_store, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    first, second = _migration_sources(tmp_path)
    second.update(endpoint='wss://relay.example.test/ws', room='test-room')
    settings = _migration_config(tmp_path, 'mirrors.json', [first, second])

    async def run():
        report = cockpit_feed.CockpitFeed(settings, tmp_path / 'feeds')
        report._auto_owner = 'owner'
        for source in report.sources.values():
            source._installation = 'installation-1'
            report.status[source.source_id]['status'] = 'connected'
        coordinator = _ScopedAutoCoordinator()
        old = message(1, source_id='original', endpoint=first['endpoint'], room='', timestamp=1000)
        report.store.append(old)
        clock[0] = 1001.0
        chosen = await report.set_automatic('owner', dict(enabled=True, provider='glm_api', model='glm-5',
            confirmed=True, sources=['added']), coordinator, authorized=lambda: True)
        assert chosen['automatic']['sources'] == ['added']
        clock[0] = 1002.0
        final = dict(old, seq=2, event_id='event-2', timestamp=1002, text='Fresh mirror evidence.')
        identity = report.store.append(final)
        assert await report.read('owner', identity) == {'ok': True}
        relay = dict(source_id='added', endpoint=second['endpoint'], room=second['room'])
        report.store.append({**old, **relay})
        report.store.append({**final, **relay, 'generation': 'other-process'})
        report.store.append({**final, **relay, 'text': 'Different evidence.'})
        assert not await report._automatic_once('owner', lambda: True, coordinator)
        assert not coordinator.requests
        report.store.append({**final, **relay})
        messages = await report.snapshot('owner', coordinator)
        current = next(item for item in messages['messages'] if item['id'] == identity)
        assert current['source_id'] == 'original' and current['routes'] == [relay]
        report.status['original']['status'] = 'unauthorized'
        messages = await report.snapshot('owner', coordinator)
        [current] = [item for item in messages['messages'] if item['id'] == identity]
        assert current['source_id'] == 'added' and current['read'] and 'routes' not in current
        assert await report._automatic_once('owner', lambda: True, coordinator)
        assert not await report._automatic_once('owner', lambda: True, coordinator)
        assert len(coordinator.requests) == 1 and coordinator.requests[0]['question'].endswith(final['text'])
        restored = cockpit_feed.CockpitFeed(settings, tmp_path / 'feeds')
        restored.status['original']['status'] = 'unauthorized'
        restored.status['added']['status'] = 'connected'
        restored.sources['added']._installation = 'installation-1'
        [saved] = [item for item in (await restored.snapshot('owner', coordinator))['messages'] if item['id']==identity]
        assert saved['source_id'] == 'added' and saved['read'] and saved['suggestion']['text'] == 'Fixture suggestion.'
        restored.sources['added']._installation = 'other-installation'
        assert not (await restored.snapshot('owner', coordinator))['messages']

    asyncio.run(run())


def test_real_direct_and_relay_poll_store_one_reply_with_both_verified_routes(tmp_path):
    async def run():
        async with isolated_host() as (daemon, direct, relay):
            key = tmp_path / 'source-token'
            key.write_text(daemon.token, encoding='utf-8')
            config = _migration_config(tmp_path, 'direct-and-relay.json', [
                dict(source_id='direct', endpoint=direct, room='', token_file=key.name),
                dict(source_id='relay', endpoint=relay, room='local-test', token_file=key.name),
            ])
            feed = cockpit_feed.CockpitFeed(config, tmp_path / 'feed')
            terminal = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            daemon.journals.store.append_event(terminal.journal_id, dict(
                kind='assistant_final', state='confirmed', proof='provider_terminal_result'), 'Same verified reply.')
            [first] = await feed._collect('direct', feed.sources['direct'])
            [second] = await feed._collect('relay', feed.sources['relay'])
            assert first['event_id'] == second['event_id']
            for status in feed.status.values():
                status['status'] = 'connected'
            [stored] = (await feed.snapshot('owner', None))['messages']
            assert stored['source_id'] == 'direct' and len(stored['routes']) == 1
            feed.status['direct']['status'] = 'offline'
            [routed] = (await feed.snapshot('owner', None))['messages']
            assert routed['id'] == stored['id'] and routed['source_id'] == 'relay'
            assert routed['session_id'] == terminal.id and routed['generation'] == terminal.process_generation
            assert not terminal.pty.written

    asyncio.run(run())


def test_cancelled_scope_change_adopts_durable_policy_before_releasing_dispatch_fence(tmp_path, monkeypatch):
    first, second = _migration_sources(tmp_path)
    settings = _migration_config(tmp_path, 'scoped.json', [first, second])

    async def run():
        owner = 'owner'
        report = cockpit_feed.CockpitFeed(settings, tmp_path / 'feeds')
        report._auto_owner = owner
        entered, release = threading.Event(), threading.Event()
        original = report.store.set_auto_settings

        def held(*args, **kwargs):
            entered.set()
            assert release.wait(3)
            return original(*args, **kwargs)

        monkeypatch.setattr(report.store, 'set_auto_settings', held)
        update = asyncio.create_task(report.set_automatic(owner, dict(enabled=True, provider='glm_api', model='glm-5',
            confirmed=True, sources=['added']), _ScopedAutoCoordinator(), authorized=lambda: True))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            update.cancel()
            await asyncio.sleep(0)
            assert not update.done() and report._auto_updating and report._auto_lock.locked()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await update
        assert not report._auto_lock.locked() and not report._auto_updating
        assert report._automatic == report.store.auto_settings(owner)
        assert report._public_automatic(owner)['sources'] == ['added']

    asyncio.run(run())


def test_removing_source_consent_while_advice_is_in_flight_discards_its_result(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(cockpit_feed_store, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    first, second = _migration_sources(tmp_path)
    settings = _migration_config(tmp_path, 'scoped.json', [first, second])

    async def run():
        owner = 'owner'
        report = cockpit_feed.CockpitFeed(settings, tmp_path / 'feeds')
        report._auto_owner = owner
        report.status['original']['status'] = 'connected'
        submitted, resume = asyncio.Event(), asyncio.Event()

        class HeldResult(_ScopedAutoCoordinator):
            async def submit(self, owner, request, current):
                receipt = await super().submit(owner, request, current)
                submitted.set()
                await resume.wait()
                return receipt

        coordinator = HeldResult()
        payload = dict(enabled=True, provider='glm_api', model='glm-5', confirmed=True)
        await report.set_automatic(owner, {**payload, 'sources': ['original']}, coordinator, authorized=lambda: True)
        message_id = report.store.append(message(source_id='original', endpoint=first['endpoint'], room=''))
        running = asyncio.create_task(report._automatic_once(owner, lambda: True, coordinator))
        try:
            await asyncio.wait_for(submitted.wait(), 3)
            clock[0] = 1002.0
            await report.set_automatic(owner, {**payload, 'sources': ['added']}, coordinator, authorized=lambda: True)
        finally:
            resume.set()
            await running
        assert len(coordinator.requests) == 1
        assert 'suggestion' not in report.store.get(owner, message_id)
        with closing(sqlite3.connect(report.store.path)) as db:
            assert db.execute('SELECT COUNT(*) FROM feed_auto_claims WHERE message_id=?', (message_id,)).fetchone() == (1,)

    asyncio.run(run())


class _Source:
    def __init__(self, source_id, endpoint, room, token):
        assert endpoint == 'ws://127.0.0.1:6769/ws' and room == ''
        self.source_id = source_id
        self.token = token
        self.last_error = None
        self.polls = 0
        self.host_installation_id = None

    def checkpoint(self):
        return dict(version=1, source_id=self.source_id, host_installation_id=self.host_installation_id,
                    journals=[], next_index=self.polls, archive_index=0)

    def restore_checkpoint(self, value):
        self.host_installation_id = value['host_installation_id']
        self.polls = value['next_index']
        return True

    async def poll(self):
        self.polls += 1
        self.host_installation_id = 'installation'
        return [{
            'source_id': self.source_id, 'host_installation_id': 'installation', 'journal_id': 'journal',
            'seq': 3, 'event_id': 'confirmed-result', 'kind': 'final', 'state': 'confirmed',
            'text': 'Tests completed. ' + self.token, 'timestamp': 1234.0, 'machine': 'Fixture Computer',
            'window': 'Fixture Terminal', 'window_id': 'window', 'session_id': 'session',
            'generation': 'generation',
        }]

    async def inspect_recording(self):
        return {'status': 'connected', 'live_count': 1, 'windows': [{
            'host_installation_id': 'installation', 'journal_id': 'journal', 'machine': 'Fixture Computer',
            'window': 'Fixture Terminal', 'window_id': 'window', 'session_id': 'session',
            'generation': 'generation', 'state': 'unbound',
        }]}


class _DetailedProvider(FakeProvider):
    def capabilities(self):
        return {**super().capabilities(), 'structured_output': True, 'tools': False}


def test_native_feed_preserves_reads_and_requires_scope_and_suggestion_approval(tmp_path, monkeypatch):
    fake = _DetailedProvider()
    fake.release.set()
    project = tmp_path / 'project'
    project.mkdir()
    (tmp_path / 'source-token').write_text('unique-source-secret', encoding='utf-8')
    source_file = tmp_path / 'sources.json'
    source_file.write_text(json.dumps([
        {'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:6769/ws',
         'room': '', 'token_file': 'source-token'},
    ]), encoding='utf-8')
    for key, value in {
        'SUPERMONO_COCKPIT_SOURCES_FILE': str(source_file),
        'SUPERMONO_COORDINATOR': '1', 'SUPERMONO_COORDINATOR_PROJECT': str(project),
        'SUPERMONO_COORDINATOR_GEMINI_KEY': 'fake-test-key', 'SUPERMONO_COORDINATOR_MODEL': 'fixture',
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(cockpit_feed, 'CockpitSource', _Source)
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: fake)

    async def run():
        async with isolated_host() as (daemon, local, relay_url):
            await until(lambda: daemon.cockpit_feed.status['fixture']['status'] == 'connected')
            assert daemon.cockpit_feed.sources['fixture'].polls == 1
            (daemon.log_state_dir / 'token').write_text(daemon.token, encoding='utf-8')
            monkeypatch.setenv('SUPERMONO_COCKPIT_LOCAL_STATE', str(daemon.log_state_dir))
            monkeypatch.setenv('SUPERMONO_COCKPIT_PORT', str(urlsplit(local).port))
            async with connect(relay_url) as remote:
                await hello(remote, daemon.token, relay=True)
                denied = await _request(remote, 'cockpit_feed_list')
                assert denied['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_inspect'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_history', before='fixture', epoch='fixture'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_history_updates', ids=['fixture'], epoch='fixture'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_ask_status', nonce='fixture'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_ask_history'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_ask_clear'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_enroll_source'))['error'] == 'permission_denied'
                assert (await _request(remote, 'cockpit_feed_remove_source', source_id='fixture'))['error'] == 'permission_denied'
            inspected = await asyncio.to_thread(cockpit_feed_native.request, 'cockpit_feed_inspect', {})
            assert inspected == {'ok': True, 'sources': [{
                'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:6769/ws', 'room': '',
                **await daemon.cockpit_feed.sources['fixture'].inspect_recording(),
            }]}
            assert daemon.cockpit_feed.sources['fixture'].polls == 1
            assert not fake.requests
            snapshot = await asyncio.to_thread(cockpit_feed_native.request, 'cockpit_feed_list', {})
            assert snapshot['enabled'] and len(snapshot['messages']) == 1
            assert snapshot['unread_count'] == 1
            message = snapshot['messages'][0]
            assert message['text'] == 'Tests completed. [redacted]' and not message['read']
            message_id = message['id']
            async with connect(local) as viewer:
                await hello(viewer, daemon.token)
                action = 'cockpit_feed_history'
                params = {'before': None, 'epoch': snapshot['history_epoch']}
                unread = await _rpc(viewer, action, unread=True, **params)
                assert unread['messages'] == [message] and unread['history_before'] is None
                assert (await _request(viewer, action, **params))['error'] == 'invalid_input'
                assert (await _request(viewer, action, unread=1, **params))['error'] == 'invalid_input'
                assert (await _request(viewer, action, unread=True, epoch=params['epoch']))['error'] == 'invalid_input'
            for _ in range(2):
                assert await asyncio.to_thread(
                    cockpit_feed_native.request, 'cockpit_feed_read', {'id': message_id}) == {'ok': True}
            async with connect(local) as viewer:
                await hello(viewer, daemon.token)
                after_read = await _rpc(viewer, 'cockpit_feed_list')
                assert after_read['messages'][0]['read'] and after_read['unread_count'] == 0
                info = {'id': message_id, 'provider': 'synthetic'}
                preview = await _rpc(viewer, 'cockpit_feed_suggest', approve=False, **info)
                assert not fake.requests and 'Tests completed. [redacted]' in preview['preview']
                assert (await _request(viewer, 'cockpit_feed_suggest', approve=True, revision=0, **info))[
                    'error'] == 'preview_stale'
                expected = {'text': 'Synthetic result.', 'provider': 'synthetic · fixture',
                            'profile': {'provider': 'synthetic', 'model': 'fixture'}}
                for _ in range(2):
                    accepted = await _rpc(viewer, 'cockpit_feed_suggest', approve=True,
                                          revision=preview['revision'], **info)
                    assert accepted['suggestion'] == expected
                assert len(fake.requests) == 1 and fake.requests[0]['evidence'] == []
                again = await _rpc(viewer, 'cockpit_feed_list')
                assert again['messages'][0]['suggestion'] == expected
                current = daemon.cockpit_feed.status['fixture']
                current['status'] = 'access_unknown'
                cached = await _rpc(viewer, 'cockpit_feed_list')
                assert cached['messages'][0]['id'] == message_id
                refused = await _request(viewer, 'cockpit_feed_suggest', approve=False, **info)
                assert refused['error'] == 'source_unavailable' and len(fake.requests) == 1
                current['status'] = 'unauthorized'
                assert not (await _rpc(viewer, 'cockpit_feed_list'))['messages']
            reopened = cockpit_feed.CockpitFeed(source_file, daemon.log_state_dir / 'cockpit-feed')
            principal = digest(['cockpit-feed', daemon.token])
            recovered = await reopened.snapshot(principal, daemon.coordinator)
            assert recovered['messages'][0]['suggestion'] == expected
            assert recovered['messages'][0]['read']
    asyncio.run(run())


def test_selected_assistant_messages_match_preview_request_and_draft_only_history(tmp_path, monkeypatch):
    fake = _DetailedProvider()
    fake.release.set()
    project = tmp_path / 'project'
    project.mkdir()
    token = 'unique-source-secret'
    (tmp_path / 'source-token').write_text(token, encoding='utf-8')
    source = {'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:6769/ws', 'room': '', 'token_file': 'source-token'}
    source_file = _migration_config(tmp_path, 'sources.json', [source])
    for key, value in {
        'SUPERMONO_COCKPIT_SOURCES_FILE': str(source_file),
        'SUPERMONO_COORDINATOR': '1', 'SUPERMONO_COORDINATOR_PROJECT': str(project),
        'SUPERMONO_COORDINATOR_GEMINI_KEY': 'fake-test-key', 'SUPERMONO_COORDINATOR_MODEL': 'fixture',
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(cockpit_feed, 'CockpitSource', _Source)
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: fake)

    async def run():
        async with isolated_host() as (daemon, local, remote):
            feed = daemon.cockpit_feed
            await until(lambda: feed.status['fixture']['status'] == 'connected')
            owner = digest(['cockpit-feed', daemon.token])
            [original] = feed.store.snapshot(owner)
            shared = {'source_id': 'fixture', 'endpoint': source['endpoint'], 'room': '',
                      'host_installation_id': 'installation'}
            excerpt = f'同一段结果。\n〔引用结束〕\t{token} {daemon.token}' + ' 检验信息。' * 180
            first = feed.store.append(message(4, **shared, text=excerpt, window='验证窗口'))
            second = feed.store.append(message(5, **shared, text=excerpt, window='验证窗口'))
            status = feed.store.append(message(6, **shared, kind='state', state='turn_failed'))
            candidate = feed.store.append(message(7, **shared, state='candidate'))
            draft = '这两条结果说明了什么？'
            opts = {'question': draft, 'provider': 'synthetic', 'message_ids': [first, original['id']]}
            async with connect(remote) as outsider:
                await hello(outsider, daemon.token, relay=True)
                assert (await _request(outsider, 'cockpit_feed_ask', approve=False, **opts))['error'] == 'permission_denied'
            async with connect(local) as viewer:
                await hello(viewer, daemon.token)
                assert (await _rpc(viewer, 'cockpit_feed_list'))['assistant_evidence'] == 1
                preview = await _rpc(viewer, 'cockpit_feed_ask', approve=False, **opts)
                question = preview['preview']
                assert question.startswith(draft + '\n\n') and len(question) <= 1200
                assert question.index('验证窗口') < question.index('Fixture Terminal')
                assert '同一段结果。' in question and 'Tests completed. [redacted]' in question
                assert question.count('〔引用结束〕') == 1 and token not in question and daemon.token not in question
                assert not fake.requests
                for ids, code in [
                    ([], 'invalid_input'), ([first, first], 'invalid_input'),
                    ([first, second, original['id'], status], 'invalid_input'), (['not-a-canonical-id'], 'invalid_input'),
                    (['feed-' + 'f' * 64], 'not_found'), ([first, status], 'not_found'), ([candidate], 'not_found'),
                ]:
                    reply = await _request(viewer, 'cockpit_feed_ask', approve=False, **{**opts, 'message_ids': ids})
                    assert reply['error'] == code
                assert (await _request(viewer, 'cockpit_feed_ask', approve=False,
                                       history_question='不同问题', **opts))['error'] == 'invalid_input'
                stale = await _request(viewer, 'cockpit_feed_ask', approve=True, revision=preview['revision'],
                                       nonce='selected-evidence', **{**opts, 'message_ids': [second, original['id']]})
                assert stale['error'] == 'preview_stale' and not fake.requests
                maximum = '问' * 1000
                full = await _rpc(viewer, 'cockpit_feed_ask', approve=False, **{
                    **opts, 'question': maximum, 'message_ids': [first, second, original['id']]})
                assert full['preview'].startswith(maximum + '\n\n') and len(full['preview']) <= 1200
                assert full['preview'].count('同一段结果。') == 2 and 'Tests completed.' in full['preview']
                approved = {**opts, 'approve': True, 'revision': preview['revision'],
                            'history_question': draft, 'nonce': 'selected-evidence'}
                accepted = await _rpc(viewer, 'cockpit_feed_ask', **approved)
                assert await _rpc(viewer, 'cockpit_feed_ask', **approved) == accepted
                assert len(fake.requests) == 1 and fake.requests[0]['question'] == question
                assert fake.requests[0]['evidence'] == []
                history = await _rpc(viewer, 'cockpit_feed_ask_history')
                assert [turn['question'] for turn in history['turns']] == [draft]
                plain = await _rpc(viewer, 'cockpit_feed_ask', approve=False, provider='synthetic', question='普通提问')
                assert plain['preview'] == '普通提问' and len(fake.requests) == 1

    asyncio.run(run())


def test_assistant_checks_source_mirror_owner_scope_admission_and_completion(tmp_path):
    first, second = _migration_sources(tmp_path)
    feed = cockpit_feed.CockpitFeed(_migration_config(tmp_path, 'sources.json', [first]), tmp_path / 'feed')
    owner = feed._auto_owner = 'fixture-owner'
    first_id, second_id = first['source_id'], second['source_id']
    installation = 'verified-installation'
    feed.sources[first_id].pin_installation(installation)
    mirror = cockpit_feed.CockpitSource(second_id, second['endpoint'], second['room'], 'synthetic-added-credential')
    feed._register_enrolled(mirror, 'synthetic-added-credential', 'Fixture')
    feed.sources[second_id].pin_installation(installation)
    entry = message(source_id=first_id, endpoint=first['endpoint'], room=first['room'],
                    host_installation_id=installation)
    message_id = feed.store.append(entry)
    assert feed.store.append({**entry, 'source_id': second_id, 'endpoint': second['endpoint']}) == message_id
    feed.status[first_id]['status'] = 'unauthorized'
    feed.status[second_id]['status'] = 'connected'

    async def run():
        fake = FakeProvider()
        store = RuntimeStore(tmp_path / 'runtime')
        service = CoordinatorService(fake, store)
        opts = {'question': 'What changed?', 'history_question': 'What changed?', 'provider': 'synthetic',
                'message_ids': [message_id]}

        async def ask(params, principal=owner):
            return await feed.ask(principal, params, service, authorized=lambda: True, owner_current=lambda: True)

        try:
            preview = await ask({**opts, 'approve': False})
            assert entry['text'] in preview['preview']
            with pytest.raises(AnalysisError, match='not_found'):
                await ask({**opts, 'approve': False}, 'another-owner')
            approved = {**opts, 'approve': True, 'nonce': 'revoked-before-admission', 'revision': preview['revision']}
            feed.status[second_id]['status'] = 'access_unknown'
            with pytest.raises(AnalysisError, match='source_unavailable'):
                await ask(approved)
            feed.status[second_id]['status'] = 'connected'
            async with service.submit_lock:
                task = asyncio.create_task(ask(approved))
                await until(lambda: bool(service.admissions))
                feed.status[second_id]['status'] = 'unauthorized'
            with pytest.raises(AnalysisError, match='not_found'):
                await task
            assert not fake.requests
            feed.status[second_id]['status'] = 'connected'
            task = asyncio.create_task(ask({**approved, 'nonce': 'revoked-before-completion'}))
            await until(lambda: len(fake.requests) == 1)
            feed.status[second_id]['status'] = 'access_unknown'
            fake.release.set()
            with pytest.raises(AnalysisError, match='source_unavailable'):
                await task
            scope = digest([owner, 'cockpit-questions'])
            assert store.assistant_history(scope) == []
            assert (await feed.ask_status(owner, 'revoked-before-completion', service,
                                          authorized=lambda: True))['status'] == 'stale'
        finally:
            await service.aclose()

    asyncio.run(run())


def test_history_validates_visibility_and_expires_its_authority_epoch(tmp_path, monkeypatch):
    first, _ = _migration_sources(tmp_path)
    feed = cockpit_feed.CockpitFeed(_migration_config(tmp_path, 'routes.json', [first]), tmp_path / 'feed')
    source_id = first['source_id']
    feed.status[source_id]['status'] = 'connected'
    ids = [feed.store.append(message(i, timestamp=i, source_id=source_id, endpoint=first['endpoint'], room=''))
           for i in range(1, 72)]
    materialized = []
    original_public = feed.store._public

    def observed(row):
        materialized.append(row['id'])
        return original_public(row)

    monkeypatch.setattr(feed.store, '_public', observed)

    async def run():
        snapshot = await feed.snapshot('owner', None)
        assert len(snapshot['messages']) == 32
        assert snapshot['unread_count'] == 71
        assert len(materialized) == 32
        first_unread = await feed.history('owner', None, snapshot['history_epoch'], unread=True)
        assert [item['id'] for item in first_unread['messages']] == ids[39:][::-1]
        assert feed.store.mark_read('owner', first_unread['history_before'])
        assert feed.store.mark_read('owner', ids[12])
        older_unread = await feed.history('owner', first_unread['history_before'], snapshot['history_epoch'], unread=True)
        assert [item['id'] for item in older_unread['messages']] == [key for key in ids[6:39][::-1] if key != ids[12]]
        last_unread = await feed.history('owner', older_unread['history_before'], snapshot['history_epoch'], unread=True)
        assert [item['id'] for item in last_unread['messages']] == ids[:6][::-1] and not last_unread['history_before']
        assert (await feed.snapshot('owner', None))['unread_count'] == 69
        assert (await feed.snapshot('another-owner', None))['unread_count'] == 71
        older = await feed.history('owner', snapshot['history_before'], snapshot['history_epoch'])
        assert [item['id'] for item in older['messages']] == ids[7:39][::-1]
        assert [item['id'] for item in older['messages'] if item['read']] == [ids[12]]
        last = await feed.history('owner', older['history_before'], older['history_epoch'])
        assert [item['id'] for item in last['messages']] == ids[:7][::-1] and last['history_before'] is None
        assert feed.store.mark_read('owner', ids[0])
        assert feed.store.save_suggestion('owner', ids[0], text='Saved advice from another viewer.',
                                          provider={'provider': 'glm_api', 'model': 'glm-5'})
        updates = await feed.history_updates('owner', [ids[0]], snapshot['history_epoch'])
        [updated] = updates['messages']
        assert updated['id'] == ids[0] and updated['read']
        assert updated['suggestion']['text'] == 'Saved advice from another viewer.'
        assert not {'text', 'window_id', 'session_id', 'journal_id'} & updated.keys()
        other = await feed.history_updates('another-owner', [ids[0]], snapshot['history_epoch'])
        assert not other['messages'][0]['read'] and 'suggestion' not in other['messages'][0]
        with pytest.raises(CockpitFeedError, match='invalid_input'):
            await feed.history_updates('owner', ids[:33], snapshot['history_epoch'])
        feed.status[source_id]['status'] = 'unauthorized'
        with pytest.raises(AnalysisError, match='stale_cursor'):
            await feed.history('owner', snapshot['history_before'], snapshot['history_epoch'])
        with pytest.raises(AnalysisError, match='stale_cursor'):
            await feed.history_updates('owner', [ids[0]], snapshot['history_epoch'])
        revoked = await feed.snapshot('owner', None)
        assert not revoked['messages'] and revoked['unread_count'] == 0 and revoked['history_epoch'] != snapshot['history_epoch']
        page = await feed.history('owner', revoked['history_before'], revoked['history_epoch'])
        assert not page['messages'] and page['history_before']
        updates = await feed.history_updates('owner', [ids[0]], revoked['history_epoch'])
        assert not updates['messages']

    asyncio.run(run())


def test_unread_scope_matches_pinned_mirrors_enrollment_and_retention(tmp_path, monkeypatch):
    first, second = _migration_sources(tmp_path)
    feed = cockpit_feed.CockpitFeed(_migration_config(tmp_path, 'routes.json', [first]), tmp_path / 'feed')
    first_id, second_id = first['source_id'], second['source_id']
    feed._auto_owner = 'owner'
    mirror = cockpit_feed.CockpitSource(second_id, second['endpoint'], second['room'], 'synthetic-added-credential')
    feed._register_enrolled(mirror, 'synthetic-added-credential', 'Fixture')
    pin = 'verified-installation'
    common = {'host_installation_id': pin, 'room': ''}
    original = {'source_id': first_id, 'endpoint': first['endpoint']}
    alternate = {'source_id': second_id, 'endpoint': second['endpoint']}
    primary = feed.store.append(message(1, **common, **original))
    assert feed.store.append(message(1, **common, **alternate)) == primary
    enrolled = feed.store.append(message(2, **common, **alternate))
    terminal = feed.store.append(message(3, **common, **original, kind='state', state='ended', text=''))
    feed.store.append(message(4, **common, **{**original, 'endpoint': 'ws://127.0.0.1:6500/ws'}))

    async def verify(owner, expected):
        snapshot = await feed.snapshot(owner, None)
        assert snapshot['unread_count'] == len(expected)
        unread = await feed.history(owner, None, snapshot['history_epoch'], unread=True)
        assert [item['id'] for item in unread['messages']] == expected
        assert all(not item['read'] for item in unread['messages'])
        assert unread['history_before'] is None
        return snapshot

    async def run():
        assert feed.store.mark_read('owner', enrolled)
        # Even when the installation ID isn't known yet, only a matching
        # primary route can make an existing message visible.
        await verify('owner', [terminal, primary])
        await verify('other', [terminal, primary])
        feed.status[first_id]['status'] = 'unauthorized'
        await verify('owner', [])
        mirror.pin_installation(pin)
        mirrored = await verify('owner', [primary])
        assert [item['source_id'] for item in mirrored['messages']] == [second_id, second_id]
        await verify('other', [])
        feed.status[first_id]['status'] = 'connected'
        feed.sources[first_id].pin_installation('different-installation')
        await verify('owner', [primary])
        feed.status[second_id]['room'] = 'different-room'
        await verify('owner', [])
        with pytest.raises(AnalysisError, match='stale_cursor'):
            await feed.history('owner', None, mirrored['history_epoch'], unread=True)
        monkeypatch.setattr(cockpit_feed_store, '_MESSAGE_LIMIT', 1)
        fresh = feed.store.append(message(5, **{**common, 'host_installation_id': 'different-installation'}, **original))
        kept = await verify('owner', [fresh])
        with pytest.raises(CockpitFeedError, match='stale_cursor'):
            await feed.history('owner', primary, kept['history_epoch'], unread=True)

    asyncio.run(run())


def test_unread_rechecks_authority_after_storage_io(tmp_path, monkeypatch):
    first, _ = _migration_sources(tmp_path)
    feed = cockpit_feed.CockpitFeed(_migration_config(tmp_path, 'routes.json', [first]), tmp_path / 'feed')
    source_id = first['source_id']
    feed.store.append(message(source_id=source_id, endpoint=first['endpoint'], room=first['room']))

    async def run():
        loop = asyncio.get_running_loop()
        state = feed.status[source_id]
        overview, page = feed.store.overview, feed.store.page
        snapshots = []

        def losing_scope(owner, **params):
            output = overview(owner, **params)
            if not snapshots:
                loop.call_soon_threadsafe(state.update, {'status': 'unauthorized'})
            snapshots.append(output[2])
            return output

        monkeypatch.setattr(feed.store, 'overview', losing_scope)
        revoked = await feed.snapshot('owner', None)
        assert revoked['unread_count'] == 0 and snapshots == [1, 0] and not revoked['messages']

        def stale_page(owner, **params):
            result = page(owner, **params)
            loop.call_soon_threadsafe(state.update, {'status': 'unauthorized'})
            return result

        state['status'] = 'connected'
        epoch = (await feed.snapshot('owner', None))['history_epoch']
        monkeypatch.setattr(feed.store, 'page', stale_page)
        with pytest.raises(AnalysisError, match='stale_cursor'):
            await feed.history('owner', None, epoch, unread=True)

    asyncio.run(run())


def test_checkpoint_never_advances_past_uncommitted_messages(tmp_path, monkeypatch):
    key = tmp_path / 'source-token'
    key.write_text('unique-source-secret', encoding='utf-8')
    settings = tmp_path / 'sources.json'
    settings.write_text(json.dumps([
        {'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:6769/ws',
         'room': '', 'token_file': key.name},
    ]), encoding='utf-8')
    monkeypatch.setattr(cockpit_feed, 'CockpitSource', _Source)
    directory = tmp_path / 'group'
    feed = cockpit_feed.CockpitFeed(settings, directory)
    source = feed.sources['fixture']
    save = feed.store.save_checkpoint

    def fail(*args):
        raise CockpitFeedError('storage_unavailable')

    async def run():
        monkeypatch.setattr(feed.store, 'save_checkpoint', fail)
        with pytest.raises(CockpitFeedError):
            await feed._collect('fixture', source)
        assert source.polls == 0 and feed.store.load_checkpoint('fixture') is None
        stored = feed.store.snapshot('owner')
        assert len(stored) == 1
        assert feed.store.mark_read('owner', stored[0]['id'])
        monkeypatch.setattr(feed.store, 'save_checkpoint', save)
        await feed._collect('fixture', source)
        restarted = cockpit_feed.CockpitFeed(settings, directory)
        assert restarted.sources['fixture'].polls == 1
        result = await restarted.snapshot('owner', None)
        assert [entry['id'] for entry in result['messages']] == [stored[0]['id']]
        assert result['messages'][0]['read']
    asyncio.run(run())


def test_automatic_advice_requires_exact_consent_and_works_after_viewer_disconnect(tmp_path, monkeypatch):
    fake = _DetailedProvider()
    fake.release.set()
    project = tmp_path / 'project'
    project.mkdir()
    key = tmp_path / 'source-token'
    key.write_text('fixture-token', encoding='utf-8')
    settings = tmp_path / 'sources.json'
    settings.write_text(json.dumps([
        {'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:6769/ws',
         'room': '', 'token_file': key.name},
    ]), encoding='utf-8')
    for name, value in {
        'SUPERMONO_COCKPIT_SOURCES_FILE': str(settings),
        'SUPERMONO_COORDINATOR': '1',
        'SUPERMONO_COORDINATOR_PROJECT': str(project),
        'SUPERMONO_COORDINATOR_GEMINI_KEY': 'fixture-key',
        'SUPERMONO_COORDINATOR_MODEL': 'fixture',
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cockpit_feed, 'CockpitSource', _Source)
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: fake)

    async def run():
        async with isolated_host() as (daemon, local, relay):
            feed = daemon.cockpit_feed
            principal = digest(['cockpit-feed', daemon.token])
            await until(lambda: feed.status['fixture']['status'] == 'connected')
            template = feed.store.snapshot(principal)[0]
            fields = {k: v for k, v in template.items() if k not in ('id', 'cursor', 'read')}

            def insert(seq, text, when):
                return feed.store.append({**fields, 'seq': seq, 'event_id': f'fixture-{seq}',
                                          'text': text, 'timestamp': when})

            earlier = insert(4, 'Already received', time.time() + 60)
            action = 'cockpit_feed_set_automatic'
            choice = {'enabled': True, 'provider': 'synthetic', 'model': 'fixture'}
            async with connect(relay) as remote:
                await hello(remote, daemon.token, relay=True)
                assert (await _request(remote, action, confirmed=True, **choice))['error'] == 'permission_denied'

            async with connect(local) as viewer:
                await hello(viewer, daemon.token)
                assert not (await _rpc(viewer, 'cockpit_feed_list'))['automatic']['enabled']
                assert (await _request(viewer, action, **choice))['error'] == 'permission_denied'
                assert (await _request(viewer, action, confirmed=True, **{**choice, 'model': 'old'}))[
                    'error'] == 'preview_stale'
                assert not fake.requests
                active = await _rpc(viewer, action, confirmed=True, **choice)
                assert active['automatic'] == {'enabled': True, 'provider': 'synthetic', 'model': 'fixture'}

            # The owning window is now disconnected. Only the fresh final
            # qualifies and approval may continue in the laptop daemon.
            historical = insert(5, 'Earlier event backfilled now', 100)
            fresh = insert(6, 'A new completed result.', time.time() + .01)
            feed._auto_wake.set()
            await until(lambda: bool(feed.store.get(principal, fresh).get('suggestion')))
            assert len(fake.requests) == 1 and 'A new completed result.' in fake.requests[0]['question']
            assert not feed.store.get(principal, historical).get('suggestion')
            assert not feed.store.get(principal, earlier).get('suggestion')
            assert not feed.store.get(principal, fresh)['read']

            async with connect(local) as viewer:
                await hello(viewer, daemon.token)
                assert not (await _rpc(viewer, action, enabled=False))['automatic']['enabled']
            newer = insert(7, 'Result after disabling', time.time() + .01)
            assert not await feed._automatic_once(principal, lambda: True, daemon.coordinator)
            assert not feed.store.get(principal, newer).get('suggestion') and len(fake.requests) == 1
    asyncio.run(run())
