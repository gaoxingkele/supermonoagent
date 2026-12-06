import asyncio
from copy import deepcopy
from threading import Event
import time

import pytest

from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.coordinator_service import CoordinatorService
from supermonoagent.runtime_store import RuntimeStore, RuntimeStoreError
from test_coordinator_contract import EVIDENCE, answer


class FakeProvider:
    def __init__(self):
        self.requests = []
        self.release = Event()
        self.error = None
        self.bad_reference = False

    def capabilities(self):
        return dict(provider='synthetic', model='fixture')

    def analyze(self, request, *, cancel):
        self.requests.append(request)
        if not self.release.wait(3):
            raise AnalysisError('timeout')
        if self.error:
            raise AnalysisError(self.error)
        result = answer(request)
        if self.bad_reference:
            result['items'][0]['evidence_refs'] = ['fabricated']
        return result

    def close(self):
        self.release.set()


class Sources:
    def __init__(self):
        self.evidence = deepcopy(EVIDENCE)
        self.allowed = True

    def current(self, session_id=None):
        if not self.allowed:
            raise AnalysisError('permission_denied')
        return [dict(e) for e in self.evidence if session_id is None or e['session_id'] == session_id]


def test_local_assistant_history_survives_reopen_and_clear_stays_effective(tmp_path, monkeypatch):
    profile = {'provider': 'synthetic', 'model': 'fixture'}
    store = RuntimeStore(tmp_path)
    store.start_analysis_storage()

    def admit(owner, request, question):
        store.analysis_intent(owner, request, {'revision': 1}, request, 'fixture', profile=profile,
                              assistant_question=question)

    admit('owner-a', 'one', 'First question')
    admit('owner-a', 'pending', 'Started before clear')
    admit('owner-b', 'other', 'Another owner')
    admit('owner-a', 'old-app', None)
    stamp = time.time()
    store.finish_analysis('owner-a', 'one', 'ready', stamp, assistant_answer='First answer')
    store.finish_analysis('owner-a', 'old-app', 'ready', stamp, assistant_answer='Recoverable receipt only')
    store.finish_analysis('owner-b', 'other', 'ready', stamp, assistant_answer='Other answer')

    reopened = RuntimeStore(tmp_path)
    reopened.start_analysis_storage()
    assert reopened.assistant_history('owner-a') == [
        {'request_id': 'one', 'question': 'First question', 'answer': 'First answer', **profile}]
    reopened.clear_assistant_history('owner-a')
    reopened.finish_analysis('owner-a', 'pending', 'ready', stamp + 1, assistant_answer='Finished after clear')
    assert reopened.assistant_history('owner-a') == []
    assert len(reopened.assistant_history('owner-b')) == 1
    assert reopened.analysis_status('owner-a', 'one', recover_answer=True)['assistant_answer'] is None
    assert reopened.analysis_status('owner-a', 'old-app', recover_answer=True)['assistant_answer'] == 'Recoverable receipt only'
    monkeypatch.setattr('supermonoagent.runtime_store.time.time', lambda: stamp + 86401)
    assert reopened.assistant_history('owner-b') == []


def test_clear_history_prevents_recovering_a_completed_reply_from_memory(tmp_path):
    async def run():
        provider = FakeProvider()
        provider.release.set()
        store = RuntimeStore(tmp_path)
        service = CoordinatorService(provider, store)
        no_evidence = lambda _: []
        question = {'kind': 'question', 'question': 'Approved question'}
        try:
            revision = service.preview(question, no_evidence)['revision']
            await service.submit('owner', {**question, 'revision': revision, 'nonce': 'original'},
                                 no_evidence, retain_answer=True, assistant_question=question['question'])
            await asyncio.wait_for(service.pending.join(), 4)
            status = await service.status('owner', nonce='original', current=no_evidence, recover_answer=True)
            assert status['status'] == 'ready'
            store.clear_assistant_history('owner')
            status = await service.status('owner', nonce='original', current=no_evidence, recover_answer=True)
            assert status['status'] == 'stale' and status['result'] is None
            assert len(provider.requests) == 1
        finally:
            await service.aclose()
    asyncio.run(run())


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.005)


