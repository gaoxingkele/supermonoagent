"""A single-flight analysis queue whose results never control live sessions."""
import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Event
import time
from typing import NamedTuple
from uuid import uuid4

from .assistant_provider import AnalysisError
from .coordinator_contract import ERRORS, checked_input, identifier, request_fields, validate_result
from .runtime_store import RuntimeStoreError


QUEUE_LIMIT = 4
RECORD_LIMIT = 32
MAX_AGE = 7 * 86400


@dataclass
class _Request:
    owner: str
    request_id: str
    model_input: dict
    prepared: tuple
    current: object = field(repr=False)
    retain_answer: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    status: str = 'queued'
    result: dict | None = None
    error: str | None = None
    cancel: Event = field(default_factory=Event)
    finish_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    @property
    def revision(self):
        return self.model_input['scope_revision']


class _Prepared(NamedTuple):
    kind: str
    session_id: str | None
    question: str
    provider: str


class CoordinatorService:
    def __init__(self, provider, store, *, alternatives=(), enabled=lambda: True, timeout=35.0):
        self.provider, self.store, self.enabled = provider, store, enabled
        self.profile = provider.capabilities()
        self._providers = {}
        self._profiles = {}
        for adapter in (provider, *alternatives):
            profile = adapter.capabilities()
            identity = identifier(profile['provider'])
            if identity in self._providers:
                raise AnalysisError('invalid_config')
            self._providers[identity], self._profiles[identity] = adapter, profile
        if self.profiles:
            self.profile = self.profiles[0]
        self.epoch = uuid4().hex
        self.records = OrderedDict()
        self.pending = asyncio.Queue(maxsize=QUEUE_LIMIT)
        self.worker = None
        self.closed = False
        self.timeout = timeout
        self.blocked = False
        self.submit_lock = asyncio.Lock()
        self.admissions = set()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sma-coordinator')
        self.store.start_analysis_storage()

    @property
    def profiles(self):
        return [profile for profile in self._profiles.values() if not profile.get('question_only')]

    @property
    def question_profiles(self):
        return list(self._profiles.values())

    def _prepare(self, params, *, allow_question_only=False):
        identity = identifier(params.get('provider', self.profile['provider']))
        profile = self._profiles.get(identity)
        if profile is None or profile.get('question_only') and (
                not allow_question_only or params.get('kind') != 'question'):
            raise AnalysisError('provider_unavailable')
        return _Prepared(*request_fields(params), identity)

    def preview(self, params, current, *, allow_question_only=False):
        prepared = self._prepare(params, allow_question_only=allow_question_only)
        model_input = self._snapshot(prepared, current)
        return {'revision': model_input['scope_revision'], 'input': model_input,
                'provider': self._profiles[prepared.provider]}

    def _snapshot(self, prepared, current):
        if self.closed or not self.enabled():
            raise AnalysisError('provider_closed')
        kind, session_id, question, provider = prepared
        evidence = current(session_id)
        if kind == 'window' and not evidence:
            raise AnalysisError('not_found')
        if kind == 'test':
            evidence = []
            question = 'Return a short structured answer for this synthetic connectivity test.'
        profile = self._profiles[provider]
        return checked_input(kind, question, evidence, [self.epoch, provider, profile['model']])

    def _valid(self, record):
        try:
            return record.revision == self._snapshot(record.prepared, record.current)['scope_revision']
        except AnalysisError:
            return False

    def _public(self, record, *, current=None):
        status = record.status
        result = record.result
        if status in ('queued', 'running', 'ready') and (
                not self._valid(record) or current is not None and
                record.revision != self._snapshot(record.prepared, current)['scope_revision']):
            status, result = 'stale', None
        return dict(request_id=record.request_id, revision=record.revision, status=status,
                    result=result, error=record.error, created_at=record.created_at,
                    finished_at=record.finished_at, provider=self._profiles[record.prepared.provider])

    def _prune(self):
        now = time.time()
        for key, record in list(self.records.items()):
            if record.finished_at is not None and now - record.finished_at > MAX_AGE:
                del self.records[key]
        if len(self.records) >= RECORD_LIMIT:
            for key, record in self.records.items():
                if record.finished_at is not None:
                    del self.records[key]
                    break

    async def submit(self, owner, params, current, *, retain_answer=False, assistant_question=None):
        prepared = self._prepare(params, allow_question_only=retain_answer)
        if retain_answer and prepared.kind != 'question':
            raise AnalysisError('invalid_input')
        if assistant_question is not None and not retain_answer:
            raise AnalysisError('invalid_input')
        nonce = identifier(params.get('nonce'))
        revision = params.get('revision')
        if type(revision) is not int or not 0 <= revision < 2**48:
            raise AnalysisError('invalid_input')
        if self.closed or len(self.admissions) >= QUEUE_LIMIT * 2:
            raise AnalysisError('busy')
        job = asyncio.create_task(self._admit(
            owner, prepared, nonce, revision, current, explicit_provider='provider' in params,
            retain_answer=retain_answer, assistant_question=assistant_question))
        self.admissions.add(job)

        def release(task):
            self.admissions.discard(task)
            if not task.cancelled():
                task.exception()

        job.add_done_callback(release)
        # A lost socket may lose its reply after approval. Admission still
        # completes, and a following viewer can resolve the exact intent.
        return await asyncio.shield(job)

    async def _admit(self, owner, prepared, nonce, revision, current, *, explicit_provider, retain_answer, assistant_question):
        async with self.submit_lock:
            if self.closed or not self.enabled():
                raise AnalysisError('provider_closed')
            self._prune()
            current(None)
            fingerprint = dict(revision=revision, kind=prepared.kind, session_id=prepared.session_id,
                               question=prepared.question)
            if explicit_provider:
                fingerprint['provider'] = prepared.provider
            if assistant_question is not None:
                fingerprint['assistant_question'] = assistant_question
            # Replay is checked first even if the source changed after the original ACK.
            original = await asyncio.to_thread(self.store.analysis_replay, owner, nonce, fingerprint)
            if original:
                return await self.status(owner, original, current=current, recover_answer=retain_answer)
            if self.blocked:
                raise AnalysisError('provider_unavailable')
            model_input = self._snapshot(prepared, current)
            if revision != model_input['scope_revision']:
                raise AnalysisError('preview_stale')
            shared = next((record for record in self.records.values()
                           if record.owner == owner and record.model_input == model_input
                           and record.retain_answer == retain_answer
                           and record.status in ('queued', 'running')), None) if assistant_question is None else None
            if shared is None and self.pending.full():
                raise AnalysisError('busy')
            record = _Request(owner, uuid4().hex, model_input, prepared, current, retain_answer=retain_answer)
            original = await asyncio.to_thread(self.store.analysis_intent, owner, nonce, fingerprint,
                                               record.request_id, self.epoch,
                                               profile=self._profiles[prepared.provider],
                                               reuse=shared.request_id if shared else None,
                                               assistant_question=assistant_question)
            if original:
                return await self.status(owner, original, current=current, recover_answer=retain_answer)
            if self.closed:
                raise AnalysisError('provider_closed')
            self.records[(owner, record.request_id)] = record
            if self.blocked:
                await self._finish(record, 'failed', error='provider_unavailable')
                return self._public(record)
            self.pending.put_nowait(record)
            if self.worker is None:
                self.worker = asyncio.create_task(self._run())
            return self._public(record)

    async def status(self, owner, request_id=None, *, current, last_ready=False, nonce=None, recover_answer=False):
        if self.closed or not self.enabled():
            raise AnalysisError('provider_closed')
        current(None)
        if nonce is not None:
            request_id = await asyncio.to_thread(self.store.analysis_for_nonce, owner, identifier(nonce))
            current(None)
            if request_id is None:
                return None
        if request_id is not None:
            identifier(request_id)
        cutoff = time.time() - MAX_AGE
        for (scope, key), record in reversed(self.records.items()):
            if scope == owner and (request_id is None or key == request_id) and (
                    not last_ready or record.status == 'ready') and record.created_at >= cutoff:
                result = self._public(record, current=current)
                if recover_answer and record.retain_answer and result['status'] == 'ready':
                    stored = await asyncio.to_thread(self.store.analysis_status, owner, key, recover_answer=True)
                    current(None)
                    if stored is None or stored['assistant_answer'] is None:
                        return {**result, 'status': 'stale', 'result': None}
                return result
        if last_ready:
            return None
        stored = await asyncio.to_thread(self.store.analysis_status, owner, request_id, recover_answer=recover_answer)
        current(None)
        if stored is None:
            if request_id is not None:
                raise AnalysisError('not_found')
            return None
        epoch = stored.pop('epoch')
        provider, model = stored.pop('provider'), stored.pop('model')
        answer = stored.pop('assistant_answer', None)
        if stored['status'] == 'queued':
            stored['status'] = 'unverifiable' if epoch != self.epoch else 'stale'
        elif stored['status'] == 'ready':
            if recover_answer and answer is not None:
                stored['result'] = {'summary': answer}
            else:
                stored['status'] = 'stale'
        return {**stored, 'provider': {'provider': provider, 'model': model} if provider else None}

    async def cancel(self, owner, request_id, *, current):
        status = await self.status(owner, identifier(request_id), current=current)
        record = self.records.get((owner, request_id))
        if record and record.status in ('queued', 'running'):
            record.cancel.set()
            await self._finish(record, 'cancelled')
            return self._public(record)
        return status

    async def _finish(self, record, status, *, result=None, error=None):
        async with record.finish_lock:
            if record.finished_at is not None:
                return
            finished_at = time.time()
            answer = result['summary'] if status == 'ready' and record.retain_answer else None
            try:
                await asyncio.to_thread(self.store.finish_analysis, record.owner, record.request_id,
                                        status, finished_at, assistant_answer=answer)
            except RuntimeStoreError:
                # The surviving durable intent prevents retries after an uncertain write.
                status, result, error = 'unverifiable', None, 'storage_unavailable'
            record.status, record.result, record.error = status, result, error
            record.finished_at = finished_at

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            record = await self.pending.get()
            try:
                if record.cancel.is_set():
                    continue
                if not self._valid(record):
                    await self._finish(record, 'stale')
                    continue
                record.status = 'running'
                work = loop.run_in_executor(self.executor, self._analyze, record)
                work.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
                try:
                    result = await asyncio.wait_for(asyncio.shield(work), self.timeout)
                except TimeoutError:
                    self.blocked = True
                    if not record.cancel.is_set():
                        record.cancel.set()
                        await self._finish(record, 'failed', error='timeout')
                    for waiting in list(self.records.values()):
                        if waiting.status == 'queued' and not waiting.cancel.is_set():
                            waiting.cancel.set()
                            await self._finish(waiting, 'failed', error='provider_unavailable')
                    # A stalled DNS/transport call may still be running. Keep
                    # its slot until it drains instead of starting more work.
                    try:
                        await asyncio.shield(work)
                    except Exception:
                        pass
                    finally:
                        self.blocked = False
                    continue
                except AnalysisError as exc:
                    error = exc.code if exc.code in ERRORS else 'invalid_response'
                except Exception:
                    error = 'provider_unavailable'
                else:
                    error = None
                if record.cancel.is_set():
                    continue
                if not self._valid(record):
                    await self._finish(record, 'stale')
                elif error is not None:
                    await self._finish(record, 'failed', error=error)
                else:
                    await self._finish(record, 'ready', result=result)
            finally:
                self.pending.task_done()

    def _analyze(self, record):
        from copy import deepcopy
        if record.cancel.is_set() or not self.enabled():
            raise AnalysisError('cancelled')
        adapter = self._providers[record.prepared.provider]
        result = adapter.analyze(deepcopy(record.model_input), cancel=record.cancel)
        return validate_result(result, record.model_input)

    async def aclose(self):
        self.closed = True
        if self.admissions:
            await asyncio.gather(*self.admissions, return_exceptions=True)
        for record in self.records.values():
            record.cancel.set()
        if self.worker is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        for provider in self._providers.values():
            provider.close()
        self.executor.shutdown(wait=False, cancel_futures=True)
