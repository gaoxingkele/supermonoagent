"""Source-owned, durable coordination of explicitly managed coding processes.

The journal owns receipts; providers own protocol proof. This layer never treats
an enqueue, a selected pane, or an application UUID as provider authority.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import inspect
import logging
import re
import secrets
import threading
import time

from . import pty
from .conversation_contract import JournalError, canonical_json, checked_id
from .conversation_sources import joined_io
from .conversation_store import MANAGED_CLAUDE_PROFILES, MANAGED_DEEPSEEK_PROFILE, MANAGED_GLM_CODING_PROFILE, managed_creation_ids
from .hub import Session
from .managed_events import ManagedEvents
from .bot_service import BotWorkerError, worker_prompt
from .managed_process import ManagedProcessError, ManagedPty, resolve_native_binary, sanitize_render_text, verify_version
from .runtime_state import TARGET, ManagedRuntimeSnapshot


_TARGET = frozenset(TARGET)
_PARAMS = {
    'create_managed': {'session_id', 'process_generation', 'provider', 'nonce', 'profile'},
    'managed_provider_status': {'session_id', 'process_generation'},
    'managed_workspace_status': {'group'},
    'create_managed_workspace': {'group', 'workspace_scope', 'provider', 'nonce', 'profile'},
    'submit_managed': _TARGET | {'nonce', 'text'},
    'managed_status': _TARGET | {'nonce'},
    'interrupt_managed': _TARGET | {'submission_id', 'provider_turn_id', 'nonce'},
    'respond_managed_permission': _TARGET | {'submission_id', 'provider_turn_id',
        'permission_request_id', 'decision', 'nonce'},
    'close_managed': _TARGET | {'nonce'},
}
_POLICY_KEYS = frozenset({'approvalPolicy', 'approvalsReviewer', 'sandbox', 'model',
    'modelProvider', 'permission_mode', 'source', 'host_prompts'})
_WORKER_TERMINAL = frozenset({'completed', 'failed', 'cancelled'})
_PROVIDERS = ('codex', 'claude')
_PROVIDER_CACHE_SECONDS = 15
_CLAUDE_PROFILE_OPTIONS = {
    MANAGED_DEEPSEEK_PROFILE: ('deepseek_profile', 'deepseek-flash', 'Claude + DeepSeek managed'),
    MANAGED_GLM_CODING_PROFILE: ('glm_coding_profile', 'glm-5.3-flash', 'Claude + GLM Coding Plan managed'),
}
_LOGGER = logging.getLogger(__name__)


@dataclass
class _WorkerLaunch:
    metadata: dict
    nonce: str
    text: str | None = field(repr=False)
    on_status: object = field(repr=False)
    provider_text: str | None = field(default=None, repr=False)
    initial_allowed: bool = True
    initial_submission_id: str | None = None
    initial_dispatched: bool = False
    provider_request_sent: bool = False
    user_closed: bool = False
    announced: tuple[str, bool] = ('starting', False)
    status_task: asyncio.Task | None = field(default=None, repr=False)


@dataclass
class _Conversation:
    session: Session
    owner: str
    room: str
    binding: dict
    authorized: object = field(repr=False)
    mutation: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    fence: threading.RLock = field(default_factory=threading.RLock, repr=False)
    driver: object = field(default=None, repr=False)
    state: str = 'starting'
    provider: dict = field(default_factory=dict)
    active: dict | None = None
    permissions: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict, repr=False)
    permission_timers: dict = field(default_factory=dict, repr=False)
    failed: str | None = None
    cancel_pending: int = 0
    closing: bool = False
    ended: bool = False
    physically_sent: bool = False
    provider_busy: bool = False
    last_outcome: dict | None = None
    projection: ManagedRuntimeSnapshot | None = field(default=None, repr=False)
    projection_revision: int = 0
    start_task: object = field(default=None, repr=False)
    close_task: object = field(default=None, repr=False)
    jobs: set = field(default_factory=set, repr=False)
    worker: _WorkerLaunch | None = field(default=None, repr=False)

    @property
    def target(self):
        return dict(window_id=self.session.window_id, session_id=self.session.id,
            process_generation=self.session.process_generation, journal_id=self.session.journal_id)

    def set_public_state(self, state, *, clear_permissions=False):
        """Update the projected state while the caller holds the runtime fence."""
        if self.state != state or clear_permissions and self.permissions:
            self.projection = None
        self.state = state
        if clear_permissions:
            self.permissions.clear()
            self.details.clear()


class ManagedConversationService:
    def __init__(self, hub, journals, *, credential_authorized, driver_factory=None, binaries=None,
                 deepseek_profile=None, glm_coding_profile=None):
        self.hub, self.journals, self.store = hub, journals, journals.store
        self.credential_authorized = credential_authorized
        self.driver_factory = driver_factory or self._driver
        self.binaries = dict(binaries or {})
        self.deepseek_profile = deepseek_profile
        self.glm_coding_profile = glm_coding_profile
        self._conversations = {}
        self._creation_locks = {}
        self._operations = set()
        self._closed = False
        self._loop = asyncio.get_running_loop()
        self.events = ManagedEvents(hub, self._loop, self.store.host_installation_id, self._event_authorized)
        self._shutdown_task = None
        self._provider_probe = None
        self._provider_cache = None
        self._workspace_epoch = secrets.token_hex(16)

    @staticmethod
    def _driver(provider, cwd, binding, emit, can_send, *, binary=None, profile_config=None):
        if provider == 'claude':
            from .managed_claude import ClaudeManagedDriver
            cls = ClaudeManagedDriver
        else:
            from .managed_codex import CodexManagedDriver
            cls = CodexManagedDriver
        options = {}
        if profile_config is not None:
            if provider != 'claude':
                raise JournalError('invalid_provider_profile')
            options['profile_config'] = profile_config
        return cls(cwd, binding, emit, can_send, binary=binary, **options)

    @staticmethod
    def _validate_text(value):
        if not isinstance(value, str) or not value.strip():
            raise JournalError('invalid_prompt')
        try:
            size = len(value.encode('utf-8'))
        except UnicodeError:
            raise JournalError('invalid_prompt') from None
        if size > 65536:
            raise JournalError('prompt_too_large')

    @staticmethod
    def _validate(action, params):
        allowed = _PARAMS.get(action) if isinstance(action, str) else None
        if allowed is None or not isinstance(params, dict) or set(params) - allowed:
            raise JournalError()
        required = allowed - {'provider_turn_id'}
        if action == 'managed_status':
            required = required - {'nonce'}
        if action in ('create_managed', 'create_managed_workspace'):
            required = required - {'profile'}
        if not required <= set(params):
            raise JournalError()
        for key, value in params.items():
            if key == 'text':
                ManagedConversationService._validate_text(value)
            elif key == 'provider':
                if not isinstance(value, str) or value not in {'claude', 'codex'}:
                    raise JournalError('invalid_provider')
            elif key == 'profile':
                if not isinstance(value, str) or value not in MANAGED_CLAUDE_PROFILES or params.get('provider') != 'claude':
                    raise JournalError('invalid_provider_profile')
            elif key == 'workspace_scope':
                if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value):
                    raise JournalError()
            elif key == 'decision':
                if not isinstance(value, str) or value not in {'allow_once', 'deny'}:
                    raise JournalError('invalid_permission')
            elif key == 'provider_turn_id' and value is None:
                continue
            else:
                checked_id(value, 64 if key == 'nonce' else 512 if key == 'provider_turn_id'
                           else 256 if key == 'permission_request_id' else 128)

    async def handle(self, action, params, *, owner_scope, owner_token, rooms=None, authorize=None,
                     event_cursor=False, allow_profile=False, allow_workspace=False):
        """Bounded wire operation; cancellation joins accepted storage work.

        The short request fence may depend on a websocket. A controller's stable
        credential fence deliberately does not: detaching cannot cancel a turn.
        """
        self._validate(action, params)
        checked_id(owner_scope)
        if self._closed:
            raise JournalError('managed_unavailable')
        abandoned = False

        def request_authorized():
            try:
                return not abandoned and (authorize is None or authorize() is True)
            except Exception:
                return False

        task = asyncio.create_task(self._handle(action, dict(params), owner_scope, owner_token,
            None if rooms is None else tuple(rooms), request_authorized, event_cursor=event_cursor,
            allow_profile=allow_profile, allow_workspace=allow_workspace))
        self._operations.add(task)
        task.add_done_callback(self._operations.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            abandoned = True
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise

    def _credential(self, owner, token, room, session):
        try:
            return self.credential_authorized(owner, token, room, session) is True
        except Exception:
            return False

    def _event_authorized(self, client, session):
        conversation = self._conversations.get(session.journal_id)
        return (conversation is not None and (not client.channel or client.channel == conversation.room)
                and self._credential(conversation.owner, client.token, conversation.room, session))

    def _current(self, c):
        return (self.hub.sessions.get(c.session.id) is c.session
            and c.session.process_generation == c.binding['process_generation']
            and c.session.journal_id == c.binding['journal_id'])

    def _check(self, c, owner, token, rooms, authorize, *, healthy=False):
        if (owner != c.owner or rooms is not None and c.room not in rooms or not self._current(c)
                or not authorize() or not self._credential(owner, token, c.room, c.session)):
            raise JournalError('not_authorized')
        if healthy and (c.failed or c.closing or c.ended or c.session.journal_error or self._closed):
            raise JournalError('managed_unavailable')

    @staticmethod
    def _check_controller(c, *, worker_bot=False):
        worker = c.worker
        if worker is None:
            return
        with c.fence:
            if worker_bot:
                if worker.metadata['controller_owner'] != 'bot' or not worker.initial_allowed:
                    raise JournalError('worker_initial_fenced')
            elif worker.metadata['controller_owner'] != 'user':
                raise JournalError('worker_requires_takeover')

    async def _handle(self, action, params, owner, token, rooms, authorize, *, event_cursor=False,
                      worker_bot=False, worker_provider_text=None, allow_profile=False, allow_workspace=False):
        if not authorize():
            raise JournalError('not_authorized')
        if action == 'create_managed':
            if 'profile' in params and allow_profile is not True:
                raise JournalError('permission_denied')
            return await self._create(params, owner, token, rooms, authorize)
        if action == 'managed_provider_status':
            return await self.provider_readiness(params, owner, token, rooms, authorize, allow_profile=allow_profile)
        if action in ('managed_workspace_status', 'create_managed_workspace'):
            if allow_workspace is not True:
                raise JournalError('permission_denied')
            if action == 'managed_workspace_status':
                return await self.workspace_readiness(params, owner, token, rooms, authorize)
            return await self._create_workspace(params, owner, token, rooms, authorize)
        target = {key: params[key] for key in _TARGET}
        c = self._conversations.get(target['journal_id'])
        if c is None or (action == 'managed_status' and not self._current(c)):
            # Restored or removed sessions expose durable read-only receipts,
            # never regain process authority. The daemon supplies current owner
            # scope/request credentials; Store repeats owner/room/exact target.
            control = await joined_io(self.store.read_managed_control, owner, target['journal_id'],
                target=target, nonce=params.get('nonce') if action == 'managed_status' else None, rooms=rooms)
            if not authorize():
                raise JournalError('not_authorized')
            if action != 'managed_status':
                raise JournalError('managed_ambiguous')
            state = 'ambiguous'
            last_outcome = None
            if c is not None:
                with c.fence:
                    state = 'error' if c.failed else 'ended' if c.ended else 'ambiguous'
                    last_outcome = c.last_outcome
            result = self._status_result(target, control, state=state, last_outcome=last_outcome, negotiated=event_cursor)
            if event_cursor:
                result.update(self.events.snapshot_cursor(None, None))
            return result
        if target != c.target:
            raise JournalError('stale_target')
        self._check(c, owner, token, rooms, authorize)
        if action != 'managed_status':
            self._check_controller(c, worker_bot=worker_bot)
        if action == 'interrupt_managed':
            return await self._interrupt(c, params, owner, token, rooms, authorize)
        if action == 'close_managed':
            with c.fence:
                c.closing = True
                if c.worker is not None:
                    c.worker.user_closed = True
                c.set_public_state('closing', clear_permissions=True)
            self._publish(c)
            self._schedule_close(c, 'closed')
            return dict(c.target, state='ended' if c.close_task.done() else 'closing')
        driver_call = None
        async with c.mutation:
            self._check(c, owner, token, rooms, authorize)
            if action == 'managed_status':
                nonce = params.get('nonce')
                result_receipt = None
                if not event_cursor or nonce is not None:
                    control = await self._refresh(c, nonce=nonce, rooms=rooms)
                    result_receipt = control['receipt']
                self._check(c, owner, token, rooms, authorize)
                result = self._live_status(c, receipt=result_receipt, negotiated=event_cursor)
                if len(canonical_json(result)) > 192 * 1024 - 4096:
                    raise JournalError('managed_status_limit')
                return result
            self._check_controller(c, worker_bot=worker_bot)
            if action == 'submit_managed':
                prior = await self._refresh(c, nonce=params['nonce'], rooms=rooms)
                self._check(c, owner, token, rooms, authorize)
                self._check_controller(c, worker_bot=worker_bot)
                if prior['receipt'] is None:
                    self._check(c, owner, token, rooms, authorize, healthy=True)
                    if c.provider_busy or c.state != 'ready':
                        raise JournalError('managed_busy')
                    capture = self.journals.capture.status(c.session.journal_id)
                    if capture.get('error'):
                        self.capture_failed(c.session.id)
                        raise JournalError('managed_unavailable')
                receipt = await self._store(c, 'accept_managed_submission',
                    nonce=params['nonce'], text=params['text'], rooms=rooms)
                if worker_bot and not receipt['replayed']:
                    with c.fence:
                        c.worker.initial_submission_id = receipt['submission_id']
                await self._refresh(c, rooms=rooms, accepted=receipt if not receipt['replayed'] else None)
                if receipt['replayed']:
                    self._check(c, owner, token, rooms, lambda: True)
                    return receipt
                try:
                    # Committed input belongs to this stable owner/process, not
                    # the websocket that happened to deliver it. A disconnected
                    # viewer loses its reply, never the already-accepted turn.
                    self._check(c, owner, token, rooms, lambda: True, healthy=True)
                    if worker_bot:
                        self._check_controller(c, worker_bot=True)
                except JournalError as error:
                    reason = 'not_dispatched' if error.code == 'worker_initial_fenced' else 'authorization_revoked'
                    await self._settle_local(c, 'interrupted', reason)
                    raise
                try:
                    await self._render(c, params['text'])
                except JournalError:
                    await self._settle_local(c, 'interrupted', 'recording_failed')
                    raise
                text = worker_provider_text if worker_bot and worker_provider_text is not None else params['text']
                self._job(c, self._dispatch(c, receipt, text))
                return receipt
            else:
                self._check(c, owner, token, rooms, authorize, healthy=True)
                # Use the request's retained permission version for nonce replay
                # even after its turn has settled. No replay executes again.
                control = await self._refresh(c, rooms=rooms)
                self._check_controller(c)
                pending = c.permissions.get(params['permission_request_id'])
                if params['decision'] == 'allow_once' and not c.provider.get('confirmed'):
                    raise JournalError('managed_root_unconfirmed')
                # Permissions only originate before this turn's first cancel.
                # Tombstones removed from the active index therefore retain v0.
                version = pending['cancel_version'] if pending else 0
                receipt = await self._store(c, 'decide_managed_permission',
                    permission_request_id=params['permission_request_id'],
                    submission_id=params['submission_id'], provider_turn_id=params.get('provider_turn_id'),
                    decision=params['decision'], nonce=params['nonce'], cancel_version=version, rooms=rooms)
                await self._refresh(c, rooms=rooms)
                self._check(c, owner, token, rooms, authorize, healthy=True)
                if not receipt['replayed']:
                    driver_call = ('respond_permission', (params['permission_request_id'], params['decision']),
                        dict(submission_id=params['submission_id'], cancel_version=receipt['cancel_version']))
        # Drivers synchronously publish events while handling these calls. Never
        # hold the mutation lock across them, even for a short physical write.
        if driver_call:
            method, args, kwargs = driver_call
            if method == 'interrupt':
                self._job(c, self._call_driver(c, method, *args, **kwargs))
            else:
                await self._call_driver(c, method, *args, **kwargs)
        return receipt

    async def _interrupt(self, c, params, owner, token, rooms, authorize):
        # Set this before waiting for the mutation lock or storage. A queued
        # positive write cannot outrun a cancel already waiting to commit.
        with c.fence:
            c.cancel_pending += 1
        try:
            async with c.mutation:
                self._check(c, owner, token, rooms, authorize)
                self._check_controller(c)
                receipt = await self._store(c, 'cancel_managed_submission',
                    submission_id=params['submission_id'], nonce=params['nonce'],
                    provider_turn_id=params.get('provider_turn_id'), rooms=rooms)
                await self._refresh(c, rooms=rooms)
                if not receipt['replayed'] and receipt['state'] == 'not_dispatched':
                    self._remember_outcome(c, receipt['submission_id'], 'interrupted', 'not_dispatched', False)
                    self._publish(c)
                self._check(c, owner, token, rooms, authorize)
        finally:
            with c.fence:
                c.cancel_pending -= 1
        if not receipt['replayed'] and receipt['state'] == 'interrupt_requested':
            self._job(c, self._call_driver(c, 'interrupt', params['submission_id'], receipt['cancel_version']))
        return receipt

    async def create_worker(self, owner, token, room, group_id, worker, bot, task, *, authorize, on_status):
        """Open the exact approved local Worker with its own managed journal and no native anchor."""
        checked_id(owner)
        metadata = {key: checked_id(worker[key]) for key in ('worker_id', 'bot_id', 'work_item_id')}
        if bot['bot_id'] != metadata['bot_id'] or worker['controller_owner'] != 'bot':
            raise JournalError('invalid_worker')
        if bot['provider'] != 'codex' or bot['sandbox_policy'] != 'workspace-write':
            # A provider must prove its effective confinement before running a Worker task.
            raise JournalError('worker_policy_unsupported')
        self._validate_text(task)
        bot_context = bot.get('context')
        try:
            provider_text = worker_prompt(task, bot_context) if bot_context is not None else None
        except BotWorkerError as error:
            raise JournalError(error.code) from None
        attempt = checked_id(worker['attempt_id'])
        metadata['controller_owner'] = 'bot'
        key = hashlib.sha256(canonical_json([metadata['worker_id'], attempt])).hexdigest()[:48]
        params = dict(session_id=metadata['worker_id'], process_generation=attempt,
            provider=bot['provider'], nonce='worker-create-' + key)
        identity = [metadata['bot_id'], metadata['work_item_id'], task]
        if bot_context is not None:
            identity.append(bot_context['revision'])
        context = hashlib.sha256(canonical_json(identity)).hexdigest()
        request = dict(anchor_window_id='worker-context-' + context, anchor_session_id=params['session_id'],
            anchor_process_generation=params['process_generation'], provider=params['provider'],
            cwd=worker['worktree_path'], room=room)
        group = self.hub.groups.get(group_id)

        def worker_authorized():
            try:
                return (group is not None and self.hub.groups.get(group_id) is group
                    and group.owner == token and group.channel == room and authorize() is True)
            except Exception:
                return False

        launch = _WorkerLaunch(metadata, 'worker-task-' + key, task, on_status, provider_text=provider_text)
        result = await self._create(params, owner, token, (room,), worker_authorized,
            worker_context=(request, group_id, launch, bot['sandbox_policy']))
        if result['state'] == 'ambiguous':
            raise JournalError('managed_ambiguous')
        return {field: result[field] for field in _TARGET}

    def set_worker_controller(self, target, controller_owner):
        if controller_owner not in {'bot', 'user'}:
            raise JournalError('invalid_worker')
        c = self._conversations.get(target.get('journal_id'))
        if c is None or c.worker is None or c.target != target or not self._current(c):
            raise JournalError('stale_target')
        with c.fence:
            if c.closing or c.ended or c.failed or self._closed or not c.authorized():
                raise JournalError('managed_unavailable')
            worker = c.worker
            if worker.announced[0] in _WORKER_TERMINAL:
                raise JournalError('managed_unavailable')
            if worker.metadata['controller_owner'] == controller_owner:
                return
            worker.metadata['controller_owner'] = controller_owner
            if controller_owner == 'user':
                worker.initial_allowed = False
        self.hub._catalog()
        self._publish_worker(c)

    async def _create(self, params, owner, token, rooms, authorize, *, worker_context=None, workspace_context=None):
        profile = params.get('profile')
        if profile is not None and worker_context is not None:
            raise JournalError('invalid_provider_profile')
        profile_receipt = {'profile': profile} if profile is not None else {}
        explicit_context = worker_context or workspace_context
        ids = managed_creation_ids(self.store.host_installation_id, owner, params['nonce'])
        lock = self._creation_locks.setdefault(ids['journal_id'], asyncio.Lock())
        async with lock:
            if self._closed:
                raise JournalError('managed_unavailable')
            # A receipt is identified independently of the original anchor's
            # lifetime. Recover it before asking whether a new launch is legal.
            try:
                # Workspace scope is checked against its current owned group
                # and the entire stored request before exposing a receipt.
                prior = await joined_io(self.store.get_managed_creation, owner, ids['journal_id'],
                                        rooms=None if workspace_context is not None else rooms)
            except JournalError as error:
                if error.code != 'not_found':
                    raise
                prior = None
            if not authorize() or self._closed:
                raise JournalError('not_authorized')
            target = {key: ids[key] for key in _TARGET}
            if prior is not None:
                request = prior['request']
                if (params['session_id'] != request['anchor_session_id']
                        or params['process_generation'] != request['anchor_process_generation']
                        or params['provider'] != request['provider']
                        or profile != request.get('profile')
                        or explicit_context is not None and request != explicit_context[0]):
                    raise JournalError('creation_conflict')
                c = self._conversations.get(ids['journal_id'])
                live = self.hub.sessions.get(ids['session_id'])
                if (live is not None and live.window_id == target['window_id']
                        and live.process_generation == target['process_generation']
                        and live.journal_id == target['journal_id']
                        and not self._credential(owner, token, request['room'], live)):
                    raise JournalError('not_authorized')
                return dict(target, interaction_mode='managed', provider=params['provider'],
                    state=c.state if c and self._current(c) else 'ambiguous', cwd=request['cwd'], replayed=True,
                    **profile_receipt)
            if workspace_context is not None:
                request, group_id, _ = workspace_context
                launch, launch_authorized = None, authorize
            elif worker_context is None:
                request, group_id, launch_authorized = self._native_creation(params, owner, token, rooms, authorize)
                request.update(profile_receipt)
                launch = None
            else:
                request, group_id, launch, worker_sandbox = worker_context
                launch_authorized = authorize
            room, cwd = request['room'], request['cwd']
            title = f"{params['provider']} managed" if launch is None else f"{params['provider']} Worker"
            driver_options = {}
            if profile is not None:
                attribute, _, title = _CLAUDE_PROFILE_OPTIONS[profile]
                config = getattr(self, attribute)
                if config is None:
                    raise JournalError('managed_profile_unavailable')
            if profile is not None or workspace_context is not None:
                readiness = await self._provider_readiness(launch_authorized, allow_profile=True, refresh=True)
            if workspace_context is not None:
                if params['process_generation'] != self._workspace_scope(owner, group_id, room, cwd, readiness):
                    raise JournalError('preview_stale')
                if not any(item['provider'] == params['provider'] and item['state'] == 'available'
                           for item in readiness['providers']):
                    raise JournalError('managed_provider_unavailable')
            if profile is not None:
                if (not any(item['profile'] == profile for item in readiness.get('profiles', []))
                        or getattr(self, attribute) is not config):
                    raise JournalError('managed_profile_unavailable')
                driver_options['profile_config'] = config
            if self._closed or not launch_authorized():
                raise JournalError('not_authorized')
            await joined_io(self.store.create, owner, room=room,
                window_id=ids['window_id'], session_id=ids['session_id'],
                process_generation=ids['process_generation'], journal_id=ids['journal_id'],
                source_epoch=self.journals.source_epoch, title=title,
                agent=params['provider'], managed_creation=dict(nonce=params['nonce'], request=request))
            if self._closed or not launch_authorized():
                # Durable creation is retained, so retry can never relaunch it.
                raise JournalError('not_authorized')
            binding = dict(binding_id=ids['binding_id'], journal_id=ids['journal_id'],
                session_id=ids['session_id'], process_generation=ids['process_generation'], provider=params['provider'])
            if launch is not None:
                binding['worker_sandbox'] = worker_sandbox
            session = Session(ids['session_id'], ids['window_id'], params['provider'], cwd, None,
                process_generation=ids['process_generation'], journal_id=ids['journal_id'],
                interaction_mode='managed', provider=params['provider'],
                worker=launch.metadata if launch is not None else None)
            # Owner credentials live only in this private closure, never in a
            # durable control, process environment, event, catalog, or public snapshot.
            c = _Conversation(session, owner, room, binding,
                lambda: self._credential(owner, token, room, session), worker=launch)
            session.pty = ManagedPty(lambda: self._schedule_close(c, 'closed'))
            session.managed_snapshot = lambda: self._snapshot(c)
            try:
                await joined_io(self.journals.register_managed_session, session,
                    owner_scope=owner, room=room, journal_id=ids['journal_id'])
                if self._closed or not launch_authorized():
                    raise JournalError('not_authorized')
                c.driver = self.driver_factory(params['provider'], cwd, binding,
                    lambda event: self._event(c, event), lambda context: self._can_send(c, context),
                    binary=self.binaries.get(params['provider']), **driver_options)
                self._conversations[ids['journal_id']] = c
                self.hub.add_managed_session(session, group_id=group_id, title=title)
                if launch is not None:
                    await self._notify_worker(launch, 'starting', target=dict(target))
                    if self._closed or not c.authorized():
                        raise JournalError('not_authorized')
                self._publish(c)
            except BaseException:
                session.pty.feed_eof()
                self._conversations.pop(ids['journal_id'], None)
                self.journals.end_session(session, outcome='read_error') if hasattr(self.journals, 'end_session') else None
                raise
            startup_current = workspace_context[2] if workspace_context is not None else None
            c.start_task = self._job(c, self._start(c, token, workspace_current=startup_current))
            return dict(target, interaction_mode='managed', provider=params['provider'],
                state='starting', cwd=request['cwd'], replayed=False, **profile_receipt)

    def _native_creation(self, params, owner, token, rooms, authorize):
        request, group_id, current = self._native_anchor(params, owner, token, rooms, authorize)
        return dict(request, provider=params['provider']), group_id, current

    def _native_anchor(self, params, owner, token, rooms, authorize):
        anchor = self.hub.sessions.get(params['session_id'])
        window = self.hub.windows.get(anchor.window_id) if anchor else None
        group = self.hub.groups.get(window.group_id) if window else None
        if (anchor is None or group is None or anchor.process_generation != params['process_generation']
                or anchor.interaction_mode != 'native' or rooms is not None and group.channel not in rooms):
            raise JournalError('not_authorized')
        room, cwd, group_id = group.channel, anchor.cwd, window.group_id
        request = dict(anchor_window_id=anchor.window_id, anchor_session_id=anchor.id,
            anchor_process_generation=anchor.process_generation, cwd=cwd, room=room)

        def anchor_current():
            return (not self._closed and authorize() and self.hub.sessions.get(anchor.id) is anchor
                and self.hub.windows.get(anchor.window_id) is window
                and self.hub.groups.get(group_id) is group and window.group_id == group_id
                and group.channel == room and anchor.cwd == cwd and anchor.interaction_mode == 'native'
                and anchor.process_generation == params['process_generation']
                and self._credential(owner, token, room, anchor))

        return request, group_id, anchor_current

    async def provider_readiness(self, params, owner, token, rooms, authorize, *, allow_profile=False, refresh=False):
        _, _, anchor_current = self._native_anchor(params, owner, token, rooms, authorize)
        return await self._provider_readiness(anchor_current, allow_profile=allow_profile, refresh=refresh)

    def _workspace(self, group_id, token, rooms):
        group = self.hub.groups.get(group_id)
        if group is None or group.owner != token or rooms is not None and group.channel not in rooms:
            raise JournalError('not_authorized')
        room = group.channel
        cwd = pty.default_cwd()

        def workspace_current():
            return (not self._closed and self.hub.groups.get(group_id) is group and group.owner == token
                    and group.channel == room and pty.default_cwd() == cwd)

        return room, cwd, workspace_current

    def _workspace_scope(self, owner, group_id, room, cwd, readiness):
        return hashlib.sha256(canonical_json([
            'managed-workspace-1', self._workspace_epoch, self.store.host_installation_id,
            owner, group_id, room, cwd, readiness,
        ])).hexdigest()

    async def workspace_readiness(self, params, owner, token, rooms, authorize):
        group_id = params['group']
        room, cwd, workspace_current = self._workspace(group_id, token, rooms)
        readiness = await self._provider_readiness(lambda: authorize() and workspace_current(), allow_profile=True)
        return dict(group=group_id, cwd=cwd,
                    workspace_scope=self._workspace_scope(owner, group_id, room, cwd, readiness), **readiness)

    async def _create_workspace(self, params, owner, token, rooms, authorize):
        group_id = params['group']
        room, cwd, workspace_current = self._workspace(group_id, token, rooms)
        scope = params['workspace_scope']
        nonce = 'workspace-create-' + hashlib.sha256(params['nonce'].encode()).hexdigest()[:47]
        provider = params['provider']
        profile = {'profile': params['profile']} if 'profile' in params else {}
        # These are durable context selectors, not references to Hub sessions.
        workspace = 'workspace-context-' + hashlib.sha256(group_id.encode()).hexdigest()
        request = dict(anchor_window_id=workspace, anchor_session_id=group_id, anchor_process_generation=scope,
                       cwd=cwd, room=room, provider=provider, **profile)
        create = dict(session_id=group_id, process_generation=scope, provider=provider, nonce=nonce, **profile)
        return await self._create(create, owner, token, rooms, lambda: authorize() and workspace_current(),
                                  workspace_context=(request, group_id, workspace_current))

    async def _provider_readiness(self, current, *, allow_profile=False, refresh=False):
        if not current():
            raise JournalError('not_authorized')
        binaries = tuple(self.binaries.get(provider) for provider in _PROVIDERS)
        cached = self._provider_cache
        if not refresh and cached is not None and cached[0] == binaries and self._loop.time() < cached[1]:
            states = cached[2]
        else:
            # Authorization is checked per requester. The probes themselves
            # describe host-local executables and can be shared by all viewers.
            if self._provider_probe is None:
                self._provider_probe = asyncio.create_task(self._collect_provider_readiness(binaries))
            probed, states = await asyncio.shield(self._provider_probe)
            if probed != binaries or binaries != tuple(self.binaries.get(provider) for provider in _PROVIDERS):
                states = [dict(provider=provider, state='unavailable') for provider in _PROVIDERS]
        if not current():
            raise JournalError('not_authorized')
        result = {'providers': [dict(state) for state in states]}
        if allow_profile is True and any(
                item['provider'] == 'claude' and item['state'] == 'available' and item.get('version') == '2.1.310'
                for item in states):
            profiles = [dict(profile=name, provider='claude', model=model, state='available', version='2.1.310')
                        for name, (attribute, model, _) in _CLAUDE_PROFILE_OPTIONS.items()
                        if getattr(self, attribute) is not None]
            if profiles:
                result['profiles'] = profiles
        return result

    async def _collect_provider_readiness(self, binaries):
        try:
            states = await asyncio.gather(*(self._probe_provider(provider, binary)
                                            for provider, binary in zip(_PROVIDERS, binaries)))
            if all(state['state'] != 'unavailable' for state in states):
                self._provider_cache = (binaries, self._loop.time() + _PROVIDER_CACHE_SECONDS, states)
            else:
                self._provider_cache = None
            return binaries, states
        finally:
            self._provider_probe = None

    @staticmethod
    async def _probe_provider(provider, configured):
        if provider == 'codex':
            from .managed_codex import DESKTOP_VERSIONS as versions
        else:
            from .managed_claude import VERSION as versions
        try:
            binary = await asyncio.to_thread(resolve_native_binary, provider, configured)
            version = await verify_version(binary, versions)
            return dict(provider=provider, state='available', version=version)
        except ManagedProcessError as error:
            state = {'managed_native_executable_required': 'missing',
                     'managed_version_unsupported': 'unsupported'}.get(error.reason, 'unavailable')
            return dict(provider=provider, state=state)
        except (OSError, ValueError):
            return dict(provider=provider, state='unavailable')

    async def _store(self, c, method, **kwargs):
        return await joined_io(getattr(self.store, method), c.owner, c.session.journal_id,
            target=c.target, **kwargs)

    async def _refresh(self, c, *, nonce=None, rooms=None, accepted=None):
        control = await self._store(c, 'read_managed_control', nonce=nonce, rooms=rooms)
        with c.fence:
            active = control['active_submission']
            provider = control['provider'] or {}
            permissions = {item['permission_request_id']: item for item in control['permissions']
                if item['state'] in {'pending', 'decided', 'expired'} and not (c.failed or c.closing or c.ended)}
            state = ('error' if c.failed else 'ended' if c.ended else
                     'closing' if c.closing else 'running' if c.provider_busy and active is None
                     else control['state'])
            if (c.active, c.provider, c.permissions, c.state) != (active, provider, permissions, state):
                c.projection = None
            c.active, c.provider, c.permissions, c.state = active, provider, permissions, state
            c.details = {identity: details for identity, details in c.details.items() if identity in permissions}
            self._cancel_timers(c, keep=set(permissions))
        self._publish(c, receipt=accepted)
        return control

    def _runtime_snapshot(self, c):
        with c.fence:
            if c.projection is None:
                c.projection_revision += 1
                c.projection = ManagedRuntimeSnapshot.capture(c.target, state=c.state, provider=c.binding['provider'],
                    descriptor=c.provider, active=c.active,
                    permissions=(item for item in c.permissions.values() if item['state'] == 'pending'),
                    last_outcome=c.last_outcome, source_revision=c.projection_revision)
            return c.projection

    def _live_status(self, c, *, receipt=None, negotiated=False):
        with c.fence:
            snapshot = self._runtime_snapshot(c)
            result = snapshot.control(details=c.details, receipt=receipt)
            if negotiated:
                result.update(self.events.snapshot_cursor(c.session, snapshot))
            return result

    def _publish(self, c, *, receipt=None):
        self.events.observe(c.session, self._runtime_snapshot(c), receipt)
        self._publish_worker(c)

    @staticmethod
    async def _notify_worker(worker, status, **fields):
        result = worker.on_status(status, **fields)
        if inspect.isawaitable(result):
            await result

    def _publish_worker(self, c):
        worker = c.worker
        if worker is None:
            return
        with c.fence:
            previous_status, _ = worker.announced
            if previous_status in _WORKER_TERMINAL:
                return
            unsent_initial = not worker.initial_allowed and not worker.initial_dispatched
            outcome = c.last_outcome if c.active is None else None
            if outcome and unsent_initial and outcome['submission_id'] == worker.initial_submission_id:
                outcome = None
            settled = {'completed': 'completed', 'interrupted': 'cancelled'}.get(outcome['outcome'], 'failed') if outcome else None
            auto_close = (settled is not None and worker.metadata['controller_owner'] == 'bot'
                and not c.closing and not c.ended and not c.failed)
            if c.failed:
                status = 'failed'
            elif worker.user_closed:
                status = settled or 'cancelled'
            elif c.ended or c.state == 'ended':
                status = settled or 'failed'
            elif auto_close:
                status = settled
            elif settled or c.state == 'waiting_permission' or (c.state != 'starting' and unsent_initial
                    and (c.active is None or c.active['submission_id'] == worker.initial_submission_id)):
                status = 'waiting_user'
            else:
                status = 'running' if c.active else 'starting'
            state = (status, worker.provider_request_sent)
            if worker.announced == state:
                return
            worker.announced = state
        previous = worker.status_task

        async def report():
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            try:
                await self._notify_worker(worker, status, provider_request_sent=state[1])
            except Exception:
                _LOGGER.warning('worker_status_delivery_failed status=%s', status)

        worker.status_task = self._job(c, report())
        if auto_close:
            self._job(c, self._close_finished_worker(c))

    async def _close_finished_worker(self, c):
        # Wait until the settlement callback has finished recording and rendering.
        async with c.mutation:
            if not c.closing and not c.ended:
                self._schedule_close(c, 'worker_finished')

    @staticmethod
    def _status_result(target, control, *, state, last_outcome=None, negotiated=False):
        provider = control.get('provider') or {}
        snapshot = ManagedRuntimeSnapshot.capture(target, state=state,
            provider=provider.get('provider') or control['creation']['request']['provider'],
            descriptor=provider, active=control['active_submission'], permissions=control['permissions'],
            last_outcome=last_outcome, runtime_verification='unverifiable' if state == 'ambiguous' else None)
        return snapshot.control(receipt=control['receipt'], negotiated=negotiated)

    def _snapshot(self, c):
        return self._runtime_snapshot(c).directory()

    @staticmethod
    def _remember_outcome(c, submission_id, outcome, reason, has_final):
        # Reasons are fixed public codes, never native API error text, args,
        # credentials, or a substitute assistant response.
        reason = reason if isinstance(reason, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', reason) else None
        with c.fence:
            outcome_data = dict(submission_id=submission_id, outcome=outcome, reason=reason, has_final=bool(has_final))
            if c.last_outcome != outcome_data:
                c.projection = None
                c.last_outcome = outcome_data

    def source_status(self, journal_id):
        c = self._conversations.get(journal_id)
        if c is None:
            return None
        with c.fence:
            status = self._snapshot(c)
            return dict(binding_id=c.binding['binding_id'], origin='managed', provider=status['provider'],
                provider_version=status['provider_version'], provider_session_id=status['provider_root_id'],
                state=status['state'], reason=c.failed, pending_turns=int(c.active is not None),
                managed_state=status['state'], coverage='managed_rendering', supported=True,
                bound=not c.ended and not self._closed,
                healthy=not (c.failed or c.ended or c.closing or self._closed or c.session.journal_error),
                provider_root_confirmed=status['provider_root_confirmed'],
                input_provenance='app_submission', runtime_verification='runtime_unverified')

    def _can_send(self, c, context):
        """Called by the physical writer thread; RAM plus a quick stable ACL only."""
        with c.fence:
            operation = context.get('operation')
            if operation == 'cleanup':
                return self._current(c)
            if (c.failed or c.closing or c.ended or self._closed or not self._current(c)
                    or c.session.journal_error or not c.authorized()):
                return False
            if context.get('process_generation', c.binding['process_generation']) != c.binding['process_generation']:
                return False
            if operation == 'initialize':
                return c.state == 'starting'
            active = c.active
            if (operation not in {'submit', 'interrupt', 'permission'} or not active
                    or active['submission_id'] != context.get('submission_id')
                    or active['cancel_version'] != context.get('cancel_version')):
                return False
            if operation == 'submit':
                if c.cancel_pending or active['cancel_requested'] or active['dispatch_state'] != 'dispatching':
                    return False
                if c.worker is not None and active['submission_id'] == c.worker.initial_submission_id:
                    if not c.worker.initial_allowed:
                        return False
                    c.worker.initial_dispatched = True
                c.physically_sent = True
                return True
            if operation == 'interrupt':
                return active['cancel_requested']
            pending = c.permissions.get(context.get('permission_request_id'))
            if (not pending or pending['state'] not in {'pending', 'decided', 'expired'}
                    or pending['submission_id'] != active['submission_id']
                    or pending['provider_turn_id'] != active.get('provider_turn_id')
                    or pending['cancel_version'] != active['cancel_version']):
                return False
            if context.get('decision') == 'deny':
                # Native expiry may deny without a fabricated human decision.
                return pending.get('decision') in {None, 'deny'} or pending['expires_at'] <= time.time()
            return (pending['state'] == 'decided' and pending.get('decision') == 'allow_once'
                and pending['expires_at'] > time.time() and not c.cancel_pending
                and not active['cancel_requested'] and c.provider.get('confirmed') is True)

    def _job(self, c, coroutine):
        task = asyncio.create_task(coroutine)
        c.jobs.add(task)

        def finished(job):
            c.jobs.discard(job)
            if not job.cancelled():
                job.exception()  # Retrieve failures without logging private data.
        task.add_done_callback(finished)
        return task

    async def _start(self, c, token, *, workspace_current=None):
        try:
            if workspace_current is not None and (not workspace_current() or not c.authorized()):
                raise JournalError('not_authorized')
            await c.driver.start()
            worker = c.worker
            if worker is not None:
                text, worker.text = worker.text, None
                provider_text, worker.provider_text = worker.provider_text, None
                try:
                    await self._handle('submit_managed', dict(c.target, nonce=worker.nonce, text=text),
                        c.owner, token, (c.room,), c.authorized, worker_bot=True, worker_provider_text=provider_text)
                except JournalError as error:
                    if error.code != 'worker_initial_fenced':
                        raise
                    self._publish_worker(c)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail(c, 'managed_startup_failed')
            self._schedule_close(c, 'startup_failed')

    async def _dispatch(self, c, receipt, text):
        try:
            async with c.mutation:
                with c.fence:
                    active = c.active
                    suppressed = (c.worker is not None and receipt['submission_id'] == c.worker.initial_submission_id
                        and not c.worker.initial_allowed and not c.worker.initial_dispatched)
                    eligible = (not c.closing and not c.failed and self._current(c) and c.authorized()
                        and active is not None and active['submission_id'] == receipt['submission_id']
                        and not active['cancel_requested'])
                if not eligible or suppressed:
                    if active and active['submission_id'] == receipt['submission_id']:
                        await self._settle_local(c, 'interrupted', 'not_dispatched' if suppressed else 'authorization_revoked')
                    return
                await self._store(c, 'mark_managed_dispatching', submission_id=receipt['submission_id'],
                    cancel_version=receipt['cancel_version'])
                await self._refresh(c)
                with c.fence:
                    c.physically_sent = False
                    c.provider_busy = True
            result = await c.driver.submit(dict(submission_id=receipt['submission_id'],
                user_message_uuid=receipt['user_message_uuid'], cancel_version=receipt['cancel_version'], text=text))
            if result and result.get('state', result.get('dispatch_state')) == 'not_dispatched':
                async with c.mutation:
                    if c.active and c.active['submission_id'] == receipt['submission_id']:
                        await self._settle_local(c, 'interrupted', 'not_dispatched')
                self._job(c, self._after_settled(c))
        except asyncio.CancelledError:
            raise
        except Exception:
            # Unknown physical delivery is never retried. Preserve a driver-
            # proven terminal result if its callback already settled the turn.
            self._fail(c, 'managed_dispatch_failed')
            self._schedule_close(c, 'dispatch_failed')

    async def _call_driver(self, c, method, *args, **kwargs):
        try:
            return await getattr(c.driver, method)(*args, **kwargs)
        except Exception:
            if not c.closing and not c.failed:
                self._fail(c, 'managed_control_failed')
                self._schedule_close(c, 'control_failed')
            raise JournalError('managed_control_failed') from None

    async def _settle_local(self, c, outcome, reason):
        active = c.active
        if active is None:
            return
        await self._store(c, 'settle_managed_submission', submission_id=active['submission_id'],
            user_message_uuid=active['user_message_uuid'], provider_root_id=c.provider.get('provider_root_id'),
            provider_turn_id=active.get('provider_turn_id'), outcome=outcome, finals=(), reason=reason)
        self._remember_outcome(c, active['submission_id'], outcome, reason, False)
        await self._refresh(c)

    async def _event(self, c, event):
        try:
            async with c.mutation:
                kind = event['kind']
                if c.failed and kind in {'ready', 'permission', 'progress', 'turn_started'}:
                    raise JournalError('managed_unavailable')
                if kind == 'ready':
                    policy = {key: value for key, value in (event.get('policy') or {}).items() if key in _POLICY_KEYS}
                    if len(canonical_json(policy)) > 4096:
                        raise JournalError('invalid_policy')
                    confirmed = event.get('provider_root_confirmed', event.get('provider_root_id') is not None)
                    root = event.get('provider_root_id') if confirmed else event.get('requested_root_id')
                    await self._store(c, 'confirm_managed_provider', provider=event['provider'],
                        provider_version=event['provider_version'], provider_root_id=root,
                        policy=policy, confirmed=confirmed)
                    await self._refresh(c)
                elif kind == 'turn_started':
                    await self._store(c, 'associate_managed_turn', **{key: event[key] for key in
                        ['submission_id', 'user_message_uuid', 'provider_root_id', 'provider_turn_id']})
                    if c.worker is not None:
                        with c.fence:
                            c.worker.provider_request_sent = True
                    await self._refresh(c)
                elif kind == 'permission':
                    await self._permission(c, event)
                elif kind == 'permission_withdrawn':
                    identity = event['permission_request_id']
                    with c.fence:
                        if c.permissions.pop(identity, None) is not None:
                            c.projection = None
                        c.details.pop(identity, None)
                        self._cancel_timers(c, keep=set(c.permissions))
                    await self._store(c, 'withdraw_managed_permission', permission_request_id=identity)
                    await self._refresh(c)
                elif kind == 'settled':
                    receipt = await self._store(c, 'settle_managed_submission',
                        **{key: event[key] for key in ['submission_id', 'user_message_uuid', 'provider_root_id', 'outcome']},
                        provider_turn_id=event.get('provider_turn_id'), finals=event.get('finals', ()), reason=event.get('reason'))
                    if not receipt['replayed']:
                        self._remember_outcome(c, event['submission_id'], event['outcome'], event.get('reason'),
                            bool(event.get('finals')))
                    await self._refresh(c)
                    for final in (() if receipt['replayed'] else event.get('finals', ())):
                        await self._render(c, final['text'])
                elif kind == 'progress':
                    if event.get('category') in {'tool', 'candidate', 'status'}:
                        await self._render(c, event.get('text', ''))
                elif kind == 'error':
                    if event.get('fatal'):
                        self._fail(c, 'managed_provider_failed')
                        self._schedule_close(c, 'provider_failed')
                elif kind == 'closed':
                    if c.active:
                        await self._settle_local(c, 'ambiguous', 'process_closed')
                    with c.fence:
                        c.ended = True
                        c.set_public_state('error' if c.failed else 'ended', clear_permissions=True)
                    self._publish_worker(c)
                    self.events.end(c.session, self._runtime_snapshot(c))
                    await asyncio.sleep(0)
                    c.session.pty.feed_eof()
                else:
                    raise JournalError('invalid_provider_event')
            if kind == 'settled':
                # A provider clears its own active turn only after this callback
                # returns. Do not advertise ready in the intervening interval.
                self._job(c, self._after_settled(c))
        except Exception:
            self._fail(c, 'managed_recording_failed')
            self._schedule_close(c, 'recording_failed')
            raise

    async def _permission(self, c, event):
        original = event.get('details', '')
        # One display-only wire type for both providers. JSON text remains
        # inert when clients render it with textContent; raw arguments never
        # enter the durable permission descriptor or journal event.
        details = original if isinstance(original, str) else canonical_json(original).decode('utf-8')
        size = len(canonical_json(details))
        with c.fence:
            total = sum(len(canonical_json(value)) for key, value in c.details.items()
                        if key != event['permission_request_id'])
        choices = event.get('choices', ['deny'])
        if size > 65536 or total + size > 96 * 1024 or event.get('requires_user_interaction'):
            details = 'Details unavailable; this request can only be denied.'
            choices = ['deny']
        descriptor = await self._store(c, 'register_managed_permission',
            permission_request_id=event['permission_request_id'], submission_id=event['submission_id'],
            provider_turn_id=event.get('provider_turn_id'), tool_name=event.get('tool_name', ''),
            choices=choices, requires_user_interaction=event.get('requires_user_interaction', False))
        await self._refresh(c)
        if descriptor['state'] == 'pending':
            with c.fence:
                c.details[event['permission_request_id']] = details
                if event['permission_request_id'] not in c.permission_timers:
                    c.permission_timers[event['permission_request_id']] = self._job(c,
                        self._expire_permission(c, event['permission_request_id'], descriptor['expires_at']))

    @staticmethod
    def _cancel_timers(c, *, keep=()):
        current = asyncio.current_task()
        for identity, task in list(c.permission_timers.items()):
            if identity not in keep:
                c.permission_timers.pop(identity, None)
                if task is not current:
                    task.cancel()

    async def _expire_permission(self, c, identity, expires_at):
        await asyncio.sleep(max(0, expires_at - time.time()))
        async with c.mutation:
            with c.fence:
                pending, active = c.permissions.get(identity), c.active
                if (not pending or not active or c.failed or c.closing or c.ended
                        or pending['submission_id'] != active['submission_id'] or not c.authorized()):
                    return
                submission, version = active['submission_id'], active['cancel_version']
            await self._refresh(c)
        try:
            result = await c.driver.respond_permission(identity, 'deny',
                submission_id=submission, cancel_version=version)
            if result and result.get('state') == 'answered':
                return
        except Exception:
            # A simultaneous application response can own the driver's write
            # slot. Its expired allow is fenced; cancel that exact turn instead.
            pass
        with c.fence:
            c.cancel_pending += 1
        receipt = None
        try:
            async with c.mutation:
                if (not c.active or c.active['submission_id'] != submission
                        or c.active['cancel_requested'] or c.failed or c.closing or not c.authorized()):
                    return
                nonce = 'expiry-' + hashlib.sha256(identity.encode()).hexdigest()[:48]
                receipt = await self._store(c, 'cancel_managed_submission', submission_id=submission,
                    nonce=nonce, provider_turn_id=c.active.get('provider_turn_id'))
                await self._refresh(c)
        finally:
            with c.fence:
                c.cancel_pending -= 1
        if receipt and receipt['state'] == 'interrupt_requested':
            await self._call_driver(c, 'interrupt', submission, receipt['cancel_version'])

    async def _after_settled(self, c):
        while not (c.closing or c.failed or c.ended):
            if c.driver.snapshot().get('state') == 'ready':
                async with c.mutation:
                    if c.active is None:
                        with c.fence:
                            c.provider_busy = False
                        await self._refresh(c)
                return
            await asyncio.sleep(.001)

    async def _render(self, c, text):
        rendered = (sanitize_render_text(text) + '\n').encode('utf-8')
        deadline = time.monotonic() + 1
        for offset in range(0, len(rendered), 4096):
            chunk = rendered[offset:offset + 4096]
            while c.session.pty.available_capacity < len(chunk):
                if c.failed or c.ended or time.monotonic() >= deadline:
                    self._fail(c, 'managed_render_gap')
                    self._schedule_close(c, 'recording_failed')
                    raise JournalError('managed_render_gap')
                await asyncio.sleep(.001)
            if c.session.pty.feed_output(chunk) is False:
                self._fail(c, 'managed_render_gap')
                self._schedule_close(c, 'recording_failed')
                raise JournalError('managed_render_gap')
            if offset % 32768 == 0:
                await asyncio.sleep(0)

    def _fail(self, c, reason):
        with c.fence:
            c.failed = c.failed or reason
            c.set_public_state('error', clear_permissions=True)
        # capture_failed may originate in a Hub reader thread. Timer mutation
        # stays on the event loop; the RAM fence already revokes positive writes.
        self._loop.call_soon_threadsafe(self._publish, c)

    def capture_failed(self, session_id):
        c = next((item for item in list(self._conversations.values()) if item.session.id == session_id), None)
        if c is not None:
            self._fail(c, 'managed_recording_failed')
            self._loop.call_soon_threadsafe(self._schedule_close, c, 'recording_failed')

    def _schedule_close(self, c, reason):
        if c.close_task is None:
            c.close_task = self._job(c, self._close(c, reason))
        return c.close_task

    async def _close(self, c, reason):
        with c.fence:
            c.closing = True
            c.set_public_state('error' if c.failed else 'closing', clear_permissions=True)
            self._cancel_timers(c)
        self._publish(c)
        if c.start_task is not None and not c.start_task.done() and c.start_task is not asyncio.current_task():
            c.start_task.cancel()
            await asyncio.gather(c.start_task, return_exceptions=True)
        try:
            await c.driver.close(reason)
        except Exception:
            self._fail(c, 'managed_close_failed')
            raise JournalError('managed_close_failed') from None
        finally:
            # close() must join physical termination, even if callbacks failed.
            if c.failed in {'managed_recording_failed', 'managed_render_gap'}:
                try:
                    await joined_io(self.store.append_event, c.session.journal_id,
                        dict(kind='capture_gap', actor='system', origin='managed', state='incomplete',
                            binding_id=c.binding['binding_id'],
                            source_record_id='managed-gap:' + c.session.process_generation,
                            metadata={'reason': c.failed}))
                except Exception:
                    pass  # RAM remains failed; unavailable storage cannot prove recovery.
            with c.fence:
                c.set_public_state('error' if c.failed else 'ended')
            self._publish_worker(c)
            self.events.end(c.session, self._runtime_snapshot(c))
            await asyncio.sleep(0)
            c.session.pty.feed_eof()
        jobs = [task for task in c.jobs if task is not asyncio.current_task() and not task.done()]
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        await asyncio.to_thread(c.session.reader_done.wait)
        with c.fence:
            c.set_public_state('error' if c.failed else 'ended')

    async def aclose(self):
        if self._shutdown_task is None:
            self._closed = True
            self._shutdown_task = asyncio.create_task(self._shutdown())
        try:
            await asyncio.shield(self._shutdown_task)
        except asyncio.CancelledError:
            await asyncio.shield(self._shutdown_task)
            raise

    async def _shutdown(self):
        # Closing physical streams unblocks writes/ACK waits held by in-flight
        # operations. Waiting for those operations first would deadlock close.
        tasks = [self._schedule_close(c, 'shutdown') for c in self._conversations.values()]
        if self._operations:
            await asyncio.gather(*list(self._operations), return_exceptions=True)
        tasks = list({*tasks, *(self._schedule_close(c, 'shutdown') for c in self._conversations.values())})
        results = await asyncio.gather(*tasks, return_exceptions=True)
        self.events.close()
        if any(isinstance(result, BaseException) for result in results):
            raise JournalError('managed_close_failed')
