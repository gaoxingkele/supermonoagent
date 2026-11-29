"""Explicitly approved local Workers and their durable launch receipts."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Timer

from .bot_service import BotWorkerError, worker_prompt
from .conversation_contract import JournalError
from .file_workspaces import _directory
from .runtime_state import TARGET
from .runtime_store import RuntimeStoreError


_SCHEMA = {
    'list': set(),
    'create_bot': {'name', 'repo', 'provider', 'nonce'},
    'propose': {'bot_id', 'title', 'task', 'nonce'},
    'start': {'work_item_id', 'nonce', 'approved'},
    'take_control': {'worker_id', 'nonce'},
    'relinquish': {'worker_id', 'nonce'},
    'dialogue': {'work_item_id'},
}

_COMMIT = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
_BRANCH = re.compile(r'sma-worker/[0-9a-f]{32}\Z')


def _git(path, *args, extra_env=None, limit=16384):
    executable = shutil.which('git')
    if not executable:
        raise BotWorkerError('git_unavailable')
    environment = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1',
                       GIT_NO_REPLACE_OBJECTS='1')
    environment.update(extra_env or {})
    command = [executable, '-c', 'core.hooksPath=' + os.devnull, '-c', 'core.fsmonitor=false',
               '-c', 'gc.auto=0', '-c', 'maintenance.auto=false', '-c', 'protocol.allow=never',
               '-C', str(path), *map(str, args)]
    try:
        with subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
            deadline = Timer(15, process.kill)
            deadline.start()
            try:
                raw = process.stdout.read(limit + 1)
                if len(raw) > limit:
                    process.kill()
                    raise BotWorkerError('git_output_too_large')
                if process.wait() != 0:
                    raise BotWorkerError('git_failed')
            finally:
                deadline.cancel()
    except OSError:
        raise BotWorkerError('git_failed') from None
    return raw.decode('utf-8', errors='replace').strip()


def _repository(value):
    try:
        path = Path(_directory(value, required=True)[0])
        root = Path(_git(path, 'rev-parse', '--show-toplevel')).resolve()
        if path.resolve() != root:
            raise BotWorkerError('repository_root_required')
        head = _git(path, 'rev-parse', '--verify', 'HEAD^{commit}')
        if not _COMMIT.fullmatch(head):
            raise BotWorkerError('repository_unavailable')
        return path, head
    except (ValueError, OSError, RuntimeError) as error:
        if isinstance(error, BotWorkerError):
            raise
        raise BotWorkerError('repository_unavailable') from None


@contextmanager
def _clean_git(path, head, *, expected_index=None):
    """Use the live objects and index with disposable, filter-free Git config."""
    objects = Path(_git(path, 'rev-parse', '--path-format=absolute', '--git-path', 'objects'))
    index = Path(_git(path, 'rev-parse', '--path-format=absolute', '--git-path', 'index'))
    fmt = _git(path, 'rev-parse', '--show-object-format')
    if fmt not in ('sha1', 'sha256') or not objects.is_dir() or not index.is_absolute():
        raise BotWorkerError('repository_unavailable')
    if expected_index is not None and (index.resolve() != expected_index or os.path.lexists(index)):
        raise BotWorkerError('worker_path_conflict')
    with tempfile.TemporaryDirectory(prefix='sma-worker-git-') as temporary:
        clean = Path(temporary)
        _git(clean, 'init', '--bare', '--object-format=' + fmt, '--template=')
        environment = {'GIT_OBJECT_DIRECTORY': str(objects), 'GIT_INDEX_FILE': str(index)}
        _git(clean, 'update-ref', '--no-deref', 'HEAD', head, extra_env=environment)

        def run(*args, limit=16384):
            return _git(clean, '--git-dir=.', '--work-tree=' + str(path),
                        '-c', 'core.symlinks=false', *args, extra_env=environment, limit=limit)

        yield run


def _prepare(repo):
    path, head = _repository(repo)
    with _clean_git(path, head) as git:
        dirty = bool(git('status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=all'))
    return path, head, dirty


def _materialize(state_dir, worker):
    repo, head = _repository(worker['repo'])
    target = Path(worker['worktree_path'])
    parent = state_dir / 'worktrees'
    _directory(parent)
    parent.mkdir(parents=True, exist_ok=True)
    _directory(parent, required=True)
    if (target.parent != parent or target.name != worker['worker_id'] or os.path.lexists(target)
            or not _BRANCH.fullmatch(worker['branch']) or not _COMMIT.fullmatch(worker['base_commit'])):
        raise BotWorkerError('worker_path_conflict')
    if head != worker['base_commit']:
        raise BotWorkerError('repository_changed')
    common = Path(_git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')).resolve()
    _git(repo, 'worktree', 'add', '--no-checkout', '--no-track',
         '-b', worker['branch'], '--', target, head)
    _directory(target, required=True)
    expected_index = common / 'worktrees' / worker['worker_id'] / 'index'
    with _clean_git(target, head, expected_index=expected_index) as git:
        git('read-tree', '--reset', '-u', head)


def _inspect(worktree, head):
    with _clean_git(worktree, head) as git:
        status = git('status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=all')
        diff = git('diff', '--no-ext-diff', '--no-textconv', '--no-color', '--ignore-submodules=all',
                   head, '--', limit=32768)
    return {'status': status, 'diff': diff}


class WorkerService:
    def __init__(self, store, bots, state_dir, *, launch, is_live, set_controller=None, max_workers=3,
                 journal_store=None):
        if type(max_workers) is not int or not 1 <= max_workers <= 20:
            raise ValueError('invalid worker limit')
        self.store = store
        self.bots = bots
        self.state_dir = Path(state_dir).absolute()
        self.max_workers = max_workers
        self._launch = launch
        self._is_live = is_live
        self._set_controller = set_controller
        self._journal_store = journal_store
        self._launches = set()
        self._controls = asyncio.Lock()
        self._closed = False

    async def dispatch(self, owner, action, params):
        if self._closed:
            raise BotWorkerError('worker_unavailable')
        if not isinstance(params, dict):
            raise BotWorkerError()
        optional = {'start': {'context_revision'}, 'dialogue': {'cursor'}}
        keys = set(params) - optional.get(action, set())
        if (keys != _SCHEMA.get(action) and
                not (action == 'inspect' and set(params) in ({'worker_id'}, {'work_item_id'}))):
            raise BotWorkerError('approval_required' if action == 'start' and 'approved' not in params else 'invalid_request')
        if action == 'list':
            result = await asyncio.to_thread(lambda: {'bots': self.bots.list(owner),
                'work_items': self.store.list_work_items(owner), 'workers': self.store.list_workers(owner)})
            if self._journal_store is not None:
                result['dialogue_supported'] = True
            return result
        if action == 'create_bot':
            return {'bot': await asyncio.to_thread(self.bots.create, owner, **params)}
        if action == 'propose':
            def load_context():
                context = self.bots.context(owner, params['bot_id'])
                worker_prompt(params['task'], context)
                return context

            item = await asyncio.to_thread(self.store.propose, owner, **params, load_context=load_context)
            return {'work_item': item}
        if action == 'start':
            if params['approved'] is not True:
                raise BotWorkerError('approval_required')
            return {'worker': await self._start(owner, params['work_item_id'], params['nonce'],
                                                params.get('context_revision'))}
        if action in ('take_control', 'relinquish'):
            return {'worker': await self._control(owner, **params,
                                                   controller='user' if action == 'take_control' else 'bot')}
        if action == 'dialogue':
            return await asyncio.to_thread(self._dialogue, owner, params['work_item_id'], params.get('cursor'))
        if 'work_item_id' in params:
            return {'work_item': await asyncio.to_thread(self.store.get_work_item, owner, params['work_item_id'])}
        worker = await asyncio.to_thread(self.store.get_worker, owner, params['worker_id'])
        if not Path(worker['worktree_path']).is_dir():
            raise BotWorkerError('worktree_unavailable')
        return {'worker': worker, 'git': await asyncio.to_thread(
            _inspect, Path(worker['worktree_path']), worker['base_commit'])}

    def _dialogue(self, owner, work_item_id, cursor):
        item = self.store.get_work_item(owner, work_item_id)
        worker = self.store.worker_for_item(owner, work_item_id)
        reply = {'work_item': item, 'messages': [], 'next_cursor': None,
                 'worker_status': worker['status'] if worker else None}
        if worker is None or not worker['target'] or self._journal_store is None:
            return reply
        try:
            page = self._journal_store.read_page(owner, worker['journal_id'], cursor=cursor,
                                                 limit=12, projection='conversation')
            if any(page['journal'].get(key) != worker[key] for key in TARGET):
                raise JournalError('stale_target')
        except JournalError:
            return {**reply, 'journal_unavailable': True}
        events = page['events']
        task_digest = hashlib.sha256(item['task'].encode('utf-8')).hexdigest()
        if cursor is None and events and events[0]['kind'] == 'user_input' and events[0]['content_sha256'] == task_digest:
            events = events[1:]
        return {**reply, 'next_cursor': page['next_cursor'],
                'messages': [{'kind': event['kind'], 'preview': event['preview'],
                              'truncated': len(event['preview'].encode('utf-8')) < event['content_bytes']}
                             for event in events]}

    async def _start(self, owner, work_item_id, nonce, context_revision=None):
        item = await asyncio.to_thread(self.store.get_work_item, owner, work_item_id)
        context = item.get('bot_context')
        if context_revision != (context['revision'] if context is not None else None):
            raise BotWorkerError('context_review_required')
        prior = await asyncio.to_thread(self.store.find_reserved_worker, owner, nonce, work_item_id)
        if prior is not None:
            return prior
        bot = await asyncio.to_thread(self.bots.get, owner, item['bot_id'])
        if bot['provider'] != 'codex':
            raise BotWorkerError('worker_policy_unsupported')
        repo, head, dirty = await asyncio.to_thread(_prepare, bot['repo'])
        job = asyncio.create_task(self._reserve_and_launch(owner, item, bot, nonce, repo, head, dirty,
                                                           context_revision=context_revision))
        self._launches.add(job)

        def finished(task):
            self._launches.discard(task)
            if not task.cancelled():
                task.exception()

        job.add_done_callback(finished)
        return await asyncio.shield(job)

    async def _reserve_and_launch(self, owner, item, bot, nonce, repo, head, dirty, *, context_revision):
        worker, fresh = await asyncio.to_thread(self.store.reserve_worker, owner, item['work_item_id'], nonce,
            repo=repo, base_commit=head, state_dir=self.state_dir, limit=self.max_workers,
            context_revision=context_revision)
        if not fresh:
            return worker
        worker_id = worker['worker_id']
        if dirty:
            worker = await asyncio.to_thread(self.store.update_worker, owner, worker_id, warning='repository_dirty')
        try:
            await asyncio.to_thread(_materialize, self.state_dir, worker)
        except BotWorkerError as error:
            return await self.report(owner, worker_id, 'failed', error=error.code)
        try:
            if 'bot_context' in item:
                bot = {**bot, 'context': item['bot_context']}
            launch = await self._launch(owner, worker, bot, item['task'])
            target = {key: launch[key] for key in TARGET}
        except (KeyError, RuntimeError, OSError, JournalError):
            return await self.report(owner, worker_id, 'unverifiable', error='worker_launch_unconfirmed')
        current = await asyncio.to_thread(self.store.get_worker, owner, worker_id)
        if current['target']:
            # The real driver has already attached and reports state transitions.
            return current
        return await self.report(owner, worker_id, 'running', target=target,
                                 provider_request_sent=launch.get('provider_request_sent') is True)

    async def report(self, owner, worker_id, status, **fields):
        try:
            return await asyncio.to_thread(self.store.update_worker, owner, worker_id, status=status, **fields)
        except RuntimeStoreError as error:
            if error.code != 'invalid_transition':
                raise
            return await asyncio.to_thread(self.store.get_worker, owner, worker_id)

    async def _control(self, owner, worker_id, nonce, controller):
        async with self._controls:
            before = await asyncio.to_thread(self.store.get_worker, owner, worker_id)
            if not self._is_live(before):
                raise BotWorkerError('worker_not_live')
            after = await asyncio.to_thread(self.store.take_control, owner, worker_id, nonce, controller)
            if self._set_controller is not None and after['controller_revision'] != before['controller_revision']:
                self._set_controller(after, after['controller_owner'])
            return after

    async def aclose(self):
        self._closed = True
        if self._launches:
            await asyncio.gather(*tuple(self._launches), return_exceptions=True)
