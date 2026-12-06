"""Durable WorkItem, Worker attempt, and nonce records for one daemon."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
from pathlib import Path
import sqlite3
import stat
import time
import uuid

from .conversation_contract import JournalError, canonical_json, checked_id
from .conversation_sources import private_directory, private_file
from .runtime_state import TARGET


_LIST_LIMIT = 50
_TITLE_MAX_CHARS = 200
_TASK_MAX_BYTES = 64 * 1024
_PENDING_APPROVAL = 'awaiting_approval'
_PENDING_CONTEXT_APPROVAL = 'awaiting_context_approval'
_TERMINAL = frozenset({'completed', 'failed', 'cancelled'})
_CONTROLLED = frozenset({'starting', 'running', 'waiting_user'})
_WORK_ITEM_STATUS = {'starting': 'queued', 'unverifiable': 'waiting_user'}
_WORKER_TRANSITIONS = {
    'starting': frozenset({'running', 'waiting_user', 'unverifiable'}) | _TERMINAL,
    'running': frozenset({'waiting_user', 'unverifiable'}) | _TERMINAL,
    'waiting_user': frozenset({'running', 'unverifiable'}) | _TERMINAL,
    'unverifiable': _TERMINAL,
}
_WORKER_FIELDS = frozenset((*TARGET, 'status', 'warning', 'error', 'provider_request_sent', 'target'))
_WORKER_LIST_OMIT = {'repo', 'base_commit', 'worktree_path', 'error'}
_ASSISTANT_ANSWER_AGE = 86400


class RuntimeStoreError(ValueError):
    def __init__(self, code='invalid_request'):
        super().__init__(code)
        self.code = code


def _id(value):
    try:
        return checked_id(value)
    except JournalError:
        raise RuntimeStoreError() from None


def _text(value, maximum, *, multiline=False):
    if not isinstance(value, str) or not value.strip():
        raise RuntimeStoreError()
    try:
        size = len(value.encode('utf-8'))
    except UnicodeEncodeError:
        raise RuntimeStoreError() from None
    if size > maximum or any((ord(char) < 32 or ord(char) == 127)
                             and not (multiline and char in '\n\r\t') for char in value):
        raise RuntimeStoreError()
    return value


def _project_work_item(row, *, full=True):
    excluded = {'owner'} if full else {'owner', 'task'}
    item = {key: row[key] for key in row.keys() if key not in excluded}
    if item['status'] == _PENDING_CONTEXT_APPROVAL:
        item['status'] = _PENDING_APPROVAL
    return item


def _project_worker(row, *, full=True):
    excluded = {'owner'} if full else {'owner'} | _WORKER_LIST_OMIT
    worker = {key: row[key] for key in row.keys() if key not in excluded}
    worker['provider_request_sent'] = bool(worker['provider_request_sent'])
    target = {key: worker[key] for key in TARGET if worker[key] is not None}
    worker['target'] = target or None
    return worker


class RuntimeStore:
    """Persist intent and state in one transaction before the caller starts Git or PTY."""

    def __init__(self, directory: Path | str):
        try:
            self.path = private_directory(directory) / 'runtime.sqlite3'
            with self._connection() as db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS work_items (
                        owner TEXT NOT NULL,
                        work_item_id TEXT NOT NULL,
                        bot_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        task TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        PRIMARY KEY(owner, work_item_id)
                    );
                    CREATE TABLE IF NOT EXISTS workers (
                        owner TEXT NOT NULL,
                        worker_id TEXT PRIMARY KEY,
                        bot_id TEXT NOT NULL,
                        work_item_id TEXT NOT NULL,
                        attempt_id TEXT NOT NULL UNIQUE,
                        repo TEXT NOT NULL,
                        base_commit TEXT NOT NULL,
                        branch TEXT NOT NULL,
                        worktree_path TEXT NOT NULL,
                        window_id TEXT,
                        session_id TEXT,
                        journal_id TEXT,
                        process_generation TEXT,
                        controller_owner TEXT NOT NULL DEFAULT 'bot',
                        controller_revision INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL,
                        provider_request_sent INTEGER NOT NULL DEFAULT 0,
                        warning TEXT,
                        error TEXT,
                        created_at REAL NOT NULL,
                        UNIQUE(owner, work_item_id),
                        FOREIGN KEY(owner, work_item_id) REFERENCES work_items(owner, work_item_id)
                    );
                    CREATE TABLE IF NOT EXISTS work_item_bot_context (
                        owner TEXT NOT NULL,
                        work_item_id TEXT NOT NULL,
                        revision TEXT NOT NULL,
                        soul TEXT NOT NULL,
                        memory TEXT NOT NULL,
                        PRIMARY KEY(owner, work_item_id),
                        FOREIGN KEY(owner, work_item_id) REFERENCES work_items(owner, work_item_id)
                    );
                    CREATE TABLE IF NOT EXISTS intents (
                        owner TEXT NOT NULL,
                        nonce TEXT NOT NULL,
                        action TEXT NOT NULL,
                        payload_digest TEXT NOT NULL,
                        record_id TEXT NOT NULL,
                        PRIMARY KEY(owner, nonce)
                    );
                    CREATE INDEX IF NOT EXISTS work_items_recent ON work_items(owner, created_at DESC);
                    CREATE INDEX IF NOT EXISTS workers_recent ON workers(owner, created_at DESC);
                    CREATE INDEX IF NOT EXISTS workers_status ON workers(status);
                ''')
                # Normalize pending records created by earlier context-enabled
                # candidates. A rolled-back Worker cannot approve this status.
                db.execute('''UPDATE work_items SET status=? WHERE status=? AND EXISTS (
                       SELECT 1 FROM work_item_bot_context AS context
                       WHERE context.owner=work_items.owner AND context.work_item_id=work_items.work_item_id)''',
                           (_PENDING_CONTEXT_APPROVAL, _PENDING_APPROVAL))
            private_file(self.path)
        except (JournalError, OSError):
            raise RuntimeStoreError('storage_unavailable') from None

    @contextmanager
    def _connection(self, *, write=False):
        try:
            for path in (self.path, *(self.path.with_name(self.path.name + suffix)
                                      for suffix in ('-journal', '-wal', '-shm'))):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or getattr(info, 'st_file_attributes', 0) & 0x400):
                    raise RuntimeStoreError('storage_unavailable')
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('PRAGMA synchronous=FULL')
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        except (OSError, sqlite3.Error):
            raise RuntimeStoreError('storage_unavailable') from None

    @staticmethod
    def _row(db, table, owner, record_id):
        id_column = 'work_item_id' if table == 'work_items' else 'worker_id'
        row = db.execute(f'SELECT * FROM {table} WHERE owner=? AND {id_column}=?', (owner, record_id)).fetchone()
        if row is None:
            raise RuntimeStoreError('not_found')
        return row

    @staticmethod
    def _intent(db, owner, nonce, action, payload):
        digest = hashlib.sha256(canonical_json(payload)).hexdigest()
        row = db.execute('SELECT action, payload_digest, record_id FROM intents WHERE owner=? AND nonce=?',
                         (owner, nonce)).fetchone()
        if row and (row['action'], row['payload_digest']) != (action, digest):
            raise RuntimeStoreError('nonce_conflict')
        return row['record_id'] if row else None, digest

    @staticmethod
    def _remember(db, owner, nonce, action, digest, record_id):
        db.execute('INSERT INTO intents(owner,nonce,action,payload_digest,record_id) VALUES (?,?,?,?,?)',
                   (owner, nonce, action, digest, record_id))

    def list_work_items(self, owner):
        with self._connection() as db:
            rows = db.execute('''SELECT * FROM work_items WHERE owner=? ORDER BY
                status IN ('queued','running','waiting_user') DESC, created_at DESC, work_item_id DESC LIMIT ?''',
                              (_text(owner, 512), _LIST_LIMIT))
            return [_project_work_item(row, full=False) for row in rows]

    def start_analysis_storage(self):
        # Additive schema, opened only by the opt-in coordinator.
        with self._connection(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS coordinator_requests (
                owner TEXT NOT NULL, request_id TEXT NOT NULL,
                revision INTEGER NOT NULL, status TEXT NOT NULL, epoch TEXT NOT NULL,
                created_at REAL NOT NULL, finished_at REAL,
                provider TEXT, model TEXT, assistant_answer TEXT, assistant_question TEXT,
                PRIMARY KEY(owner, request_id))''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(coordinator_requests)')}
            if 'provider' not in columns:
                db.execute('ALTER TABLE coordinator_requests ADD COLUMN provider TEXT')
            if 'model' not in columns:
                db.execute('ALTER TABLE coordinator_requests ADD COLUMN model TEXT')
            if 'assistant_answer' not in columns:
                db.execute('ALTER TABLE coordinator_requests ADD COLUMN assistant_answer TEXT')
            if 'assistant_question' not in columns:
                db.execute('ALTER TABLE coordinator_requests ADD COLUMN assistant_question TEXT')
            self._prune_analysis(db, time.time())

    @staticmethod
    def _prune_analysis(db, now):
        cutoff = now - 7 * 86400
        db.execute('''UPDATE coordinator_requests SET assistant_answer=NULL, assistant_question=NULL
            WHERE (assistant_answer IS NOT NULL OR assistant_question IS NOT NULL)
            AND COALESCE(finished_at, created_at) < ?''', (now - _ASSISTANT_ANSWER_AGE,))
        db.execute("""DELETE FROM intents WHERE action='coordinator' AND (owner, record_id) IN (
            SELECT owner, request_id FROM coordinator_requests WHERE created_at < ?)""", (cutoff,))
        db.execute('DELETE FROM coordinator_requests WHERE created_at < ?', (cutoff,))
        db.execute("""DELETE FROM intents WHERE action='coordinator' AND NOT EXISTS (
            SELECT 1 FROM coordinator_requests AS request
            WHERE request.owner=intents.owner AND request.request_id=intents.record_id)""")
        count = db.execute("SELECT COUNT(*) FROM intents WHERE action='coordinator'").fetchone()[0]
        if count >= 2048:
            excess = count - 1536
            victims = db.execute("""SELECT owner, request_id FROM coordinator_requests
                WHERE status != 'queued'
                ORDER BY (assistant_question IS NOT NULL) ASC, COALESCE(finished_at, created_at) ASC, created_at ASC
                LIMIT ?""", (excess,)).fetchall()
            if victims:
                pairs = [(row['owner'], row['request_id']) for row in victims]
                db.executemany("DELETE FROM intents WHERE action='coordinator' AND owner=? AND record_id=?", pairs)
                db.executemany('DELETE FROM coordinator_requests WHERE owner=? AND request_id=?', pairs)

    def analysis_intent(self, owner, nonce, payload, request_id, epoch, *, profile, reuse=None, assistant_question=None):
        now = time.time()
        if assistant_question is not None:
            assistant_question = _text(assistant_question, 4000, multiline=True)
        with self._connection(write=True) as db:
            self._prune_analysis(db, now)
            previous, checksum = self._intent(db, owner, nonce, 'coordinator', payload)
            if previous:
                return previous
            if db.execute("SELECT COUNT(*) FROM intents WHERE action='coordinator'").fetchone()[0] >= 2048:
                raise RuntimeStoreError('analysis_limit')
            if reuse is not None:
                self._remember(db, owner, nonce, 'coordinator', checksum, reuse)
                return reuse
            db.execute('''INSERT INTO coordinator_requests
                (owner, request_id, revision, status, epoch, created_at, provider, model, assistant_question)
                VALUES (?,?,?,?,?,?,?,?,?)''',
                       (owner, request_id, payload['revision'], 'queued', epoch, now,
                        profile['provider'], profile['model'], assistant_question))
            self._remember(db, owner, nonce, 'coordinator', checksum, request_id)
            return None

    def analysis_replay(self, owner, nonce, payload):
        with self._connection() as db:
            row = db.execute('''SELECT intent.action, request.created_at FROM intents AS intent
                LEFT JOIN coordinator_requests AS request
                ON request.owner=intent.owner AND request.request_id=intent.record_id
                WHERE intent.owner=? AND intent.nonce=?''', (owner, nonce)).fetchone()
            if row is None or (row['action'] == 'coordinator' and row['created_at'] is not None
                               and row['created_at'] < time.time() - 7 * 86400):
                return None
            return self._intent(db, owner, nonce, 'coordinator', payload)[0]

    def analysis_status(self, owner, request_id=None, *, recover_answer=False):
        with self._connection() as db:
            now = time.time()
            query = 'SELECT request_id, revision, status, epoch, created_at, finished_at, provider, model'
            args = ()
            if recover_answer:
                query += ', CASE WHEN finished_at>=? THEN assistant_answer END AS assistant_answer'
                args += (now - _ASSISTANT_ANSWER_AGE,)
            query += ' FROM coordinator_requests WHERE owner=? AND created_at>=?'
            args += (owner, now - 7 * 86400)
            if request_id is not None:
                query += ' AND request_id=?'
                args += (request_id,)
            row = db.execute(query + ' ORDER BY created_at DESC LIMIT 1', args).fetchone()
            return dict(row) if row else None

    def analysis_for_nonce(self, owner, nonce):
        with self._connection() as db:
            row = db.execute('''SELECT request.request_id FROM coordinator_requests AS request
                JOIN intents AS intent ON intent.owner=request.owner AND intent.record_id=request.request_id
                WHERE request.owner=? AND intent.nonce=? AND intent.action='coordinator' AND request.created_at>=?''',
                             (owner, nonce, time.time() - 7 * 86400)).fetchone()
            return row['request_id'] if row else None

    def finish_analysis(self, owner, request_id, status, finished_at, *, assistant_answer=None):
        if assistant_answer is not None:
            if status != 'ready':
                raise RuntimeStoreError()
            assistant_answer = _text(assistant_answer, 7200, multiline=True)
        with self._connection(write=True) as db:
            db.execute('''UPDATE coordinator_requests SET status=?, finished_at=?, assistant_answer=?,
                assistant_question=CASE WHEN ? IS NULL THEN NULL ELSE assistant_question END
                WHERE owner=? AND request_id=? AND status='queued' ''',
                       (status, finished_at, assistant_answer, assistant_answer, owner, request_id))

    def assistant_history(self, owner):
        with self._connection() as db:
            rows = db.execute('''SELECT request_id, assistant_question AS question, assistant_answer AS answer,
                provider, model FROM coordinator_requests WHERE owner=? AND status='ready' AND finished_at>=?
                AND assistant_question IS NOT NULL AND assistant_answer IS NOT NULL
                ORDER BY finished_at DESC, request_id DESC LIMIT 32''', (owner, time.time() - _ASSISTANT_ANSWER_AGE))
            window = []
            size = 0
            for row in rows:
                turn = dict(row)
                size += len(canonical_json(turn)) + 1
                if size > 96 * 1024:
                    break
                window.append(turn)
            return list(reversed(window))

    def clear_assistant_history(self, owner):
        with self._connection(write=True) as db:
            db.execute('''UPDATE coordinator_requests SET assistant_question=NULL, assistant_answer=NULL
                WHERE owner=? AND assistant_question IS NOT NULL''', (owner,))

    def list_workers(self, owner):
        with self._connection() as db:
            rows = db.execute('''SELECT * FROM workers WHERE owner=? ORDER BY
                status IN ('starting','running','waiting_user','unverifiable') DESC,
                created_at DESC, worker_id DESC LIMIT ?''', (_text(owner, 512), _LIST_LIMIT))
            return [_project_worker(row, full=False) for row in rows]

    def get_work_item(self, owner, work_item_id):
        with self._connection() as db:
            return self._work_item(db, _text(owner, 512), _id(work_item_id))

    def _work_item(self, db, owner, work_item_id):
        item = _project_work_item(self._row(db, 'work_items', owner, work_item_id))
        context = db.execute('''SELECT revision,soul,memory FROM work_item_bot_context
                                WHERE owner=? AND work_item_id=?''', (owner, work_item_id)).fetchone()
        if context is not None:
            item['bot_context'] = dict(context)
        return item

    def worker_for_item(self, owner, work_item_id):
        with self._connection() as db:
            row = db.execute('SELECT * FROM workers WHERE owner=? AND work_item_id=?',
                             (_text(owner, 512), _id(work_item_id))).fetchone()
            return _project_worker(row) if row is not None else None

    def get_worker(self, owner, worker_id):
        with self._connection() as db:
            return _project_worker(self._row(db, 'workers', _text(owner, 512), _id(worker_id)))

    def propose(self, owner, bot_id, title, task, nonce, *, load_context=None):
        owner, bot_id, nonce = _text(owner, 512), _id(bot_id), _id(nonce)
        title = _text(title, 4 * _TITLE_MAX_CHARS)
        if len(title) > _TITLE_MAX_CHARS:
            raise RuntimeStoreError()
        task = _text(task, _TASK_MAX_BYTES, multiline=True)
        with self._connection(write=True) as db:
            work_item_id, digest = self._intent(db, owner, nonce, 'propose', [bot_id, title, task])
            if work_item_id is None:
                context = load_context() if load_context is not None else None
                work_item_id = uuid.uuid4().hex
                status = _PENDING_CONTEXT_APPROVAL if context is not None else _PENDING_APPROVAL
                db.execute('''INSERT INTO work_items(owner,work_item_id,bot_id,title,task,status,created_at)
                    VALUES (?,?,?,?,?,?,?)''', (owner, work_item_id, bot_id, title, task, status, time.time()))
                if context is not None:
                    db.execute('''INSERT INTO work_item_bot_context(owner,work_item_id,revision,soul,memory)
                                  VALUES (?,?,?,?,?)''', (owner, work_item_id, context['revision'],
                                                         context['soul'], context['memory']))
                self._remember(db, owner, nonce, 'propose', digest, work_item_id)
            return self._work_item(db, owner, work_item_id)

    def find_reserved_worker(self, owner, nonce, work_item_id):
        owner, nonce, work_item_id = _text(owner, 512), _id(nonce), _id(work_item_id)
        with self._connection() as db:
            worker_id, _ = self._intent(db, owner, nonce, 'start_worker', [work_item_id])
            if worker_id is not None:
                return _project_worker(self._row(db, 'workers', owner, worker_id))
        return None

    def reserve_worker(self, owner, work_item_id, nonce, *, repo, base_commit, state_dir, limit=3,
                       context_revision=None):
        owner, work_item_id, nonce = _text(owner, 512), _id(work_item_id), _id(nonce)
        with self._connection(write=True) as db:
            item = self._row(db, 'work_items', owner, work_item_id)
            context = db.execute('SELECT revision FROM work_item_bot_context WHERE owner=? AND work_item_id=?',
                                 (owner, work_item_id)).fetchone()
            if context_revision != (context['revision'] if context is not None else None):
                raise RuntimeStoreError('context_review_required')
            # Repo and revision come from the host after explicit approval. A retry
            # identifies that approval even if the repo has since changed or moved.
            worker_id, digest = self._intent(db, owner, nonce, 'start_worker', [work_item_id])
            if worker_id is not None:
                return _project_worker(self._row(db, 'workers', owner, worker_id)), False
            if db.execute('SELECT 1 FROM workers WHERE owner=? AND work_item_id=?', (owner, work_item_id)).fetchone():
                raise RuntimeStoreError('worker_exists')
            expected_status = _PENDING_CONTEXT_APPROVAL if context is not None else _PENDING_APPROVAL
            if item['status'] != expected_status:
                raise RuntimeStoreError('invalid_transition')
            if type(limit) is not int or limit < 1:
                raise RuntimeStoreError()
            if db.execute('''SELECT COUNT(*) FROM workers
                    WHERE status IN ('starting','running','waiting_user','unverifiable')''').fetchone()[0] >= limit:
                raise RuntimeStoreError('worker_limit')

            worker_id, attempt_id = uuid.uuid4().hex, uuid.uuid4().hex
            branch = 'sma-worker/' + worker_id
            worktree_path = str(Path(state_dir).absolute() / 'worktrees' / worker_id)
            db.execute('''INSERT INTO workers(owner,worker_id,bot_id,work_item_id,attempt_id,repo,base_commit,
                branch,worktree_path,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,'starting',?)''',
                       (owner, worker_id, item['bot_id'], work_item_id, attempt_id, str(repo), _id(base_commit),
                        branch, worktree_path, time.time()))
            self._remember(db, owner, nonce, 'start_worker', digest, worker_id)
            db.execute("UPDATE work_items SET status='queued' WHERE owner=? AND work_item_id=?", (owner, work_item_id))
            return _project_worker(self._row(db, 'workers', owner, worker_id)), True

    def update_worker(self, owner, worker_id, *, expected_status=None, **changes):
        owner, worker_id = _text(owner, 512), _id(worker_id)
        if changes.keys() - _WORKER_FIELDS:
            raise RuntimeStoreError()
        with self._connection(write=True) as db:
            current = self._row(db, 'workers', owner, worker_id)
            if expected_status is not None and expected_status != current['status']:
                return _project_worker(current)

            target = changes.pop('target', None)
            if target is not None:
                if not isinstance(target, dict) or target.keys() - set(TARGET):
                    raise RuntimeStoreError()
                for key, value in target.items():
                    if changes.setdefault(key, value) != value:
                        raise RuntimeStoreError('target_conflict')
            for key in changes.keys() & set(TARGET):
                value = changes[key]
                if value is not None:
                    _id(value)
                if current[key] is not None and value != current[key]:
                    raise RuntimeStoreError('target_conflict')
            for key in changes.keys() & {'warning', 'error'}:
                if changes[key] is not None:
                    _text(changes[key], 512)
            if 'provider_request_sent' in changes:
                if type(changes['provider_request_sent']) is not bool:
                    raise RuntimeStoreError()
                changes['provider_request_sent'] = current['provider_request_sent'] or changes['provider_request_sent']

            status = changes.get('status', current['status'])
            if not isinstance(status, str) or (status != current['status']
                    and status not in _WORKER_TRANSITIONS.get(current['status'], ())):
                raise RuntimeStoreError('invalid_transition')
            if not changes:
                return _project_worker(current)

            assignments = ', '.join(f'{key}=?' for key in changes)
            db.execute(f'UPDATE workers SET {assignments} WHERE owner=? AND worker_id=?',
                       (*changes.values(), owner, worker_id))
            if status != current['status']:
                db.execute('UPDATE work_items SET status=? WHERE owner=? AND work_item_id=?',
                           (_WORK_ITEM_STATUS.get(status, status), owner, current['work_item_id']))
            return _project_worker(self._row(db, 'workers', owner, worker_id))

    def take_control(self, owner, worker_id, nonce, controller_owner):
        owner, worker_id, nonce = _text(owner, 512), _id(worker_id), _id(nonce)
        if controller_owner not in ('user', 'bot'):
            raise RuntimeStoreError()
        with self._connection(write=True) as db:
            worker = self._row(db, 'workers', owner, worker_id)
            previous, digest = self._intent(db, owner, nonce, 'take_control', [worker_id, controller_owner])
            if previous is not None:
                return _project_worker(worker)
            if worker['status'] not in _CONTROLLED:
                raise RuntimeStoreError('invalid_transition')
            if worker['controller_owner'] != controller_owner:
                db.execute('''UPDATE workers SET controller_owner=?, controller_revision=controller_revision+1
                    WHERE owner=? AND worker_id=?''', (controller_owner, owner, worker_id))
            self._remember(db, owner, nonce, 'take_control', digest, worker_id)
            return _project_worker(self._row(db, 'workers', owner, worker_id))

    def recover_unverifiable(self):
        """Call during daemon bootstrap when prior process identities cannot be proven live."""
        with self._connection(write=True) as db:
            db.execute('''UPDATE work_items SET status='waiting_user' WHERE (owner, work_item_id) IN
                (SELECT owner, work_item_id FROM workers WHERE status IN ('starting','running','waiting_user'))''')
            db.execute('''UPDATE workers SET status='unverifiable'
                WHERE status IN ('starting','running','waiting_user')''')
