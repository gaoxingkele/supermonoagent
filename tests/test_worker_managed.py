"""Worker startup, durable submission, and physical controller handoff."""
import asyncio

import pytest

from supermonoagent.conversation_contract import JournalError
from supermonoagent.runtime_state import TARGET
from test_managed_conversation import Fixture


WORKER = dict(worker_id='worker-1', bot_id='bot-1', work_item_id='item-1', attempt_id='attempt-1',
              worktree_path='D:/synthetic-worktree', controller_owner='bot')
BOT = dict(bot_id='bot-1', provider='codex', sandbox_policy='workspace-write')


async def launch(fixture, on_status, *, bot=BOT):
    return await fixture.service.create_worker('owner', 'token', 'room', 'group', WORKER, bot,
        'Approved worker task', authorize=lambda: True, on_status=on_status)


def worker_fixture(path):
    fixture = Fixture(path)
    fixture.hub.windows.clear()
    fixture.hub.sessions.clear()
    fixture.hub._catalog = lambda: None
    return fixture


def test_worker_has_one_managed_target_and_tracks_durable_completion(tmp_path):
    async def run():
        fixture = worker_fixture(tmp_path)
        reports = []
        started = asyncio.Event()
        waiting = asyncio.Event()
        completed = asyncio.Event()

        async def notify(status, **fields):
            reports.append((status, fields))
            if status == 'starting':
                session = fixture.hub.sessions[fields['target']['session_id']]
                assert session.worker == {key: WORKER[key] for key in
                    ('worker_id', 'bot_id', 'work_item_id', 'controller_owner')}
                assert fixture.drivers[0].state == 'starting'
            elif status == 'running' and fields.get('provider_request_sent'):
                started.set()
            elif status == 'waiting_user':
                waiting.set()
            elif status == 'completed':
                completed.set()

        try:
            target = fixture.target = await launch(fixture, notify)
            assert set(target) == set(TARGET)
            assert list(fixture.hub.sessions) == [target['session_id']]
            assert await launch(fixture, notify) == target
            with pytest.raises(JournalError, match='worker_requires_takeover'):
                await fixture.submit()
            await asyncio.wait_for(started.wait(), 3)
            assert len(fixture.drivers) == 1
            initial = fixture.drivers[0].sent[0]
            assert initial['text'] == 'Approved worker task'
            fixture.service.set_worker_controller(target, 'user')
            await fixture.settle(initial)
            await asyncio.wait_for(waiting.wait(), 3)
            assert not fixture.drivers[0].closed
            status = await fixture.call('managed_status', target)
            assert status['last_outcome']['outcome'] == 'completed'
            fixture.service.set_worker_controller(target, 'bot')
            await asyncio.wait_for(completed.wait(), 3)
            assert reports[0] == ('starting', {'target': target})
            assert reports[-1] == ('completed', {'provider_request_sent': True})
            assert sum(status == 'starting' for status, _ in reports) == 1
            assert len(fixture.drivers[0].sent) == 1
            async with asyncio.timeout(3):
                while not fixture.drivers[0].closed:
                    await asyncio.sleep(.001)
        finally:
            await fixture.finish()

    asyncio.run(run())


def test_takeover_fences_waiting_physical_write_even_after_relinquish(tmp_path):
    async def run():
        fixture = worker_fixture(tmp_path)
        original_factory = fixture.service.driver_factory

        def factory(*args, **kwargs):
            driver = original_factory(*args, **kwargs)
            driver.release.clear()
            return driver

        fixture.service.driver_factory = factory
        waiting = asyncio.Event()

        def notify(status, **fields):
            if status == 'waiting_user':
                waiting.set()

        try:
            target = fixture.target = await launch(fixture, notify)
            driver = fixture.drivers[0]
            await asyncio.wait_for(driver.entered.wait(), 3)
            for action, params in [('close_managed', {}), ('interrupt_managed', {'submission_id': 'stale'}),
                                   ('respond_managed_permission', {'submission_id': 'stale',
                                    'permission_request_id': 'stale', 'decision': 'allow_once'})]:
                with pytest.raises(JournalError, match='worker_requires_takeover'):
                    await fixture.call(action, dict(target, nonce='attempt', **params))
            with pytest.raises(JournalError, match='stale_target'):
                fixture.service.set_worker_controller(dict(target, process_generation='stale'), 'user')
            fixture.service.set_worker_controller(target, 'user')
            fixture.service.set_worker_controller(target, 'bot')
            driver.release.set()
            await asyncio.wait_for(waiting.wait(), 3)
            await fixture.idle()
            assert driver.sent == []
            assert await launch(fixture, notify) == target
            fixture.service.set_worker_controller(target, 'user')
            await fixture.submit()
            await fixture.started()
            assert len(driver.sent) == 1 and driver.sent[0]['text'] != 'Approved worker task'
        finally:
            await fixture.finish()

    asyncio.run(run())


def test_worker_fails_closed_for_provider_without_verified_scope(tmp_path):
    async def run():
        fixture = worker_fixture(tmp_path)
        try:
            with pytest.raises(JournalError, match='worker_policy_unsupported'):
                await launch(fixture, lambda *a, **kw: None, bot=dict(BOT, provider='claude'))
            assert not fixture.hub.sessions and not fixture.drivers
        finally:
            await fixture.finish()

    asyncio.run(run())
