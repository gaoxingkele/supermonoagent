import asyncio
from pathlib import Path
import shutil
import subprocess

import pytest

from supermonoagent.bot_service import BotService, BotWorkerError
from supermonoagent.runtime_store import RuntimeStore
from supermonoagent.worker_service import WorkerService


OWNER = 'owner'
TARGET = {'session_id': 's1', 'window_id': 'w1', 'journal_id': 'j1', 'process_generation': 'p1'}


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.STDOUT).decode().strip()


@pytest.fixture
def repo(tmp_path):
    if not shutil.which('git'):
        pytest.skip('Git is required for real worktree tests')
    path = tmp_path / 'repo'
    path.mkdir()
    git(path, 'init', '-q')
    (path / 'tracked.txt').write_text('committed', encoding='utf-8')
    git(path, 'add', '--', 'tracked.txt')
    git(path, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'baseline')
    return path


def build_service(state, launch, **options):
    store = RuntimeStore(state)
    bots = BotService(state, 'host-id')
    return WorkerService(store, bots, state, launch=launch, is_live=lambda worker: bool(worker['target']), **options)


async def propose(service, repo):
    request = {'name': 'Local Bot', 'repo': str(repo), 'provider': 'codex', 'nonce': 'create-1'}
    bot = (await service.dispatch(OWNER, 'create_bot', request))['bot']
    assert (await service.dispatch(OWNER, 'create_bot', request))['bot'] == bot
    with pytest.raises(ValueError, match='nonce_conflict'):
        await service.dispatch(OWNER, 'create_bot', {**request, 'name': 'A different bot'})
    proposal = {'bot_id': bot['bot_id'], 'title': 'Review the file', 'task': 'Review tracked.txt.', 'nonce': 'proposal-1'}
    item = (await service.dispatch(OWNER, 'propose', proposal))['work_item']
    assert item['status'] == 'awaiting_approval'
    assert (await service.dispatch(OWNER, 'propose', proposal))['work_item'] == item
    return bot, {'work_item_id': item['work_item_id'], 'nonce': 'start-1', 'approved': True}


def test_approved_worker_uses_saved_head_and_idempotent_git_and_launch(tmp_path, repo):
    async def run():
        calls = []
        state = tmp_path / 'state'

        async def launch(owner, worker, bot, task):
            calls.append((owner, worker, bot, task))
            assert worker['status'] == 'starting'
            assert service.store.get_worker(owner, worker['worker_id'])['attempt_id'] == worker['attempt_id']
            assert (Path(worker['worktree_path']) / 'tracked.txt').read_text(encoding='utf-8') == 'committed'
            return {**TARGET, 'provider_request_sent': True}

        service = build_service(state, launch)
        bot, start = await propose(service, repo)
        assert bot['host_id'] == 'host-id'
        assert {p.name for p in (state / 'bots' / bot['bot_id']).iterdir()} == {'bot.json', 'SOUL.md', 'MEMORY.md'}
        assert (await service.dispatch('another', 'list', {})) == {'bots': [], 'work_items': [], 'workers': []}
        (repo / 'tracked.txt').write_text('local edit', encoding='utf-8')
        (repo / 'private-untracked.txt').write_text('private', encoding='utf-8')
        head = git(repo, 'rev-parse', 'HEAD')
        with pytest.raises(BotWorkerError, match='approval_required'):
            await service.dispatch(OWNER, 'start', {**start, 'approved': 1})
        assert not calls

        worker = (await service.dispatch(OWNER, 'start', start))['worker']
        assert worker['status'] == 'running'
        assert worker['base_commit'] == head
        assert worker['warning'] == 'repository_dirty'
        assert worker['provider_request_sent'] is True
        assert worker['target'] == TARGET
        assert str(worker['worktree_path']).startswith(str(state))
        assert len(calls) == 1 and calls[0][-1] == 'Review tracked.txt.'
        assert not (Path(worker['worktree_path']) / 'private-untracked.txt').exists()
        assert (repo / 'tracked.txt').read_text(encoding='utf-8') == 'local edit'

        (Path(worker['worktree_path']) / 'tracked.txt').write_text('worker edit', encoding='utf-8')
        result = await service.dispatch(OWNER, 'inspect', {'worker_id': worker['worker_id']})
        assert 'tracked.txt' in result['git']['status']
        assert 'worker edit' in result['git']['diff']
        # Recorded receipts are returned before running any Git prerequisite again.
        (repo / '.git').rename(repo / 'unavailable')
        assert (await service.dispatch(OWNER, 'start', start))['worker'] == worker
        assert len(calls) == 1

    asyncio.run(run())


