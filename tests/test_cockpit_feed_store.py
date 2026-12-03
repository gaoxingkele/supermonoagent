from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import os
import sqlite3
from types import SimpleNamespace

import pytest

from supermonoagent import cockpit_feed_store as storage
from supermonoagent.conversation_contract import canonical_json


def message(seq=1, **overrides):
    return dict({
        'source_id': 'desktop-origin', 'host_installation_id': 'installation-1',
        'journal_id': 'journal-1', 'seq': seq, 'event_id': f'event-{seq}',
        'kind': 'final', 'state': 'completed', 'text': 'A verified result',
        'timestamp': 1000.0 + seq, 'machine': '宿主机', 'window': '会话',
        'window_id': 'window-1', 'session_id': 'session-1', 'generation': 'process-1',
        'endpoint': 'https://localhost:9443/ws', 'room': 'qa-room',
    }, **overrides)


def test_mirrors_do_not_duplicate_or_reorder_and_reads_reopen_per_owner(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    record = message(kind='state', text='正在运行', state='running')
    message_id = feed.append(record)
    assert feed.mark_read('owner-a', message_id)
    mirror = dict(record, source_id='relay-mirror', endpoint='wss://relay.example/ws', room='other-route', timestamp=1099)
    assert feed.append(mirror) == message_id

    reopened = storage.CockpitFeedStore(path)
    assert reopened.get('owner-a', message_id) == dict(record, id=message_id, cursor=message_id, read=True)
    assert reopened.snapshot('owner-b') == [dict(record, id=message_id, cursor=message_id, read=False)]
    assert reopened.mark_read('owner-a', message_id) is True
    assert reopened.get('owner-b', 'feed-' + '0' * 64) is None


def test_paginate_stably_using_tied_origin_timestamps(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    ids = [feed.append(message(journal_id=f'journal-{i}', timestamp=20)) for i in range(3)]
    first = feed.snapshot('owner', limit=1)
    assert first[0]['id'] == max(ids)
    newer = feed.append(message(journal_id='journal-new', timestamp=21))
    remaining = feed.snapshot('owner', before=first[0]['cursor'])
    assert [item['id'] for item in remaining] == sorted(set(ids) - {max(ids)}, reverse=True)
    assert feed.snapshot('owner')[0]['id'] == newer


def test_page_advances_until_retained_messages_are_exhausted(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    ids = [feed.append(message(i, timestamp=i)) for i in range(1, 6)]
    first, cursor = feed.page('owner', limit=2)
    second, cursor = feed.page('owner', limit=2, before=cursor)
    third, cursor = feed.page('owner', limit=2, before=cursor)
    assert [entry['id'] for entry in first + second + third] == ids[::-1]
    assert cursor is None and all(not entry['read'] for entry in first + second + third)


def test_pruned_and_stale_replay_does_not_restore_message_or_read_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, '_MESSAGE_LIMIT', 2)
    monkeypatch.setattr(storage, '_STREAM_LIMIT', 3)
    directory = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(directory)
    old = feed.append(message(1))
    assert feed.mark_read('owner', old)
    latest = feed.append(message(3))
    newest = feed.append(message(1, journal_id='journal-other', timestamp=2000))
    reopened = storage.CockpitFeedStore(directory)
    assert reopened.append(message(1, timestamp=3000)) == old
    unseen_old = reopened.append(message(2, timestamp=3001))
    assert not reopened.mark_read('owner', old)
    assert reopened.get('owner', unseen_old) is None
    assert [item['id'] for item in reopened.snapshot('owner')] == [newest, latest]
    with pytest.raises(storage.CockpitFeedError, match='stale_cursor'):
        reopened.snapshot('owner', before=old)
    with closing(sqlite3.connect(reopened.path)) as connection:
        assert connection.execute('SELECT COUNT(*) FROM feed_reads').fetchone() == (0,)


def test_lagging_transport_fills_a_gap_without_replaying_pruned_history(tmp_path, monkeypatch):
    directory = tmp_path / 'feed'
    monkeypatch.setattr(storage, '_MESSAGE_LIMIT', 3)
    feed = storage.CockpitFeedStore(directory)
    direct = dict(source_id='direct')
    relay = dict(source_id='relay', endpoint='wss://relay.example.test/ws', room='fixture')
    first = feed.append(message(1, **direct))
    latest = feed.append(message(4, **direct))
    assert feed.mark_read('owner', first)
    assert feed.mark_read('owner', latest)
    earlier = feed.append(message(2, **relay))
    assert [item['id'] for item in feed.snapshot('owner')] == [latest, earlier, first]
    fourth = feed.append(message(5, **direct))
    restored = storage.CockpitFeedStore(directory)
    assert restored.append(message(1, timestamp=3000, **relay)) == first
    stale = restored.append(message(3, timestamp=3001, **direct))
    assert restored.get('owner', first) is restored.get('owner', stale) is None
    assert restored.append(message(2, **direct)) == earlier
    assert [item['id'] for item in restored.snapshot('owner')] == [fourth, latest, earlier]
    assert restored.get('owner', latest)['read']


def test_upgrade_preserves_the_replay_boundary_of_existing_streams(tmp_path):
    directory = tmp_path / 'feed'
    directory.mkdir()
    with closing(sqlite3.connect(directory / 'cockpit-feed.sqlite3')) as legacy, legacy:
        legacy.executescript('''CREATE TABLE feed_streams (
            host TEXT NOT NULL, journal TEXT NOT NULL, kind TEXT NOT NULL, seq INTEGER NOT NULL,
            event_id TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(host,journal,kind));
            INSERT INTO feed_streams VALUES ('installation-1','journal-1','final',4,'event-4',20);''')
    feed = storage.CockpitFeedStore(directory)
    relay = dict(source_id='relay', endpoint='wss://relay.example.test/ws', room='old-room')
    old_record = feed.append(message(3, **relay))
    assert feed.get('owner', old_record) is None
    head = feed.append(message(6, source_id='direct'))
    delayed = feed.append(message(5, **relay))
    assert [record['id'] for record in feed.snapshot('owner')] == [head, delayed]


def test_turn_outcome_and_terminal_notice_can_share_sequence_without_replay(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    terminal = message(4, kind='state', state='interrupted', event_id='terminal-4', text='')
    turn = message(4, kind='state', state='turn_interrupted', event_id='turn-4', text='Private provider detail')
    terminal_id = feed.append(terminal)
    turn_id = feed.append(turn)
    assert turn_id != terminal_id
    assert feed.mark_read('owner', turn_id)
    reopened = storage.CockpitFeedStore(path)
    assert reopened.append(dict(turn, source_id='mirror')) == turn_id
    assert reopened.append(dict(terminal, source_id='mirror')) == terminal_id
    rows = {row['state']: row for row in reopened.snapshot('owner')}
    assert rows['interrupted']['kind'] == rows['turn_interrupted']['kind'] == 'state'
    assert rows['turn_interrupted']['text'] == '' and rows['turn_interrupted']['read']
    assert not rows['interrupted']['read']


def test_shared_sequence_and_event_conflicts_are_refused(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    original = feed.append(message())
    for invalid in (message(event_id='different'), message(2, event_id='event-1')):
        with pytest.raises(storage.CockpitFeedError, match='source_conflict'):
            feed.append(invalid)
    other = feed.append(message(host_installation_id='installation-2'))
    assert original != other and len(feed.snapshot('owner')) == 2


def test_terminal_state_can_share_a_final_sequence_or_report_an_empty_journal(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    final = feed.append(message(4))
    final_state = message(4, event_id='terminal-4', kind='state', state='ended', text='')
    ended = feed.append(final_state)
    empty_state = message(0, journal_id='empty-journal', event_id='terminal-empty', kind='state', state='ended', text='')
    empty = feed.append(empty_state)
    assert len({final, ended, empty}) == 3
    assert feed.append(dict(final_state, source_id='mirror')) == ended
    assert feed.append(dict(empty_state, source_id='mirror')) == empty
    stale = feed.append(message(3, event_id='terminal-3', kind='state', state='ended', text=''))
    assert feed.get('owner', stale) is None
    assert {item['id'] for item in feed.snapshot('owner')} == {final, ended, empty}
    with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
        feed.append(message(0))
    for invalid in (dict(final_state, event_id='other-terminal-4'), dict(final_state, event_id='event-4')):
        with pytest.raises(storage.CockpitFeedError, match='source_conflict'):
            feed.append(invalid)


def test_bounds_and_secret_redaction_are_applied_before_persistence(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    raw_input = ('Authorization: Bearer synthetic-header-secret\n'
                 'password: "synthetic quoted secret"\n'
                 'private sk-syntheticbodysecret and https://user:synthetic-secret@host.example\n' + '界' * 4000)
    message_id = feed.append(message(text=raw_input))
    item = feed.get('owner', message_id)
    assert item['text'].count('[redacted]') == 4
    assert len(item['text'].encode('utf-8')) <= 2048
    for fake in ('synthetic-header-secret', 'synthetic quoted secret', 'syntheticbodysecret', 'synthetic-secret'):
        assert fake.encode() not in feed.path.read_bytes()
    for invalid in (message(token='synthetic-route-secret'), message(timestamp=float('nan')), message(True),
                    message(text='a' * (64 * 1024 + 1)), message(endpoint='https://example.com/ws?token=synthetic'),
                    message(endpoint='https://user:password@example.com/ws'), message(room='token=synthetic')):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            feed.append(invalid)
    with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
        feed.snapshot('owner', limit=101)
    for seq in range(2, 81):
        feed.append(message(seq, text='a' * 2048, machine='m' * 512, window='w' * 512))
    page = feed.snapshot('owner')
    assert 0 < len(page) < 81
    assert len(canonical_json(page)) <= 128 * 1024
    next_page = feed.snapshot('owner', before=page[-1]['cursor'])
    assert next_page and not {row['id'] for row in page}.intersection(row['id'] for row in next_page)


def test_concurrent_instances_deduplicate_transactionally(tmp_path):
    instances = [storage.CockpitFeedStore(tmp_path / 'feed') for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as threads:
        receipts = list(threads.map(lambda i: instances[i % 2].append(message()), range(12)))
    assert len(set(receipts)) == 1
    assert len(instances[0].snapshot('owner')) == 1


def test_database_construction_refuses_a_linked_path(tmp_path):
    unrelated = tmp_path / 'outside.sqlite3'
    unrelated.write_bytes(b'outside-fixture')
    feed_path = tmp_path / 'feed'
    feed_path.mkdir()
    try:
        os.link(unrelated, feed_path / 'cockpit-feed.sqlite3')
    except OSError:
        pytest.skip('fixture filesystem does not support hardlinks')
    with pytest.raises(storage.CockpitFeedError, match='storage_unavailable'):
        storage.CockpitFeedStore(feed_path)
    assert unrelated.read_bytes() == b'outside-fixture'


def test_approved_suggestions_restore_per_owner_with_model_and_message_provenance(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    original = message()
    message_id = feed.append(original)
    assert feed.mark_read('owner-a', message_id)
    first = {'provider': 'deepseek_api', 'model': 'deepseek-v4-pro'}
    second = {'provider': 'gemini_api', 'model': 'gemini-3-flash-preview'}
    assert feed.save_suggestion('owner-a', message_id, text='Verify the result.', provider=first)
    assert feed.save_suggestion('owner-b', message_id, text='Check the boundary.', provider=second)

    reopened = storage.CockpitFeedStore(path)
    assert reopened.get('owner-a', message_id) == dict(original, id=message_id, cursor=message_id, read=True,
        suggestion={'text': 'Verify the result.', 'provider': first})
    assert reopened.snapshot('owner-b') == [dict(original, id=message_id, cursor=message_id, read=False,
        suggestion={'text': 'Check the boundary.', 'provider': second})]
    assert 'suggestion' not in reopened.get('owner-c', message_id)
    assert reopened.save_suggestion('owner-a', message_id, text='Open the verification report.', provider=second)
    assert reopened.snapshot('owner-a')[0]['suggestion'] == {'text': 'Open the verification report.', 'provider': second}
    assert reopened.snapshot('owner-b')[0]['suggestion']['text'] == 'Check the boundary.'


def test_suggestion_schema_adds_to_an_existing_feed_without_changing_read_state(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    message_id = feed.append(message())
    assert feed.mark_read('owner', message_id)
    with closing(sqlite3.connect(feed.path)) as connection, connection:
        connection.execute('DROP TABLE feed_suggestions')
    reopened = storage.CockpitFeedStore(path)
    assert reopened.get('owner', message_id)['read'] is True
    assert 'suggestion' not in reopened.get('owner', message_id)
    assert reopened.save_suggestion('owner', message_id, text='Review.', provider={'provider': 'kimi_api', 'model': 'kimi-k2.5'})


def test_suggestion_text_is_bounded_redacted_and_deletes_with_old_message(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, '_MESSAGE_LIMIT', 2)
    monkeypatch.setattr(storage, '_SUGGESTION_LIMIT', 2)
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    first, second = feed.append(message(1)), feed.append(message(2))
    provider = {'provider': 'glm_api', 'model': 'glm-5'}
    assert feed.save_suggestion('first-owner', first, text='Old suggestion.', provider=provider)
    assert feed.save_suggestion('other-owner', second, text='New suggestion.', provider=provider)
    raw = 'Authorization: Bearer synthetic-suggestion-token\n' + '界' * 4000
    assert feed.save_suggestion('last-owner', second, text=raw, provider=provider)
    item = feed.get('last-owner', second)
    assert item['suggestion']['text'].startswith('[redacted]\n')
    assert len(item['suggestion']['text'].encode('utf-8')) <= 2048
    assert b'synthetic-suggestion-token' not in feed.path.read_bytes()
    assert 'suggestion' not in feed.get('first-owner', first)
    for invalid in (dict(provider, prompt='synthetic raw prompt'), dict(provider, api_key='test-only'),
                    dict(provider, model='token=synthetic'), dict(provider, model=''), {'provider': 'glm_api'}):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            feed.save_suggestion('last-owner', second, text='Check.', provider=invalid)
    feed.append(message(3))
    feed.append(message(4))
    assert feed.save_suggestion('last-owner', second, text='Evicted.', provider=provider) is False
    with closing(sqlite3.connect(feed.path)) as connection:
        assert connection.execute('SELECT COUNT(*) FROM feed_suggestions').fetchone() == (0,)


def checkpoint(source_id, *, seq=8):
    return {'version': 1, 'source_id': source_id, 'host_installation_id': 'installation-1',
            'next_index': 0, 'archive_index': 0, 'journals': [{
                'journal_id': 'journal-1', 'window_id': 'window-1', 'session_id': 'session-1',
                'generation': 'process-1', 'window': '示例窗口', 'cursor': 'opaque-journal-cursor',
                'seq': seq, 'notice': None, 'archive_until': None,
            }]}


def test_checkpoints_reopen_and_overwrite_only_the_exact_source(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    assert feed.load_checkpoint('source-a') is None
    feed.save_checkpoint('source-a', checkpoint('source-a'))
    feed.save_checkpoint('Source-a', checkpoint('Source-a', seq=10))
    reopened = storage.CockpitFeedStore(path)
    assert reopened.load_checkpoint('source-a') == checkpoint('source-a')
    assert reopened.load_checkpoint('Source-a') == checkpoint('Source-a', seq=10)
    updated = checkpoint('source-a', seq=12)
    reopened.save_checkpoint('source-a', updated)
    assert feed.load_checkpoint('source-a') == updated
    assert feed.load_checkpoint('Source-a') == checkpoint('Source-a', seq=10)


def test_checkpoint_capacity_is_bounded_and_an_existing_marked_message_survives_upgrade(tmp_path):
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    message_id = feed.append(message())
    assert feed.mark_read('owner', message_id)
    provider = {'provider': 'gemini_api', 'model': 'gemini-3-flash-preview'}
    assert feed.save_suggestion('owner', message_id, text='Check the result.', provider=provider)
    with closing(sqlite3.connect(feed.path)) as connection, connection:
        connection.execute('DROP TABLE feed_checkpoints')
    reopened = storage.CockpitFeedStore(path)
    assert reopened.get('owner', message_id)['read'] is True
    assert reopened.get('owner', message_id)['suggestion']['provider'] == provider
    for index in range(17):
        source = f'source-{index}'
        reopened.save_checkpoint(source, checkpoint(source))
    assert reopened.load_checkpoint('source-0') is None
    assert reopened.load_checkpoint('source-16') == checkpoint('source-16')
    with closing(sqlite3.connect(reopened.path)) as connection:
        assert connection.execute('SELECT COUNT(*) FROM feed_checkpoints').fetchone() == (16,)


def test_checkpoint_rejects_bad_input_before_writing(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    saved = checkpoint('source-a')
    feed.save_checkpoint('source-a', saved)
    invalid_item = dict(saved['journals'][0], token='synthetic-credential')
    invalid_value = dict(saved['journals'][0], window='Authorization: Bearer synthetic-credential')
    oversized = [dict(saved['journals'][0], journal_id=f'journal-{i}', window='x' * 2048, cursor='y' * 2048)
                 for i in range(128)]
    assert len(canonical_json(dict(saved, journals=oversized))) > 512 * 1024
    for invalid in (checkpoint('source-b'), dict(saved, version=True), dict(saved, next_index={'token': 'synthetic'}),
                    dict(saved, journals=[invalid_item]), dict(saved, journals=[invalid_value]),
                    dict(saved, journals=saved['journals'] * 129), dict(saved, journals=oversized)):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            feed.save_checkpoint('source-a', invalid)
    assert feed.load_checkpoint('source-a') == saved
    assert b'synthetic-credential' not in feed.path.read_bytes()


def test_corrupt_checkpoint_fails_closed_and_can_be_replaced(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    saved = checkpoint('source-a')
    feed.save_checkpoint('source-a', saved)
    for corrupted, valid_hash in ((b'{', False), (b'{', True), (b'x' * (512 * 1024 + 1), True),
                                 (canonical_json(checkpoint('source-b')), True)):
        sha256 = hashlib.sha256(corrupted).hexdigest() if valid_hash else '0' * 64
        with closing(sqlite3.connect(feed.path)) as connection, connection:
            connection.execute('UPDATE feed_checkpoints SET payload=?, sha256=? WHERE source_id=?',
                               (corrupted.decode(), sha256, 'source-a'))
        with pytest.raises(storage.CockpitFeedError, match='invalid_checkpoint'):
            feed.load_checkpoint('source-a')
        feed.save_checkpoint('source-a', saved)
        assert feed.load_checkpoint('source-a') == saved


def test_auto_settings_are_per_owner_durable_and_model_changes_restart_consent(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: 1000.0))
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    disabled = {'enabled': False, 'provider': None, 'model': None, 'enabled_at': None}
    assert feed.auto_settings('owner-a') == disabled
    assert feed.set_auto_settings('owner-a', None) == disabled
    first = feed.set_auto_settings('owner-a', 'deepseek_api', model='deepseek-v4-pro')
    assert first == {'enabled': True, 'provider': 'deepseek_api', 'model': 'deepseek-v4-pro', 'enabled_at': 1000.0}
    assert feed.set_auto_settings('owner-a', 'deepseek_api', model='deepseek-v4-pro') == first
    assert feed.auto_settings('owner-b') == disabled
    changed_model = feed.set_auto_settings('owner-a', 'deepseek_api', model='deepseek-v4-flash')
    assert changed_model['enabled_at'] > first['enabled_at']
    changed_provider = feed.set_auto_settings('owner-a', 'gemini_api', model='gemini-3-flash-preview')
    assert changed_provider['enabled_at'] > changed_model['enabled_at']
    assert feed.set_auto_settings('owner-a', None) == disabled
    reopened = storage.CockpitFeedStore(path)
    assert reopened.auto_settings('owner-a') == disabled
    resumed = reopened.set_auto_settings('owner-a', 'gemini_api', model='gemini-3-flash-preview')
    assert resumed['enabled_at'] > changed_provider['enabled_at']
    assert storage.CockpitFeedStore(path).auto_settings('owner-a') == resumed


def test_auto_pending_and_claim_require_recent_final_receipt_and_active_consent(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: clock[0]))
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    first_record = message(1, timestamp=1500)
    already_received = feed.append(first_record)
    clock[0] = 1001
    selection = feed.set_auto_settings('owner', 'kimi_api', model='kimi-k2.5')
    params = {key: selection[key] for key in ('provider', 'enabled_at')}
    clock[0] = 1002
    assert feed.append(dict(first_record, source_id='mirror')) == already_received
    old_origin = feed.append(message(2, timestamp=1000))
    derived = feed.append(message(3, kind='state', timestamp=1050))
    manual = feed.append(message(4, timestamp=1051))
    offline = feed.append(message(5, source_id='offline-route', timestamp=1052))
    early_received = feed.append(message(6, timestamp=1100))
    assert feed.save_suggestion('owner', manual, text='Already considered.', provider={'provider': 'kimi_api', 'model': 'kimi-k2.5'})
    clock[0] = 1003
    later_received = feed.append(message(7, timestamp=1002))
    assert feed.pending_auto_suggestions('owner', sources=['desktop-origin'], **params) == [early_received, later_received]
    assert feed.pending_auto_suggestions('owner', sources={'desktop-origin'}, limit=1, **params) == [early_received]
    assert feed.pending_auto_suggestions('owner', sources=['offline-route'], **params) == [offline]
    assert feed.pending_auto_suggestions('owner', sources=[], **params) == []
    for excluded in (already_received, old_origin, derived, manual, 'feed-' + '0' * 64):
        assert not feed.claim_auto_suggestion('owner', excluded, **params)
    assert not feed.claim_auto_suggestion('unconfirmed-owner', early_received, **params)
    assert not feed.claim_auto_suggestion('owner', early_received, **dict(params, provider='glm_api'))
    assert feed.claim_auto_suggestion('owner', early_received, **params)
    assert feed.pending_auto_suggestions('owner', sources=['desktop-origin'], **params) == [later_received]
    reopened = storage.CockpitFeedStore(tmp_path / 'feed')
    assert not reopened.claim_auto_suggestion('owner', early_received, **params)
    assert reopened.pending_auto_suggestions('owner', sources=['desktop-origin'], **params) == [later_received]
    reopened.set_auto_settings('owner', 'kimi_api', model='changed-model')
    assert not reopened.claim_auto_suggestion('owner', later_received, **params)
    assert reopened.pending_auto_suggestions('owner', sources=['desktop-origin'], **params) == []


def test_auto_feedback_is_owner_scoped_and_cold_recovery_does_not_requeue(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: clock[0]))
    first = storage.CockpitFeedStore(tmp_path)
    policy = first.set_auto_settings('owner', 'glm_api', model='glm-fixture')
    clock[0] += 1
    identity = first.append(message(timestamp=clock[0]))
    target = {'provider': 'glm_api', 'enabled_at': policy['enabled_at']}
    assert first.claim_auto_suggestion('owner', identity, **target)
    assert first.get('owner', identity)['auto_suggestion'] == 'running'
    assert 'auto_suggestion' not in first.get('viewer', identity)
    reopened = storage.CockpitFeedStore(tmp_path)
    reopened.interrupt_auto_suggestions('owner')
    reopened.finish_auto_suggestion('owner', identity, 'failed')
    assert reopened.get('owner', identity)['auto_suggestion'] == 'interrupted'
    assert not reopened.pending_auto_suggestions('owner', **target, sources=['desktop-origin'])


def test_auto_claim_is_single_writer_and_eviction_releases_the_owner_slot(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(storage, '_MESSAGE_LIMIT', 1)
    monkeypatch.setattr(storage, '_AUTO_OWNER_LIMIT', 1)
    path = tmp_path / 'feed'
    instances = [storage.CockpitFeedStore(path) for _ in range(2)]
    feed = instances[0]
    opt_in = feed.set_auto_settings('owner', 'glm_api')
    params = {key: opt_in[key] for key in ('provider', 'enabled_at')}
    message_id = feed.append(message())
    with ThreadPoolExecutor(max_workers=2) as threads:
        claims = list(threads.map(lambda db: db.claim_auto_suggestion('owner', message_id, **params), instances))
    assert sorted(claims) == [False, True]
    feed.set_auto_settings('owner', None)
    with pytest.raises(storage.CockpitFeedError, match='auto_owner_limit'):
        feed.set_auto_settings('new-owner', 'kimi_api')
    feed.append(message(2))
    active = feed.set_auto_settings('new-owner', 'kimi_api')
    assert active['enabled_at'] > opt_in['enabled_at']
    with closing(sqlite3.connect(feed.path)) as connection:
        assert connection.execute('SELECT COUNT(*) FROM feed_auto_claims').fetchone() == (0,)
        assert connection.execute('SELECT COUNT(*) FROM feed_auto_settings').fetchone() == (1,)


def test_legacy_messages_remain_visible_but_ineligible_for_auto_after_schema_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: 1000.0))
    path = tmp_path / 'feed'
    feed = storage.CockpitFeedStore(path)
    original = message(timestamp=1990)
    message_id = feed.append(original)
    assert feed.mark_read('owner', message_id)
    with closing(sqlite3.connect(feed.path)) as connection, connection:
        connection.execute('ALTER TABLE feed_messages DROP COLUMN received_at')
    reopened = storage.CockpitFeedStore(path)
    opt_in = reopened.set_auto_settings('owner', 'glm_api', model='glm-5')
    params = {key: opt_in[key] for key in ('provider', 'enabled_at')}
    assert reopened.get('owner', message_id)['read'] is True
    assert reopened.append(original) == message_id
    assert reopened.pending_auto_suggestions('owner', sources=['desktop-origin'], **params) == []
    assert not reopened.claim_auto_suggestion('owner', message_id, **params)


def test_auto_inputs_are_bounded_and_refuse_credentials(tmp_path):
    feed = storage.CockpitFeedStore(tmp_path / 'feed')
    unknown = 'feed-' + '0' * 64
    for provider, model in (('sk-fakecredential', None), ('glm_api', 'Bearer synthetic'), (None, 'glm-5'), ('glm_api', 'x' * 129)):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            feed.set_auto_settings('owner', provider, model=model)
    for stamp in (True, -1, float('nan'), float('inf')):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            feed.claim_auto_suggestion('owner', unknown, provider='glm_api', enabled_at=stamp)
    with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
        feed.pending_auto_suggestions('owner', provider='glm_api', enabled_at=1000, sources=['source'] * 17)
    assert b'fakecredential' not in feed.path.read_bytes()


def test_scoped_auto_policy_filters_claims_and_commits_atomically_across_restarts(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: clock[0]))
    path = tmp_path / 'scoped'
    feed = storage.CockpitFeedStore(path)
    owner = 'owner'
    profile = {'provider': 'kimi_api', 'model': 'kimi-k2.5'}
    policy = feed.set_auto_settings(owner, **profile, sources=['third', 'selected'])
    assert policy['sources'] == ['selected', 'third']
    assert feed.set_auto_settings(owner, **profile, sources=['selected', 'third']) == policy
    clock[0] = 1001.0
    selected = feed.append(message(1, source_id='selected'))
    outside = feed.append(message(2, source_id='not-selected'))
    stale = feed.append(message(3, source_id='selected'))

    reopened = storage.CockpitFeedStore(path)
    assert reopened.auto_settings(owner) == policy
    ctrl = {'provider': profile['provider'], 'enabled_at': policy['enabled_at']}
    assert reopened.pending_auto_suggestions(owner, **ctrl, sources=['selected', 'not-selected']) == [selected, stale]
    assert not reopened.claim_auto_suggestion(owner, outside, **ctrl)
    assert not reopened.save_suggestion(owner, selected, text='Unclaimed.', provider=profile, auto_enabled_at=ctrl['enabled_at'])
    assert reopened.claim_auto_suggestion(owner, selected, **ctrl)
    assert reopened.claim_auto_suggestion(owner, stale, **ctrl)
    assert not reopened.save_suggestion(owner, selected, text='Wrong model.', provider={**profile, 'model': 'other-model'},
                                        auto_enabled_at=ctrl['enabled_at'])
    assert reopened.save_suggestion(owner, selected, text='Authorized result.', provider=profile, auto_enabled_at=ctrl['enabled_at'])
    assert not reopened.save_suggestion(owner, selected, text='Do not overwrite.', provider=profile,
                                        auto_enabled_at=ctrl['enabled_at'])
    assert reopened.get(owner, selected)['suggestion']['text'] == 'Authorized result.'

    changed = reopened.set_auto_settings(owner, **profile, sources=['not-selected'])
    assert changed['enabled_at'] > policy['enabled_at']
    assert not reopened.save_suggestion(owner, stale, text='Stale scope.', provider=profile, auto_enabled_at=ctrl['enabled_at'])
    assert 'suggestion' not in reopened.get(owner, stale)
    assert not reopened.claim_auto_suggestion(owner, selected, **ctrl)
    with closing(sqlite3.connect(reopened.path)) as db:
        assert db.execute('SELECT COUNT(*) FROM feed_auto_claims').fetchone() == (2,)


def test_auto_scope_column_migrates_legacy_policy_and_refuses_invalid_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'time', SimpleNamespace(time=lambda: 1000.0))
    path = tmp_path / 'legacy'
    feed = storage.CockpitFeedStore(path)
    prior = feed.set_auto_settings('owner', 'glm_api', model='glm-5')
    with closing(sqlite3.connect(feed.path)) as db, db:
        db.execute('ALTER TABLE feed_auto_settings DROP COLUMN sources')
    reopened = storage.CockpitFeedStore(path)
    assert reopened.auto_settings('owner') == prior and 'sources' not in prior
    for invalid in ([], ['dup', 'dup'], ['has spaces'], 'a', [2], [f'source-{i}' for i in range(17)]):
        with pytest.raises(storage.CockpitFeedError, match='invalid_request'):
            reopened.set_auto_settings('owner', 'glm_api', model='glm-5', sources=invalid)
    assert reopened.auto_settings('owner') == prior
    assert 'sources' not in reopened.set_auto_settings('owner', None)