def prepare(service, sources, nonce='unique', kind='project', **kwargs):
    params = dict(kind=kind, **kwargs)
    return dict(params, nonce=nonce, revision=service.preview(params, sources.current)['revision'])


def test_nonce_sharing_reconnect_revision_and_retention(tmp_path):
    async def run():
        sources, provider = Sources(), FakeProvider()
        store = RuntimeStore(tmp_path)
        service = CoordinatorService(provider, store)
        try:
            params = prepare(service, sources)
            queued = await service.submit('owner', params, sources.current)
            async with asyncio.timeout(5):
                await until(lambda: len(provider.requests) == 1)
                again = await service.submit('owner', dict(params, nonce='second-view'), sources.current)
            assert queued['request_id'] == again['request_id']
            with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
                await service.submit('owner', dict(params, revision=params['revision'] ^ 1), sources.current)
            with pytest.raises(AnalysisError, match='not_found'):
                await service.status('other', queued['request_id'], current=sources.current)
            assert await service.status('other', current=sources.current) is None
            provider.release.set()
            await asyncio.wait_for(service.pending.join(), 5)
            ready = await service.status('owner', current=sources.current, last_ready=True)
            assert ready['status'] == 'ready' and len(ready['result']['items']) == 2
            sources.evidence[0]['revision'] += 1
            replay = await service.submit('owner', params, sources.current)
            assert replay['request_id'] == queued['request_id'] and replay['status'] == 'stale'
            assert replay['result'] is None
            with pytest.raises(AnalysisError, match='preview_stale'):
                await service.submit('owner', dict(params, nonce='another'), sources.current)
        finally:
            await service.aclose()
        restarted = CoordinatorService(FakeProvider(), store)
        try:
            restored = await restarted.submit('owner', dict(params, nonce='second-view'), sources.current)
            assert restored['request_id'] == queued['request_id'] and restored['status'] == 'stale'
            assert not restarted.provider.requests
            with store._connection(write=True) as db:
                db.execute('UPDATE coordinator_requests SET created_at=0')
            assert await restarted.status('owner', current=sources.current) is None
            await restarted.submit('owner', prepare(restarted, sources, nonce='unique'), sources.current)
            with store._connection() as db:
                assert db.execute("SELECT COUNT(*) FROM intents WHERE action='coordinator'").fetchone()[0] == 1
        finally:
            await restarted.aclose()
    asyncio.run(run())


def test_cancel_backpressure_and_interrupted_restart(tmp_path):
    async def run():
        sources, provider = Sources(), FakeProvider()
        store = RuntimeStore(tmp_path)
        service = CoordinatorService(provider, store)
        try:
            params = prepare(service, sources)
            active = await service.submit('owner', params, sources.current)
            await until(lambda: len(provider.requests) == 1)
            queued = []
            for idx in range(service.pending.maxsize):
                body = prepare(service, sources, f'question-{idx}', 'question', question=f'query {idx}')
                queued.append(await service.submit('owner', body, sources.current))
            with pytest.raises(AnalysisError, match='busy'):
                await service.submit('owner', prepare(service, sources, 'window', 'window',
                                    session_id='sid-a'), sources.current)
            cancelled = await service.cancel('owner', active['request_id'], current=sources.current)
            assert cancelled['status'] == 'cancelled'
            assert not provider.release.is_set()
        finally:
            await service.aclose()
        restarted = CoordinatorService(FakeProvider(), store)
        try:
            restored = await restarted.status('owner', queued[0]['request_id'], current=sources.current)
            assert restored['status'] == 'unverifiable'
            assert not restarted.provider.requests
        finally:
            await restarted.aclose()
    asyncio.run(run())