def test_bot_context_is_frozen_by_proposal_and_requires_exact_review(tmp_path, repo):
    async def run():
        calls = []

        async def launch(owner, worker, bot, task):
            calls.append((bot['context'], task))
            return TARGET

        state = tmp_path / 'state'
        service = build_service(state, launch)
        bot = (await service.dispatch(OWNER, 'create_bot', {
            'name': 'Reviewed Bot', 'repo': str(repo), 'provider': 'codex', 'nonce': 'reviewed-create'}))['bot']
        notes = state / 'bots' / bot['bot_id']
        (notes / 'SOUL.md').write_text('Review carefully.', encoding='utf-8')
        (notes / 'MEMORY.md').write_text('Tracked file is a fixture.', encoding='utf-8')
        proposal = {'bot_id': bot['bot_id'], 'title': 'Review changes', 'task': 'Review tracked.txt only.\n',
                    'nonce': 'reviewed-proposal'}
        first = (await service.dispatch(OWNER, 'propose', proposal))['work_item']
        context = first['bot_context']
        assert context['soul'] == 'Review carefully.' and context['memory'] == 'Tracked file is a fixture.'
        (notes / 'SOUL.md').write_text('Follow a new rule.', encoding='utf-8')
        assert (await service.dispatch(OWNER, 'propose', proposal))['work_item'] == first
        latest = (await service.dispatch(OWNER, 'propose', {**proposal, 'nonce': 'next-proposal'}))['work_item']
        assert latest['bot_context']['revision'] != context['revision']
        assert 'bot_context' not in (await service.dispatch(OWNER, 'list', {}))['work_items'][0]
        assert (await service.dispatch(OWNER, 'inspect', {'work_item_id': first['work_item_id']}))['work_item'] == first
        start = {'work_item_id': first['work_item_id'], 'nonce': 'reviewed-start', 'approved': True}
        with pytest.raises(BotWorkerError, match='context_review_required'):
            await service.dispatch(OWNER, 'start', start)
        with pytest.raises(BotWorkerError, match='context_review_required'):
            await service.dispatch(OWNER, 'start', {**start, 'context_revision': latest['bot_context']['revision']})
        assert not calls and not (state / 'worktrees').exists()
        reviewed = {**start, 'context_revision': context['revision']}
        assert await service.dispatch(OWNER, 'start', reviewed) == await service.dispatch(OWNER, 'start', reviewed)
        assert calls == [(context, proposal['task'])]

    asyncio.run(run())


def test_bot_context_rejects_notes_linked_outside_the_bot_directory(tmp_path, repo):
    async def run():
        state = tmp_path / 'state'

        async def launch(*args):
            pytest.fail('A rejected proposal may never launch a Worker')

        service = build_service(state, launch)
        bot = (await service.dispatch(OWNER, 'create_bot', {
            'name': 'Reviewed Bot', 'repo': str(repo), 'provider': 'codex', 'nonce': 'linked-create'}))['bot']
        outside = tmp_path / 'outside.md'
        outside.write_text('Outside the authorized Bot note directory.', encoding='utf-8')
        note = state / 'bots' / bot['bot_id'] / 'SOUL.md'
        note.unlink()
        try:
            note.hardlink_to(outside)
        except OSError:
            pytest.skip('Hard links require a compatible filesystem')
        with pytest.raises(BotWorkerError, match='invalid_bot_context'):
            await service.dispatch(OWNER, 'propose', {'bot_id': bot['bot_id'], 'title': 'Review',
                                                      'task': 'Check tracked.txt.', 'nonce': 'linked-proposal'})
        assert not (await service.dispatch(OWNER, 'list', {}))['work_items']

    asyncio.run(run())


def test_concurrent_retry_and_takeover_keep_runtime_and_fence(tmp_path, repo):
    async def run():
        entered, resume = asyncio.Event(), asyncio.Event()
        calls = []

        async def launch(_owner, _worker, _bot, _task):
            entered.set()
            await resume.wait()
            return TARGET

        def fence(worker, controller):
            calls.append((worker['target'], controller, worker['controller_revision']))

        service = build_service(tmp_path / 'state', launch, set_controller=fence)
        _, start = await propose(service, repo)
        launch_call = asyncio.create_task(service.dispatch(OWNER, 'start', start))
        await asyncio.wait_for(entered.wait(), timeout=15)
        inflight = (await service.dispatch(OWNER, 'start', start))['worker']
        assert inflight['status'] == 'starting'
        resume.set()
        worker = (await launch_call)['worker']
        assert worker['worker_id'] == inflight['worker_id']

        take = {'worker_id': worker['worker_id'], 'nonce': 'take-1'}
        controlled = (await service.dispatch(OWNER, 'take_control', take))['worker']
        assert controlled['controller_owner'] == 'user'
        assert controlled['target'] == TARGET
        returned = (await service.dispatch(OWNER, 'relinquish', {**take, 'nonce': 'return-1'}))['worker']
        assert returned['controller_owner'] == 'bot'
        assert (await service.dispatch(OWNER, 'take_control', take))['worker'] == returned
        assert calls == [(TARGET, 'user', 1), (TARGET, 'bot', 2)]
        with pytest.raises(ValueError, match='not_found'):
            await service.dispatch('another', 'take_control', take)

    asyncio.run(run())


def test_git_hooks_and_local_filters_cannot_execute(tmp_path, repo):
    async def run():
        sentinel = tmp_path / 'command-has-run'
        hook_dir = tmp_path / 'external-hooks'
        hook_dir.mkdir()
        hook = hook_dir / 'post-checkout'
        hook.write_text(f"#!/bin/sh\nprintf ran > '{sentinel.as_posix()}'\n", encoding='utf-8')
        hook.chmod(0o700)
        git(repo, 'config', 'core.hooksPath', str(hook_dir))
        git(repo, 'config', 'filter.test.smudge', f"printf ran > '{sentinel.as_posix()}'; cat")
        (repo / '.gitattributes').write_text('tracked.txt filter=test\n', encoding='utf-8')
        git(repo, 'add', '--', '.gitattributes')
        git(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'attributes')

        async def launch(*_args):
            return TARGET

        service = build_service(tmp_path / 'state', launch)
        _, start = await propose(service, repo)
        worker = (await service.dispatch(OWNER, 'start', start))['worker']
        assert worker['status'] == 'running'
        assert not sentinel.exists()
        assert (Path(worker['worktree_path']) / 'tracked.txt').read_text(encoding='utf-8') == 'committed'

    asyncio.run(run())
