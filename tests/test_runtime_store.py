from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import Barrier

import pytest

from supermonoagent.runtime_store import RuntimeStore, RuntimeStoreError


def propose(store, nonce='proposal', *, owner='owner', title='任务'):
    return store.propose(owner, 'bot1', title, 'Review the sample project.', nonce)


def reserve(store, item, nonce='start', *, owner='owner', limit=3, base_commit='1' * 40,
            context_revision=None):
    return store.reserve_worker(owner, item['work_item_id'], nonce, repo=store.path.parent / 'repo',
                                base_commit=base_commit, state_dir=store.path.parent, limit=limit,
                                context_revision=context_revision)


def test_proposal_and_launch_nonces_survive_restart(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    item = propose(store)
    assert item['status'] == 'awaiting_approval'
    assert propose(store) == item
    with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
        propose(store, title='different')

    with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
        reserve(store, item, 'proposal')
    worker, fresh = reserve(store, item)
    assert fresh and worker['status'] == 'starting'
    assert store.get_work_item('owner', item['work_item_id'])['status'] == 'queued'
    assert worker['attempt_id'] and worker['branch']
    worktree = Path(worker['worktree_path'])
    assert not worktree.exists()
    worktree.mkdir(parents=True)
    marker = worktree / 'keep.txt'
    marker.write_text('retained', encoding='utf-8')

    reopened = RuntimeStore(tmp_path / 'runtime')
    assert reopened.find_reserved_worker('owner', 'start', item['work_item_id']) == worker
    reopened.recover_unverifiable()
    recovered, fresh = reserve(reopened, item, base_commit='2' * 40)
    assert not fresh and recovered['status'] == 'unverifiable'
    assert {key: recovered[key] for key in ('worker_id', 'attempt_id', 'branch', 'worktree_path', 'base_commit')} == {
        key: worker[key] for key in ('worker_id', 'attempt_id', 'branch', 'worktree_path', 'base_commit')}
    assert marker.read_text(encoding='utf-8') == 'retained'
    assert reopened.get_work_item('owner', item['work_item_id'])['status'] == 'waiting_user'
    with pytest.raises(RuntimeStoreError, match='worker_exists'):
        reserve(reopened, item, 'different-start')


def test_concurrent_start_intent_serializes_across_store_instances(tmp_path):
    directory = tmp_path / 'runtime'
    first, second = RuntimeStore(directory), RuntimeStore(directory)
    item = propose(first)
    ready = Barrier(2)

    def simultaneous(store):
        ready.wait(timeout=5)
        return reserve(store, item)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(simultaneous, (first, second)))

    assert sorted(fresh for _, fresh in outcomes) == [False, True]
    assert outcomes[0][0] == outcomes[1][0]
    assert len(first.list_workers('owner')) == 1


def test_context_proposal_fails_closed_on_legacy_status_and_requires_revision(tmp_path):
    directory = tmp_path / 'runtime'
    store = RuntimeStore(directory)
    context = {'revision': 'b' * 64, 'soul': 'Review carefully.', 'memory': 'Use the isolated repo.'}
    item = store.propose('owner', 'bot1', 'Context', 'Original task.', 'with-context', load_context=lambda: context)
    legacy = propose(store, 'legacy-proposal')
    assert item['status'] == 'awaiting_approval'
    statuses = {row['work_item_id']: row['status'] for row in store.list_work_items('owner')}
    assert statuses == {item['work_item_id']: 'awaiting_approval', legacy['work_item_id']: 'awaiting_approval'}
    with closing(sqlite3.connect(store.path)) as db, db:
        assert db.execute('SELECT status FROM work_items WHERE work_item_id=?', (item['work_item_id'],)).fetchone() == (
            'awaiting_context_approval',)
        # Model a pending context item produced by an earlier development build.
        db.execute("UPDATE work_items SET status='awaiting_approval' WHERE work_item_id=?", (item['work_item_id'],))
    store = RuntimeStore(directory)
    with closing(sqlite3.connect(store.path)) as db:
        assert dict(db.execute('SELECT work_item_id,status FROM work_items')) == {
            item['work_item_id']: 'awaiting_context_approval', legacy['work_item_id']: 'awaiting_approval',
        }
    assert store.get_work_item('owner', item['work_item_id']) == item
    for revision in (None, 'a' * 64):
        with pytest.raises(RuntimeStoreError, match='context_review_required'):
            reserve(store, item, context_revision=revision)
    assert store.find_reserved_worker('owner', 'start', item['work_item_id']) is None
    worker, fresh = reserve(store, item, context_revision=context['revision'])
    assert fresh and reserve(store, item, context_revision=context['revision']) == (worker, False)
    assert reserve(store, legacy, 'plain-start')[1]