def test_approved_cockpit_answer_is_recoverable_after_restart_without_redispatch(tmp_path):
    async def run():
        store = RuntimeStore(tmp_path)
        provider = FakeProvider()
        provider.release.set()
        scope = Sources()
        scope.evidence = []
        service = CoordinatorService(provider, store)
        try:
            params = prepare(service, scope, nonce='cockpit-recovery', kind='question', question='Keep this approved reply.')
            accepted = await service.submit('cockpit-owner', params, scope.current, retain_answer=True)
            await asyncio.wait_for(service.pending.join(), 5)
            first = await service.status('cockpit-owner', nonce=params['nonce'], current=scope.current)
            assert first['status'] == 'ready' and len(provider.requests) == 1
        finally:
            await service.aclose()

        restarted = CoordinatorService(FakeProvider(), RuntimeStore(tmp_path))
        try:
            assert b'Keep this approved reply.' not in store.path.read_bytes()
            answer = await restarted.status('cockpit-owner', nonce=params['nonce'], current=scope.current, recover_answer=True)
            assert answer['request_id'] == accepted['request_id'] and answer['status'] == 'ready'
            assert answer['result'] == {'summary': first['result']['summary']}
            assert (await restarted.status('cockpit-owner', nonce=params['nonce'], current=scope.current))['status'] == 'stale'
            assert await restarted.status('different-owner', nonce=params['nonce'], current=scope.current, recover_answer=True) is None
            replay = await restarted.submit('cockpit-owner', params, scope.current, retain_answer=True)
            assert replay == answer and not restarted.provider.requests
            with store._connection(write=True) as db:
                db.execute('UPDATE coordinator_requests SET finished_at=1')
            expired = await restarted.status('cockpit-owner', nonce=params['nonce'], current=scope.current, recover_answer=True)
            assert expired['status'] == 'stale' and 'result' not in expired
        finally:
            await restarted.aclose()

    asyncio.run(run())


def test_disconnected_submit_keeps_original_durable_receipt(tmp_path, monkeypatch):
    async def run():
        sources, provider = Sources(), FakeProvider()
        store = RuntimeStore(tmp_path)
        service = CoordinatorService(provider, store)
        admitted, release = Event(), Event()
        register = store.analysis_intent

        def slow_register(*args, **kwargs):
            admitted.set()
            assert release.wait(5)
            return register(*args, **kwargs)

        monkeypatch.setattr(store, 'analysis_intent', slow_register)
        try:
            params = prepare(service, sources, nonce='lost-ack')
            socket = asyncio.create_task(service.submit('owner', params, sources.current))
            await until(admitted.is_set)
            socket.cancel()
            with pytest.raises(asyncio.CancelledError):
                await socket
            assert await service.status('owner', current=sources.current, nonce='lost-ack') is None
            release.set()
            await until(lambda: provider.requests)
            result = await service.status('owner', current=sources.current, nonce='lost-ack')
            assert result['status'] == 'running'
            provider.release.set()
            await service.pending.join()
            recovered = await service.submit('owner', params, sources.current)
            assert recovered['request_id'] == result['request_id'] and recovered['status'] == 'ready'
            assert len(provider.requests) == 1
        finally:
            release.set()
            await service.aclose()
    asyncio.run(run())


