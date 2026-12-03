"""Private, bounded storage for the cockpit's local journal-derived feed."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import time
from urllib.parse import urlsplit

from .conversation_contract import JournalError, canonical_json, checked_id, checked_integer
from .conversation_sources import check_private_file, private_directory, private_file


_MESSAGE_LIMIT = 512
_STREAM_LIMIT = 4096
_READ_LIMIT = _MESSAGE_LIMIT * 64
_SUGGESTION_LIMIT = _MESSAGE_LIMIT * 16
_AUTO_OWNER_LIMIT = 64
_PAGE_LIMIT = 100
_PAGE_BYTES = 128 * 1024
_TEXT_LIMIT = 2048
_CHECKPOINT_LIMIT = 16
_CHECKPOINT_BYTES = 512 * 1024
_CHECKPOINT_JOURNALS = 128
_CHECKPOINT_FIELDS = frozenset({'version', 'source_id', 'host_installation_id', 'journals', 'next_index', 'archive_index'})
_CHECKPOINT_JOURNAL_FIELDS = frozenset({'journal_id', 'window_id', 'session_id', 'generation', 'window',
                                        'cursor', 'seq', 'notice', 'archive_until'})
_DATABASE = 'cockpit-feed.sqlite3'
_SIDECARS = ('-journal', '-wal', '-shm')
_MIGRATION_TIMEOUT = 10
_SAFE_TIMESTAMP = 253402300799
_FIELDS = frozenset({'source_id', 'host_installation_id', 'journal_id', 'seq', 'event_id', 'kind', 'state',
                     'text', 'timestamp', 'machine', 'window', 'window_id', 'session_id', 'generation', 'endpoint', 'room'})
_MESSAGE_ID = re.compile(r'feed-[a-f0-9]{64}')
_TURN_STATES = frozenset({'turn_failed', 'turn_interrupted', 'turn_blocked'})
_AUTO_FEEDBACK = frozenset({'running', 'failed', 'interrupted'})
_SELECT_MESSAGE = '''SELECT m.id, m.payload, r.message_id IS NOT NULL AS is_read,
                            s.text AS suggestion_text, s.provider, s.model, c.status AS auto_status
                       FROM feed_messages AS m
                       LEFT JOIN feed_reads AS r ON r.owner=? AND r.message_id=m.id
                       LEFT JOIN feed_suggestions AS s ON s.owner=? AND s.message_id=m.id
                       LEFT JOIN feed_auto_claims AS c ON c.owner=? AND c.message_id=m.id'''
_VISIBLE_SOURCES = '''WITH visible_sources(source_id, endpoint, room, host) AS MATERIALIZED (
    SELECT json_extract(value,'$[0]'), json_extract(value,'$[1]'),
           json_extract(value,'$[2]'), json_extract(value,'$[3]') FROM json_each(?)
)'''
# Match the feed's primary-route fallback and stricter installation pin on mirrors.
_VISIBLE_MESSAGE = '''EXISTS (SELECT 1 FROM visible_sources AS v
    WHERE (v.host IS NULL OR v.host=m.host) AND (
        (v.source_id=json_extract(m.payload,'$.source_id')
         AND v.endpoint=json_extract(m.payload,'$.endpoint') AND v.room=json_extract(m.payload,'$.room'))
        OR (v.host=m.host AND EXISTS (SELECT 1 FROM feed_message_routes AS route
            WHERE route.message_id=m.id AND route.source_id=v.source_id
              AND route.endpoint=v.endpoint AND route.room=v.room))
    )
)'''
_MATCH_ROUTE = '''(json_extract(m.payload,'$.source_id')={source} OR EXISTS (
    SELECT 1 FROM feed_message_routes AS route WHERE route.message_id=m.id AND route.source_id={source}))'''
_AUTO_MATCH = '''FROM feed_auto_settings AS s CROSS JOIN feed_messages AS m
                 WHERE s.owner=? AND s.provider=? AND s.enabled_at=? AND m.kind='final'
                   AND m.timestamp >= s.enabled_at AND m.received_at >= s.enabled_at
                   AND (s.sources IS NULL OR (json_type(s.sources)='array' AND EXISTS (
                       SELECT 1 FROM json_each(s.sources) AS source WHERE {selected}
                   ))) AND NOT EXISTS (
                       SELECT 1 FROM feed_suggestions AS p WHERE p.owner=s.owner AND p.message_id=m.id
                   )'''.format(selected=_MATCH_ROUTE.format(source='source.value'))
_AUTO_CLAIM_EXISTS = 'EXISTS (SELECT 1 FROM feed_auto_claims AS c WHERE c.owner=s.owner AND c.message_id=m.id)'
_AUTO_ELIGIBLE = f'{_AUTO_MATCH} AND NOT {_AUTO_CLAIM_EXISTS}'
_SECRET = re.compile(
    r'\b(?:authorization|cookie|set-cookie)["\']?[ \t]*[:=][ \t]*[^\r\n]+'
    r'|\bBearer[ \t]+[a-z0-9._~+/-]+=*'
    r'|\b(?:api[-_ ]?key|(?:(?:access|refresh|relay)[-_ ]?)?token|password|(?:client[-_ ]?)?secret)'
    r'["\']?[ \t]*[:=][ \t]*(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s,;]+)'
    r'|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[a-z0-9_.-]{8,}'
    r'|\b(?:https?|wss?)://[^\s/@]+:[^\s/@]+@'
    r'|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)',
    re.IGNORECASE,
)


class CockpitFeedError(ValueError):
    def __init__(self, code='invalid_request'):
        super().__init__(code)
        self.code = code


def _checked_text(value, maximum, *, multiline=False):
    if not isinstance(value, str):
        raise CockpitFeedError()
    try:
        size = len(value.encode('utf-8'))
    except UnicodeError:
        raise CockpitFeedError() from None
    if size > maximum or any((ord(char) < 32 or ord(char) == 127)
                             and not (multiline and char in '\n\r\t') for char in value):
        raise CockpitFeedError()
    return value


def _endpoint(value):
    value = _checked_text(value, 512)
    if not value:
        return value
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {'http', 'https', 'ws', 'wss'} or not parts.hostname
                or parts.username is not None or parts.password is not None or parts.port == 0
                or any(char.isspace() or char in '\\?#' for char in value) or _SECRET.search(value)):
            raise ValueError()
    except ValueError:
        raise CockpitFeedError() from None
    return value


def _display(value, incoming_limit, stored_limit, *, multiline=False):
    redacted = _SECRET.sub('[redacted]', _checked_text(value, incoming_limit, multiline=multiline))
    return redacted.encode('utf-8')[:stored_limit].decode('utf-8', 'ignore')


def _stamp(value):
    if type(value) not in (int, float) or not 0 <= value <= _SAFE_TIMESTAMP or not math.isfinite(value):
        raise CockpitFeedError()
    return float(value)


def _message(message):
    if not isinstance(message, dict) or message.keys() != _FIELDS:
        raise CockpitFeedError()
    kind = message['kind']
    if kind not in ('final', 'state'):
        raise CockpitFeedError()
    timestamp = _stamp(message['timestamp'])
    try:
        identity = {key: checked_id(message[key]) for key in ('source_id', 'host_installation_id', 'journal_id', 'event_id')}
        selectors = {key: checked_id(message[key]) if message[key] != '' else ''
                     for key in ('window_id', 'session_id', 'generation')}
        seq = checked_integer(message['seq'], 0 if kind == 'state' else 1)
        state = checked_id(message['state'], 64)
    except JournalError:
        raise CockpitFeedError() from None
    text = _display(message['text'], 64 * 1024, _TEXT_LIMIT, multiline=True)
    if kind == 'state' and state in _TURN_STATES:
        text = ''
    labels = {key: _display(message[key], 512, 512) for key in ('machine', 'window')}
    room = _checked_text(message['room'], 512)
    if _SECRET.search(room):
        raise CockpitFeedError()
    return dict(identity, **selectors, **labels, seq=seq, kind=kind, state=state, text=text,
                timestamp=timestamp, endpoint=_endpoint(message['endpoint']), room=room)


def _owner_digest(owner):
    owner = _checked_text(owner, 512)
    if not owner:
        raise CockpitFeedError()
    return hashlib.sha256(b'cockpit-feed-owner\0' + owner.encode('utf-8')).hexdigest()


def _message_key(value):
    if not isinstance(value, str) or not _MESSAGE_ID.fullmatch(value):
        raise CockpitFeedError()
    return value


def _provider_id(value):
    try:
        vendor = checked_id(value, 64)
    except JournalError:
        raise CockpitFeedError() from None
    if _SECRET.search(vendor):
        raise CockpitFeedError()
    return vendor


def _model_label(value):
    model = _checked_text(value, 128)
    if not model.strip() or _SECRET.search(model):
        raise CockpitFeedError()
    return model


def _suggestion(text, provider):
    if not isinstance(provider, dict) or provider.keys() != {'provider', 'model'}:
        raise CockpitFeedError()
    vendor = _provider_id(provider['provider'])
    model = _model_label(provider['model'])
    text = _display(text, 64 * 1024, _TEXT_LIMIT, multiline=True)
    if not text.strip():
        raise CockpitFeedError()
    return text, vendor, model


def _checkpoint_source(value):
    try:
        return checked_id(value)
    except JournalError:
        raise CockpitFeedError() from None


def _automatic_sources(sources):
    if not isinstance(sources, list) or not 1 <= len(sources) <= _CHECKPOINT_LIMIT:
        raise CockpitFeedError()
    selected = sorted({_checkpoint_source(source) for source in sources})
    if len(selected) != len(sources):
        raise CockpitFeedError()
    return selected


def _restrict_migrated_automatic_settings(db, previous_source_ids):
    columns = {row[1] for row in db.execute('PRAGMA table_info(feed_auto_settings)')}
    for field in ('model', 'sources'):
        if field not in columns:
            db.execute(f'ALTER TABLE feed_auto_settings ADD COLUMN {field} TEXT')
    policies = db.execute('SELECT owner, provider, model, enabled_at, sources FROM feed_auto_settings '
                          'WHERE provider IS NOT NULL').fetchall()
    for owner, provider, model, enabled_at, scope in policies:
        try:
            selected = _automatic_sources(json.loads(scope))
            _provider_id(provider)
            _model_label(model)
            _stamp(enabled_at)
        except (TypeError, ValueError, RecursionError):
            selected = []
        # An unscoped policy would gain sources in the expanded feed.
        if selected and previous_source_ids.issuperset(selected):
            continue
        db.execute('UPDATE feed_auto_settings SET provider=NULL, model=NULL, sources=NULL WHERE owner=?', (owner,))


def _checkpoint_json(source_id, payload):
    if (not isinstance(payload, dict) or payload.keys() != _CHECKPOINT_FIELDS
            or type(payload['version']) is not int or payload['version'] != 1 or payload['source_id'] != source_id):
        raise CockpitFeedError()
    journals = payload['journals']
    if (not isinstance(journals, list) or len(journals) > _CHECKPOINT_JOURNALS
            or any(not isinstance(item, dict) or item.keys() != _CHECKPOINT_JOURNAL_FIELDS for item in journals)):
        raise CockpitFeedError()
    # This boundary accepts the sanitized source projection only. Keep this
    # structural check distinct from the source's journal/identity validation.
    values = [payload[key] for key in _CHECKPOINT_FIELDS if key != 'journals']
    values.extend(value for journal in journals for value in journal.values())
    for value in values:
        if type(value) is str:
            if _SECRET.search(_checked_text(value, 2048)):
                raise CockpitFeedError()
        elif value is not None and type(value) not in (int, float):
            raise CockpitFeedError()
    try:
        raw = canonical_json(payload)
    except JournalError:
        raise CockpitFeedError() from None
    if len(raw) > _CHECKPOINT_BYTES:
        raise CockpitFeedError()
    return raw


def _check_database_files(path):
    for filename in (path, *(path.with_name(path.name + suffix) for suffix in _SIDECARS)):
        try:
            info = filename.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & 0x400):
            raise CockpitFeedError('storage_unavailable')


class CockpitFeedStore:
    """Retain one logical event across LAN and Relay routes with per-owner read markers.

    Caller authorization scopes access to the local inbox. Final events, turn
    outcomes and derived terminal notices can share an origin sequence. Each stream keeps its
    own retention floor and bounded per-route progress.
    """

    def __init__(self, directory: Path | str, *, previous_directory: Path | str | None = None,
                 previous_source_ids: frozenset[str] = frozenset()):
        try:
            self.path = private_directory(directory) / _DATABASE
            if previous_directory is not None:
                try:
                    self.path.lstat()
                except FileNotFoundError:
                    self._migrate(Path(previous_directory) / _DATABASE, previous_source_ids)
            with self._connection() as db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS feed_messages (
                        id TEXT PRIMARY KEY, host TEXT NOT NULL, journal TEXT NOT NULL,
                        kind TEXT NOT NULL, seq INTEGER NOT NULL, event_id TEXT NOT NULL,
                        timestamp REAL NOT NULL, payload TEXT NOT NULL, received_at REAL,
                        UNIQUE(host, journal, kind, seq), UNIQUE(host, journal, event_id)
                    );
                    CREATE INDEX IF NOT EXISTS feed_recent ON feed_messages(timestamp DESC, id DESC);
                    CREATE TABLE IF NOT EXISTS feed_message_routes (
                        message_id TEXT NOT NULL, source_id TEXT NOT NULL, endpoint TEXT NOT NULL, room TEXT NOT NULL,
                        PRIMARY KEY(message_id, source_id),
                        FOREIGN KEY(message_id) REFERENCES feed_messages(id) ON DELETE CASCADE
                    );
                    CREATE TABLE IF NOT EXISTS feed_streams (
                        host TEXT NOT NULL, journal TEXT NOT NULL, kind TEXT NOT NULL, seq INTEGER NOT NULL,
                        event_id TEXT NOT NULL, updated_at REAL NOT NULL, pruned_through INTEGER NOT NULL DEFAULT -1,
                        PRIMARY KEY(host, journal, kind)
                    );
                    CREATE TABLE IF NOT EXISTS feed_route_streams (
                        host TEXT NOT NULL, journal TEXT NOT NULL, kind TEXT NOT NULL, source_id TEXT NOT NULL,
                        seq INTEGER NOT NULL, PRIMARY KEY(host, journal, kind, source_id),
                        FOREIGN KEY(host, journal, kind) REFERENCES feed_streams(host, journal, kind) ON DELETE CASCADE
                    );
                    CREATE TABLE IF NOT EXISTS feed_reads (
                        owner TEXT NOT NULL, message_id TEXT NOT NULL, read_at REAL NOT NULL,
                        PRIMARY KEY(owner, message_id),
                        FOREIGN KEY(message_id) REFERENCES feed_messages(id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS feed_reads_by_message ON feed_reads(message_id);
                    CREATE INDEX IF NOT EXISTS feed_read_retention ON feed_reads(read_at DESC);
                    CREATE TABLE IF NOT EXISTS feed_suggestions (
                        owner TEXT NOT NULL, message_id TEXT NOT NULL, text TEXT NOT NULL,
                        provider TEXT NOT NULL, model TEXT NOT NULL, saved_at REAL NOT NULL,
                        PRIMARY KEY(owner, message_id),
                        FOREIGN KEY(message_id) REFERENCES feed_messages(id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS feed_suggestions_by_message ON feed_suggestions(message_id);
                    CREATE INDEX IF NOT EXISTS feed_suggestion_retention ON feed_suggestions(saved_at DESC);
                    CREATE TABLE IF NOT EXISTS feed_checkpoints (
                        source_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                        sha256 TEXT NOT NULL, saved_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS feed_enrolled_sources (
                        owner TEXT NOT NULL, source_id TEXT PRIMARY KEY,
                        endpoint TEXT NOT NULL, room TEXT NOT NULL, token TEXT NOT NULL,
                        installation TEXT NOT NULL, machine TEXT NOT NULL,
                        UNIQUE(owner, endpoint, room)
                    );
                    CREATE TABLE IF NOT EXISTS feed_auto_settings (
                        owner TEXT PRIMARY KEY, provider TEXT, model TEXT,
                        enabled_at REAL NOT NULL, updated_at REAL NOT NULL, sources TEXT
                    );
                    CREATE TABLE IF NOT EXISTS feed_auto_claims (
                        owner TEXT NOT NULL, message_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'legacy',
                        PRIMARY KEY(owner, message_id),
                        FOREIGN KEY(owner) REFERENCES feed_auto_settings(owner),
                        FOREIGN KEY(message_id) REFERENCES feed_messages(id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS feed_auto_claims_by_message ON feed_auto_claims(message_id);
                ''')
                db.execute('BEGIN IMMEDIATE')
                if not any(row['name'] == 'received_at' for row in db.execute('PRAGMA table_info(feed_messages)')):
                    db.execute('ALTER TABLE feed_messages ADD COLUMN received_at REAL')
                if not any(row['name'] == 'sources' for row in db.execute('PRAGMA table_info(feed_auto_settings)')):
                    db.execute('ALTER TABLE feed_auto_settings ADD COLUMN sources TEXT')
                if not any(row['name'] == 'status' for row in db.execute('PRAGMA table_info(feed_auto_claims)')):
                    db.execute("ALTER TABLE feed_auto_claims ADD COLUMN status TEXT NOT NULL DEFAULT 'legacy'")
                if not any(row['name'] == 'pruned_through' for row in db.execute('PRAGMA table_info(feed_streams)')):
                    db.execute('ALTER TABLE feed_streams ADD COLUMN pruned_through INTEGER NOT NULL DEFAULT -1')
                    # Old streams recorded only the highest observed sequence.
                    db.execute('UPDATE feed_streams SET pruned_through=seq')
            private_file(self.path)
        except (JournalError, OSError):
            raise CockpitFeedError('storage_unavailable') from None

    def _migrate(self, previous, previous_source_ids):
        temporary = None
        deadline = time.monotonic() + _MIGRATION_TIMEOUT

        def progress(_status, remaining, _total):
            if remaining and time.monotonic() >= deadline:
                raise CockpitFeedError('migration_unavailable')

        try:
            _check_database_files(previous)
            source = check_private_file(previous)
            descriptor, name = tempfile.mkstemp(prefix='.cockpit-feed-migration-', suffix='.sqlite3', dir=self.path.parent)
            temporary = Path(name)
            os.close(descriptor)
            private_file(temporary)
            with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as original:
                original.execute('PRAGMA query_only=ON')
                with closing(sqlite3.connect(temporary)) as copied, copied:
                    original.backup(copied, pages=128, progress=progress, sleep=.025)
                    copied.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                    tables = {row[0] for row in copied.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not {'feed_messages', 'feed_streams', 'feed_reads'} <= tables:
                        raise CockpitFeedError('migration_unavailable')
                    copied.execute('PRAGMA secure_delete=ON')
                    if 'feed_auto_settings' in tables:
                        _restrict_migrated_automatic_settings(copied, previous_source_ids)
                    if copied.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                        raise CockpitFeedError('migration_unavailable')
            try:
                if os.name == 'nt':
                    os.rename(temporary, self.path)
                else:
                    os.link(temporary, self.path)
            except FileExistsError:
                pass  # Another initializer already published the destination.
        except (CockpitFeedError, JournalError, OSError, sqlite3.Error):
            raise CockpitFeedError('migration_unavailable') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
                for suffix in _SIDECARS:
                    temporary.with_name(temporary.name + suffix).unlink(missing_ok=True)

    @contextmanager
    def _connection(self, *, write=False):
        try:
            _check_database_files(self.path)
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                db.execute('PRAGMA synchronous=FULL')
                db.execute('PRAGMA secure_delete=ON')
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        except (OSError, sqlite3.Error):
            raise CockpitFeedError('storage_unavailable') from None

    @staticmethod
    def _remember_route(db, stream, source_id, seq):
        key = (*stream, source_id)
        db.execute('''INSERT INTO feed_route_streams(host, journal, kind, source_id, seq)
                      SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM feed_route_streams
                          WHERE host=? AND journal=? AND kind=? AND source_id=?) OR
                          (SELECT count(*) FROM feed_route_streams WHERE host=? AND journal=? AND kind=?) < ?
                      ON CONFLICT(host, journal, kind, source_id) DO UPDATE SET seq=MAX(seq, excluded.seq)''',
                   (*key, seq, *key, *stream, _CHECKPOINT_LIMIT))

    def append(self, message):
        item = _message(message)
        host, journal, kind, seq, event = (item[key] for key in ('host_installation_id', 'journal_id', 'kind', 'seq', 'event_id'))
        if kind == 'state' and item['state'] in _TURN_STATES:
            kind = 'turn_state'
        stream = (host, journal, kind)
        source_id = item['source_id']
        record_id = 'feed-' + hashlib.sha256(canonical_json([host, journal, seq, event])).hexdigest()
        payload = canonical_json(item).decode('utf-8')
        with self._connection(write=True) as db:
            existing = db.execute('''SELECT id, kind, seq, event_id, payload FROM feed_messages
                                   WHERE host=? AND journal=? AND ((kind=? AND seq=?) OR event_id=?)''',
                                  (host, journal, kind, seq, event)).fetchall()
            if existing:
                if len(existing) != 1 or (existing[0]['kind'], existing[0]['seq'], existing[0]['event_id']) != (kind, seq, event):
                    raise CockpitFeedError('source_conflict')
                primary = json.loads(existing[0]['payload'])
                target = ('window_id', 'session_id', 'generation', 'state', 'text')
                if all(primary[key] == item[key] for key in target):
                    self._remember_route(db, stream, source_id, seq)
                    if primary['source_id'] != source_id:
                        db.execute('''INSERT OR IGNORE INTO feed_message_routes(message_id, source_id, endpoint, room)
                                      SELECT ?, ?, ?, ? WHERE (SELECT count(*) FROM feed_message_routes WHERE message_id=?) < ?''',
                                   (record_id, source_id, item['endpoint'], item['room'], record_id, _CHECKPOINT_LIMIT - 1))
                return existing[0]['id']
            seen = db.execute('SELECT seq, event_id, pruned_through FROM feed_streams WHERE host=? AND journal=? AND kind=?',
                              stream).fetchone()
            if seen is not None and seq <= seen['seq']:
                if seq == seen['seq']:
                    if event != seen['event_id']:
                        raise CockpitFeedError('source_conflict')
                    return record_id
                if kind == 'state' or seq <= seen['pruned_through']:
                    return record_id
                prior = db.execute('SELECT seq FROM feed_route_streams WHERE host=? AND journal=? AND kind=? AND source_id=?',
                                   (*stream, source_id)).fetchone()
                if prior is not None and seq <= prior['seq']:
                    return record_id
            received_at = time.time()
            db.execute('''INSERT INTO feed_messages(id, host, journal, kind, seq, event_id, timestamp, payload, received_at)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                       (record_id, host, journal, kind, seq, event, item['timestamp'], payload, received_at))
            db.execute('''INSERT INTO feed_streams(host, journal, kind, seq, event_id, updated_at) VALUES (?, ?, ?, ?, ?, ?)
                          ON CONFLICT(host, journal, kind) DO UPDATE SET seq=excluded.seq,
                          event_id=excluded.event_id, updated_at=excluded.updated_at WHERE excluded.seq>feed_streams.seq''',
                       (*stream, seq, event, received_at))
            self._remember_route(db, stream, source_id, seq)
            pruned = db.execute('''SELECT id, host, journal, kind, seq FROM feed_messages
                          ORDER BY timestamp DESC, id DESC LIMIT -1 OFFSET ?''', (_MESSAGE_LIMIT,)).fetchall()
            db.executemany('DELETE FROM feed_messages WHERE id=?', ((row['id'],) for row in pruned))
            db.executemany('''UPDATE feed_streams SET pruned_through=MAX(pruned_through, ?)
                              WHERE host=? AND journal=? AND kind=?''',
                           ((row['seq'], row['host'], row['journal'], row['kind']) for row in pruned))
            if seen is None and db.execute('SELECT COUNT(*) FROM feed_streams').fetchone()[0] > _STREAM_LIMIT:
                db.execute('''DELETE FROM feed_streams WHERE rowid IN (
                              SELECT s.rowid FROM feed_streams AS s ORDER BY EXISTS (
                                  SELECT 1 FROM feed_messages AS m WHERE m.host=s.host AND m.journal=s.journal AND m.kind=s.kind
                              ) DESC, s.updated_at DESC, s.rowid DESC LIMIT -1 OFFSET ?)''', (_STREAM_LIMIT,))
        return record_id

    @staticmethod
    def _public(row):
        item = dict(json.loads(row['payload']), id=row['id'], cursor=row['id'], read=bool(row['is_read']))
        if row['suggestion_text'] is not None:
            item['suggestion'] = {'text': row['suggestion_text'],
                                  'provider': {'provider': row['provider'], 'model': row['model']}}
        elif row['auto_status'] in _AUTO_FEEDBACK:
            item['auto_suggestion'] = row['auto_status']
        return item

    def snapshot(self, owner, *, limit=100, before=None):
        return self.page(owner, limit=limit, before=before)[0]

    def page(self, owner, *, limit=100, before=None, with_routes=False, unread_scope=None):
        try:
            checked_integer(limit, 1, _PAGE_LIMIT)
        except JournalError:
            raise CockpitFeedError() from None
        principal = _owner_digest(owner)
        with self._connection() as db:
            # Resolve and use the cursor in one read transaction so concurrent
            # retention cannot shift the page between the two SELECTs.
            db.execute('BEGIN')
            return self._page(db, principal, limit=limit, before=before, with_routes=with_routes, unread_scope=unread_scope)

    def overview(self, owner, *, unread_scope):
        principal = _owner_digest(owner)
        with self._connection() as db:
            db.execute('BEGIN')
            messages, before = self._page(db, principal, limit=32, with_routes=True)
            unread = db.execute(f'''{_VISIBLE_SOURCES}
                SELECT count(*) FROM feed_messages AS m WHERE {_VISIBLE_MESSAGE}
                  AND NOT EXISTS (SELECT 1 FROM feed_reads AS r WHERE r.owner=? AND r.message_id=m.id)''',
                (canonical_json(unread_scope).decode('utf-8'), principal)).fetchone()[0]
            return messages, before, unread

    def _page(self, db, principal, *, limit, before=None, with_routes=False, unread_scope=None):
        scope = [] if unread_scope is None else [canonical_json(unread_scope).decode('utf-8')]
        cte = _VISIBLE_SOURCES if scope else ''
        conditions = [_VISIBLE_MESSAGE, 'r.message_id IS NULL'] if scope else []
        args = [*scope, principal, principal, principal]
        if before is not None:
            anchor_scope = f'AND {_VISIBLE_MESSAGE}' if scope else ''
            anchor = db.execute(f'''{cte} SELECT m.timestamp, m.id FROM feed_messages AS m
                                   WHERE m.id=? {anchor_scope}''', (*scope, _message_key(before))).fetchone()
            if anchor is None:
                raise CockpitFeedError('stale_cursor')
            conditions.append('(m.timestamp, m.id) < (?, ?)')
            args.extend((anchor['timestamp'], anchor['id']))
        where = 'WHERE ' + ' AND '.join(conditions) if conditions else ''
        rows = db.execute(f'{cte} {_SELECT_MESSAGE} {where} ORDER BY m.timestamp DESC, m.id DESC LIMIT ?', (*args, limit + 1))
        page, size, more = [], 2, False
        for row in rows:
            if len(page) == limit:
                more = True
                break
            item = self._public(row)
            size += len(canonical_json(item)) + 1
            if size > _PAGE_BYTES:
                more = True
                break
            page.append(item)
        if with_routes:
            self._attach_routes(db, page)
        return page, page[-1]['cursor'] if page and more else None

    @staticmethod
    def _attach_routes(db, messages):
        if not messages:
            return
        by_id = {entry['id']: entry for entry in messages}
        params = ','.join('?' for _ in by_id)
        rows = db.execute(f'''SELECT message_id, source_id, endpoint, room FROM feed_message_routes
                              WHERE message_id IN ({params}) ORDER BY source_id''', tuple(by_id))
        for row in rows:
            by_id[row['message_id']].setdefault('_routes', []).append(
                {key: row[key] for key in ('source_id', 'endpoint', 'room')})

    def get(self, owner, message_id, *, with_routes=False):
        principal = _owner_digest(owner)
        with self._connection() as db:
            row = db.execute(f'{_SELECT_MESSAGE} WHERE m.id=?', (principal, principal, principal, _message_key(message_id))).fetchone()
            if row is None:
                return None
            message = self._public(row)
            if with_routes:
                self._attach_routes(db, [message])
            return message

    def history_updates(self, owner, message_ids):
        if not isinstance(message_ids, list) or not 1 <= len(message_ids) <= 32:
            raise CockpitFeedError('invalid_input')
        ids = tuple(dict.fromkeys(_message_key(value) for value in message_ids))
        principal = _owner_digest(owner)
        placeholders = ','.join('?' for _ in ids)
        with self._connection() as db:
            db.execute('BEGIN')
            rows = db.execute(f'{_SELECT_MESSAGE} WHERE m.id IN ({placeholders})', (principal, principal, principal, *ids))
            messages = [self._public(row) for row in rows]
            self._attach_routes(db, messages)
            return messages

    def mark_read(self, owner, message_id):
        with self._connection(write=True) as db:
            key, principal = _message_key(message_id), _owner_digest(owner)
            if db.execute('SELECT 1 FROM feed_messages WHERE id=?', (key,)).fetchone() is None:
                return False
            db.execute('INSERT OR IGNORE INTO feed_reads(owner, message_id, read_at) VALUES (?, ?, ?)',
                       (principal, key, time.time()))
            db.execute('''DELETE FROM feed_reads WHERE rowid IN (
                          SELECT rowid FROM feed_reads ORDER BY read_at DESC, rowid DESC LIMIT -1 OFFSET ?)''', (_READ_LIMIT,))
            return True

    def save_suggestion(self, owner, message_id, *, text, provider, auto_enabled_at=None):
        """Store a previously approved result against its exact source message."""
        key, principal = _message_key(message_id), _owner_digest(owner)
        text, vendor, model = _suggestion(text, provider)
        with self._connection(write=True) as db:
            if auto_enabled_at is None:
                valid = db.execute('SELECT 1 FROM feed_messages WHERE id=?', (key,)).fetchone()
            else:
                valid = db.execute(f'SELECT 1 {_AUTO_MATCH} AND m.id=? AND s.model=? AND {_AUTO_CLAIM_EXISTS}',
                                   (principal, vendor, _stamp(auto_enabled_at), key, model)).fetchone()
            if valid is None:
                return False
            db.execute('''INSERT INTO feed_suggestions(owner, message_id, text, provider, model, saved_at)
                          VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(owner, message_id) DO UPDATE SET
                          text=excluded.text, provider=excluded.provider, model=excluded.model, saved_at=excluded.saved_at
                          WHERE (feed_suggestions.text, feed_suggestions.provider, feed_suggestions.model)
                             != (excluded.text, excluded.provider, excluded.model)''',
                       (principal, key, text, vendor, model, time.time()))
            db.execute("UPDATE feed_auto_claims SET status='ready' WHERE owner=? AND message_id=?",
                       (principal, key))
            db.execute('''DELETE FROM feed_suggestions WHERE rowid IN (
                          SELECT rowid FROM feed_suggestions ORDER BY saved_at DESC, rowid DESC LIMIT -1 OFFSET ?)''',
                       (_SUGGESTION_LIMIT,))
            return True

    def enrolled_sources(self, owner):
        with self._connection() as db:
            return [dict(row) for row in db.execute('''SELECT source_id, endpoint, room, token, installation, machine
                FROM feed_enrolled_sources WHERE owner=? ORDER BY rowid LIMIT 16''', (_owner_digest(owner),))]

    def save_enrolled_source(self, owner, source_id, endpoint, room, token, installation, machine):
        with self._connection(write=True) as db:
            db.execute('''INSERT INTO feed_enrolled_sources
                (owner, source_id, endpoint, room, token, installation, machine) VALUES (?,?,?,?,?,?,?)''',
                (_owner_digest(owner), _checkpoint_source(source_id), _endpoint(endpoint),
                 _checked_text(room, 128), _checked_text(token, 4096),
                 _checked_text(installation, 128), _checked_text(machine, 512)))

    def remove_enrolled_source(self, owner, source_id):
        with self._connection(write=True) as db:
            deleted = db.execute('DELETE FROM feed_enrolled_sources WHERE owner=? AND source_id=?',
                                 (_owner_digest(owner), _checkpoint_source(source_id))).rowcount
            if deleted:
                db.execute('DELETE FROM feed_checkpoints WHERE source_id=?', (source_id,))
            return bool(deleted)

    def load_checkpoint(self, source_id):
        source_id = _checkpoint_source(source_id)
        with self._connection() as db:
            row = db.execute('''SELECT CASE WHEN length(CAST(payload AS BLOB)) <= ? THEN payload END AS payload,
                                       CASE WHEN length(sha256)=64 THEN sha256 END AS sha256
                                FROM feed_checkpoints WHERE source_id=?''',
                             (_CHECKPOINT_BYTES, source_id)).fetchone()
        if row is None:
            return None
        try:
            if not isinstance(row['payload'], str):
                raise ValueError()
            raw = row['payload'].encode('utf-8')
            if hashlib.sha256(raw).hexdigest() != row['sha256']:
                raise ValueError()
            payload = json.loads(raw)
            if _checkpoint_json(source_id, payload) != raw:
                raise ValueError()
        except (ValueError, RecursionError):
            raise CockpitFeedError('invalid_checkpoint') from None
        return payload

    def save_checkpoint(self, source_id, payload):
        source_id = _checkpoint_source(source_id)
        raw = _checkpoint_json(source_id, payload)
        with self._connection(write=True) as db:
            db.execute('''INSERT INTO feed_checkpoints(source_id, payload, sha256, saved_at)
                          VALUES (?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET
                          payload=excluded.payload, sha256=excluded.sha256, saved_at=excluded.saved_at
                          WHERE feed_checkpoints.payload != excluded.payload OR feed_checkpoints.sha256 != excluded.sha256''',
                       (source_id, raw.decode('utf-8'), hashlib.sha256(raw).hexdigest(), time.time()))
            db.execute('''DELETE FROM feed_checkpoints WHERE source_id IN (
                          SELECT source_id FROM feed_checkpoints ORDER BY saved_at DESC, rowid DESC LIMIT -1 OFFSET ?)''',
                       (_CHECKPOINT_LIMIT,))

    @staticmethod
    def _public_auto_settings(row):
        if row is None or row['provider'] is None:
            return {'enabled': False, 'provider': None, 'model': None, 'enabled_at': None}
        settings = {'enabled': True, 'provider': row['provider'], 'model': row['model'], 'enabled_at': row['enabled_at']}
        if row['sources'] is not None:
            try:
                settings['sources'] = _automatic_sources(json.loads(row['sources']))
            except (TypeError, ValueError, RecursionError):
                raise CockpitFeedError('invalid_automatic_scope') from None
        return settings

    def auto_settings(self, owner):
        principal = _owner_digest(owner)
        with self._connection() as db:
            row = db.execute('SELECT provider, model, enabled_at, sources FROM feed_auto_settings WHERE owner=?', (principal,)).fetchone()
        return self._public_auto_settings(row)

    def set_auto_settings(self, owner, provider, *, model=None, sources=None):
        principal = _owner_digest(owner)
        provider = _provider_id(provider) if provider is not None else None
        model = _model_label(model) if model is not None else None
        if provider is None and (model is not None or sources is not None):
            raise CockpitFeedError()
        scope = canonical_json(_automatic_sources(sources)).decode('utf-8') if sources is not None else None
        with self._connection(write=True) as db:
            row = db.execute('SELECT provider, model, enabled_at, sources FROM feed_auto_settings WHERE owner=?', (principal,)).fetchone()
            if provider is None:
                if row is not None and row['provider'] is not None:
                    db.execute('UPDATE feed_auto_settings SET provider=NULL, model=NULL, sources=NULL, updated_at=? WHERE owner=?',
                               (time.time(), principal))
                return self._public_auto_settings(None)
            if row is not None and (row['provider'], row['model'], row['sources']) == (provider, model, scope):
                return self._public_auto_settings(row)
            latest = db.execute('SELECT MAX(enabled_at) FROM feed_auto_settings').fetchone()[0]
            if row is None and db.execute('SELECT COUNT(*) FROM feed_auto_settings').fetchone()[0] >= _AUTO_OWNER_LIMIT:
                retired = db.execute('''DELETE FROM feed_auto_settings WHERE owner=(
                    SELECT s.owner FROM feed_auto_settings AS s WHERE s.provider IS NULL AND NOT EXISTS (
                        SELECT 1 FROM feed_auto_claims AS c WHERE c.owner=s.owner
                    ) ORDER BY s.updated_at, s.rowid LIMIT 1)''')
                if not retired.rowcount:
                    raise CockpitFeedError('auto_owner_limit')
            now = time.time()
            # Preserve a unique epoch even if the wall clock repeats or an old
            # disabled setting was removed to make space for this owner.
            since = _stamp(now if latest is None else max(now, math.nextafter(latest, math.inf)))
            db.execute('''INSERT INTO feed_auto_settings(owner, provider, model, enabled_at, updated_at, sources)
                          VALUES (?, ?, ?, ?, ?, ?)
                          ON CONFLICT(owner) DO UPDATE SET provider=excluded.provider, model=excluded.model,
                          enabled_at=excluded.enabled_at, updated_at=excluded.updated_at, sources=excluded.sources''',
                       (principal, provider, model, since, now, scope))
            return self._public_auto_settings(dict(provider=provider, model=model, enabled_at=since, sources=scope))

    def claim_auto_suggestion(self, owner, message_id, *, provider, enabled_at, source_id=None):
        args = (_owner_digest(owner), _provider_id(provider), _stamp(enabled_at), _message_key(message_id))
        route_filter = ''
        if source_id is not None:
            args += (_checkpoint_source(source_id),) * 3
            route_filter = (' AND ' + _MATCH_ROUTE.format(source='?') +
                            ' AND (s.sources IS NULL OR EXISTS (SELECT 1 FROM json_each(s.sources) WHERE value=?))')
        with self._connection(write=True) as db:
            claim = db.execute(f'''INSERT OR IGNORE INTO feed_auto_claims(owner,message_id,status)
                                   SELECT s.owner, m.id, 'running' {_AUTO_ELIGIBLE} AND m.id=?{route_filter}''', args)
            return claim.rowcount == 1

    def finish_auto_suggestion(self, owner, message_id, status):
        if status not in {'failed', 'interrupted'}:
            raise CockpitFeedError('invalid_input')
        with self._connection(write=True) as db:
            db.execute('''UPDATE feed_auto_claims SET status=? WHERE owner=? AND message_id=? AND status='running' ''',
                       (status, _owner_digest(owner), _message_key(message_id)))

    def interrupt_auto_suggestions(self, owner):
        with self._connection(write=True) as db:
            db.execute("UPDATE feed_auto_claims SET status='interrupted' WHERE owner=? AND status='running'",
                       (_owner_digest(owner),))

    def pending_auto_suggestions(self, owner, *, provider, enabled_at, sources, limit=8):
        try:
            checked_integer(limit, 1, _PAGE_LIMIT)
        except JournalError:
            raise CockpitFeedError() from None
        if not isinstance(sources, (list, tuple, set, frozenset)) or len(sources) > _CHECKPOINT_LIMIT:
            raise CockpitFeedError()
        source_ids = sorted({_checkpoint_source(source) for source in sources})
        args = (_owner_digest(owner), _provider_id(provider), _stamp(enabled_at), *source_ids, *source_ids, limit)
        if not source_ids:
            return []
        placeholders = ','.join('?' for _ in source_ids)
        with self._connection() as db:
            return [row['id'] for row in db.execute(f'''SELECT m.id {_AUTO_ELIGIBLE}
                AND (json_extract(m.payload,'$.source_id') IN ({placeholders}) OR EXISTS (
                    SELECT 1 FROM feed_message_routes AS route WHERE route.message_id=m.id AND route.source_id IN ({placeholders})))
                ORDER BY m.received_at, m.rowid LIMIT ?''', args)]