def test_capacity_is_host_wide_and_failed_reservation_can_retry(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    item = propose(store)
    other = propose(store, owner='another')
    worker, _ = reserve(store, item, limit=1)
    with pytest.raises(RuntimeStoreError, match='worker_limit'):
        reserve(store, other, owner='another', limit=1)
    assert store.get_work_item('another', other['work_item_id'])['status'] == 'awaiting_approval'
    assert store.find_reserved_worker('another', 'start', other['work_item_id']) is None

    store.recover_unverifiable()
    with pytest.raises(RuntimeStoreError, match='worker_limit'):
        reserve(store, other, owner='another', limit=1)
    store.update_worker('owner', worker['worker_id'], status='failed')
    assert reserve(store, other, owner='another', limit=1)[1]


def test_failure_recording_intent_rolls_back_worker(tmp_path, monkeypatch):
    store = RuntimeStore(tmp_path / 'runtime')
    item = propose(store)

    def fail_to_record(*_args):
        raise RuntimeStoreError('storage_unavailable')

    with monkeypatch.context() as patch:
        patch.setattr(store, '_remember', fail_to_record)
        with pytest.raises(RuntimeStoreError, match='storage_unavailable'):
            reserve(store, item)

    assert store.list_workers('owner') == []
    assert store.get_work_item('owner', item['work_item_id'])['status'] == 'awaiting_approval'
    assert store.find_reserved_worker('owner', 'start', item['work_item_id']) is None
    assert reserve(store, item)[1]


def test_scope_and_control_nonce_do_not_disclose_or_reapply(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    item = propose(store)
    worker, _ = reserve(store, item)
    worker_id = worker['worker_id']
    store.update_worker('owner', worker_id, status='running')
    for operation in (
        lambda: store.get_work_item('other', item['work_item_id']),
        lambda: store.get_worker('other', worker_id),
        lambda: reserve(store, item, owner='other'),
        lambda: store.update_worker('other', worker_id, status='failed'),
        lambda: store.take_control('other', worker_id, 'handoff', 'user'),
    ):
        with pytest.raises(RuntimeStoreError, match='not_found'):
            operation()
    assert store.list_work_items('other') == []
    assert store.list_workers('other') == []
    assert store.find_reserved_worker('other', 'start', item['work_item_id']) is None

    taken = store.take_control('owner', worker_id, 'handoff', 'user')
    returned = store.take_control('owner', worker_id, 'handback', 'bot')
    assert (taken['controller_owner'], taken['controller_revision']) == ('user', 1)
    assert (returned['controller_owner'], returned['controller_revision']) == ('bot', 2)
    assert store.take_control('owner', worker_id, 'handoff', 'user') == returned
    with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
        store.take_control('owner', worker_id, 'handoff', 'bot')
    with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
        store.find_reserved_worker('owner', 'handoff', item['work_item_id'])


def test_terminal_state_and_target_identity_survive_late_updates(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    item = propose(store)
    worker, _ = reserve(store, item)
    worker_id = worker['worker_id']
    target = {'window_id': 'window1', 'session_id': 'session1', 'journal_id': 'journal1',
              'process_generation': 'generation1'}
    store.update_worker('owner', worker_id, status='completed', target=target, provider_request_sent=True)
    stale = store.update_worker('owner', worker_id, status='running', expected_status='starting')
    assert stale['status'] == 'completed' and stale['target'] == target
    assert store.get_work_item('owner', item['work_item_id'])['status'] == 'completed'
    with pytest.raises(RuntimeStoreError, match='invalid_transition'):
        store.update_worker('owner', worker_id, status='running')
    with pytest.raises(RuntimeStoreError, match='target_conflict'):
        store.update_worker('owner', worker_id, process_generation='generation2')
    assert store.update_worker('owner', worker_id, provider_request_sent=False)['provider_request_sent']
    store.recover_unverifiable()
    assert store.get_worker('owner', worker_id)['status'] == 'completed'


def test_work_item_list_is_bounded_and_does_not_include_task_bodies(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    for index in range(51):
        propose(store, str(index), title=f'Task {index}')
    items = store.list_work_items('owner')
    assert len(items) == 50
    assert items[0]['title'] == 'Task 50'
    assert 'task' not in items[0]
    assert store.get_work_item('owner', items[0]['work_item_id'])['task'] == 'Review the sample project.'


def test_proposal_accepts_full_size_multilingual_form(tmp_path):
    store = RuntimeStore(tmp_path / 'runtime')
    title, task = '测' * 200, '验' * 16000
    item = store.propose('owner', 'bot1', title, task, 'proposal')
    assert (item['title'], item['task']) == (title, task)