def test_watchdog_times_out_uncancellable_provider_without_second_flight(tmp_path):
    async def run():
        sources, provider = Sources(), FakeProvider()
        service = CoordinatorService(provider, RuntimeStore(tmp_path), timeout=.5)
        try:
            first = await service.submit('owner', prepare(service, sources), sources.current)
            await until(lambda: provider.requests)
            prepared = prepare(service, sources, 'next', 'question', question='Second request')
            second = await service.submit('owner', prepared, sources.current)
            await until(lambda: service.records[('owner', second['request_id'])].status == 'failed')
            timed_out = await service.status('owner', first['request_id'], current=sources.current)
            assert timed_out['status'] == 'failed' and timed_out['error'] == 'timeout'
            assert service.blocked and len(provider.requests) == 1
            with pytest.raises(AnalysisError, match='provider_unavailable'):
                await service.submit('owner', dict(prepared, nonce='third'), sources.current)
            provider.release.set()
            await asyncio.wait_for(service.pending.join(), 5)
            assert not service.blocked and len(provider.requests) == 1
            third = await service.submit('owner', dict(prepared, nonce='third'), sources.current)
            await asyncio.wait_for(service.pending.join(), 5)
            record = await service.status('owner', third['request_id'], current=sources.current)
            assert record['status'] == 'ready' and len(provider.requests) == 2
        finally:
            await service.aclose()
    asyncio.run(run())


@pytest.mark.parametrize('fault,expected', [
    ('change', 'stale'), ('revoked', 'stale'), ('limit', 'failed'), ('invalid', 'failed'),
])
def test_late_reply_failure_never_updates_scope(tmp_path, fault, expected):
    async def run():
        sources, provider = Sources(), FakeProvider()
        service = CoordinatorService(provider, RuntimeStore(tmp_path))
        try:
            body = prepare(service, sources)
            queued = await service.submit('owner', body, sources.current)
            await until(lambda: len(provider.requests) == 1)
            if fault == 'change':
                sources.evidence.clear()
            if fault == 'revoked':
                sources.allowed = False
            provider.error = 'rate_limited' if fault == 'limit' else None
            provider.bad_reference = fault == 'invalid'
            provider.release.set()
            await asyncio.wait_for(service.pending.join(), 5)
            if not sources.allowed:
                with pytest.raises(AnalysisError, match='permission_denied'):
                    await service.status('owner', current=sources.current)
                sources.allowed = True
            status = await service.status('owner', queued['request_id'], current=sources.current)
            assert status['status'] == expected and status['result'] is None
            assert len(provider.requests) == 1
        finally:
            await service.aclose()
    asyncio.run(run())


def test_analysis_intent_prunes_oldest_completed_records_at_2048_cap(tmp_path):
    store = RuntimeStore(tmp_path)
    store.start_analysis_storage()
    now = time.time()
    # Populate 2048 completed records (2047 auto-summaries + 1 manual Q&A) directly to hit the cap.
    with store._connection(write=True) as db:
        for i in range(2048):
            rid = f'req{i:04d}'
            q = 'manual question' if i == 0 else None
            a = 'manual answer' if i == 0 else 'auto summary'
            db.execute(
                '''INSERT INTO coordinator_requests
                   (owner, request_id, revision, status, epoch, created_at, finished_at, provider, model, assistant_answer, assistant_question)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                ('owner', rid, 1, 'ready', 'ep1', now - 3000 + i, now - 2999 + i, 'glm_api', 'glm-5.3', a, q),
            )
            db.execute(
                '''INSERT INTO intents (owner, nonce, action, payload_digest, record_id)
                   VALUES (?,?,?,?,?)''',
                ('owner', f'nonce-{i:04d}', 'coordinator', f'sum-{i:04d}', rid),
            )
    # Next analysis_intent should FIFO-prune oldest completed auto-summaries instead of failing with analysis_limit.
    prev = store.analysis_intent('owner', 'nonce-new', {'revision': 2}, 'req-new', 'ep1',
                                 profile={'provider': 'glm_api', 'model': 'glm-5.3'})
    assert prev is None
    with store._connection() as db:
        total = db.execute("SELECT COUNT(*) FROM intents WHERE action='coordinator'").fetchone()[0]
        kept_manual = db.execute("SELECT 1 FROM coordinator_requests WHERE request_id='req0000'").fetchone()
        evicted_auto = db.execute("SELECT 1 FROM coordinator_requests WHERE request_id='req0001'").fetchone()
    assert total == 1537
    assert kept_manual is not None
    assert evicted_auto is None
