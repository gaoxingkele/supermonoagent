"""Private saved desktop workspaces and explicitly remembered relay credentials."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit, urlunsplit

from .cockpit_feed_source import _loopback
from .conversation_contract import JournalError, checked_id, checked_label
from .conversation_sources import check_private_file, private_directory, private_file


_LIMITS = {'workspace': 31, 'profile': 32}


def _relay(value):
    checked_label(value, 512)
    if any(char.isspace() or char in '\\?#' for char in value):
        raise ValueError('invalid_relay')
    url = urlsplit(value)
    scheme = {'http': 'ws', 'https': 'wss'}.get(url.scheme, url.scheme)
    if (scheme not in {'ws', 'wss'} or not url.hostname or url.username is not None or url.password is not None
            or url.port == 0 or scheme == 'ws' and not _loopback(url.hostname)):
        raise ValueError('invalid_relay')
    return urlunsplit((scheme, url.netloc, url.path or '/ws', '', ''))


def _identifier(value):
    identity = checked_id(value, 128)
    if identity == 'local' or identity.startswith('local-workspace.'):
        raise ValueError('invalid_connection_id')
    return identity


def _entry(kind, value):
    if not isinstance(value, dict) or kind not in _LIMITS:
        raise ValueError('invalid_connection')
    identity = _identifier(value.get('id'))
    code = checked_label(value.get('code', ''), 128, empty=kind == 'profile')
    token = value.get('remembered_token')
    if token is not None:
        checked_label(token, 4096)
        if token != token.strip():
            raise ValueError('invalid_token')
    if kind == 'workspace':
        required = {'id', 'name', 'relay', 'code', 'authMode'}
        if not required <= value.keys() or value.keys() - required - {'remembered_token'}:
            raise ValueError('invalid_connection')
        mode = value['authMode']
        if mode not in ('manual', 'account') or mode == 'account' and token is not None:
            raise ValueError('invalid_connection_auth')
        row = {'id': identity, 'name': checked_label(value['name'], 160, empty=True),
               'relay': _relay(value['relay']), 'code': code, 'authMode': mode}
    else:
        required = {'id', 'endpoint'}
        if not required <= value.keys() or value.keys() - required - {'code', 'excludedRooms', 'remembered_token'}:
            raise ValueError('invalid_connection')
        excluded = value.get('excludedRooms', [])
        if not isinstance(excluded, list) or len(excluded) > 64:
            raise ValueError('invalid_connection')
        rooms = list(dict.fromkeys(checked_label(room, 128) for room in excluded))
        row = {'id': identity, 'endpoint': _relay(value['endpoint']), 'code': code, 'excludedRooms': rooms}
    if token is not None:
        row['remembered_token'] = token
    return row


class DesktopConnections:
    def __init__(self, directory):
        self.path = Path(directory) / 'connections.sqlite3'

    def load(self):
        result = {'ok': True, 'initialized': False, 'workspaces': [], 'profiles': []}
        try:
            if not self.path.exists():
                return result
            private_directory(self.path.parent)
            check_private_file(self.path)
            with closing(sqlite3.connect(self.path.absolute().as_uri()+'?mode=ro', uri=True, timeout=4)) as db:
                result['initialized'] = db.execute('SELECT 1 FROM initialized LIMIT 1').fetchone() is not None
                for kind, key in (('workspace', 'workspaces'), ('profile', 'profiles')):
                    rows = db.execute('SELECT body FROM desktops WHERE kind=? ORDER BY rowid LIMIT ?', (kind, _LIMITS[kind]))
                    result[key] = [_entry(kind, json.loads(row[0])) for row in rows]
            return result
        except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
            return {'ok': False, 'error': 'workspace_storage_unavailable'}

    def _upsert(self, db, kind, row):
        present = db.execute('SELECT 1 FROM desktops WHERE kind=? AND identity=?', (kind, row['id'])).fetchone()
        if not present and db.execute('SELECT COUNT(*) FROM desktops WHERE kind=?', (kind,)).fetchone()[0] >= _LIMITS[kind]:
            raise ValueError('workspace_limit')
        db.execute('''INSERT INTO desktops (kind,identity,body) VALUES (?,?,?)
            ON CONFLICT(kind,identity) DO UPDATE SET body=excluded.body''',
                   (kind, row['id'], json.dumps(row, ensure_ascii=False, separators=(',', ':'))))

    def update(self, params):
        if not isinstance(params, dict):
            return {'ok': False, 'error': 'invalid_input'}
        seed = None
        try:
            if params.keys() == {'seed'}:
                src = params['seed']
                if not isinstance(src, dict) or src.keys() != {'workspaces', 'profiles'}:
                    raise ValueError()
                seed = {}
                for kind, key in (('workspace', 'workspaces'), ('profile', 'profiles')):
                    records = src[key]
                    if not isinstance(records, list) or len(records) > _LIMITS[kind]:
                        raise ValueError()
                    rows = [_entry(kind, row) for row in records]
                    if len({row['id'] for row in rows}) != len(rows):
                        raise ValueError()
                    seed[kind] = rows
            elif params.keys() == {'kind', 'entry'}:
                kind = params['kind']
                row = _entry(kind, params['entry'])
                remove = None
            elif params.keys() == {'kind', 'remove'} and params['kind'] in _LIMITS:
                kind, remove = params['kind'], _identifier(params['remove'])
            else:
                raise ValueError()
        except (JournalError, ValueError, TypeError):
            return {'ok': False, 'error': 'invalid_input'}
        try:
            private_directory(self.path.parent)
            if self.path.exists():
                check_private_file(self.path)
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                private_file(self.path)
                db.execute('PRAGMA secure_delete=ON')
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS initialized (marker INTEGER PRIMARY KEY)')
                db.execute('''CREATE TABLE IF NOT EXISTS desktops (
                    kind TEXT NOT NULL, identity TEXT NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(kind, identity))''')
                if seed is not None:
                    if db.execute('SELECT 1 FROM initialized LIMIT 1').fetchone() is None:
                        for namespace, rows in seed.items():
                            for seed_row in rows:
                                self._upsert(db, namespace, seed_row)
                elif remove is not None:
                    db.execute('DELETE FROM desktops WHERE kind=? AND identity=?', (kind, remove))
                else:
                    self._upsert(db, kind, row)
                db.execute('INSERT OR IGNORE INTO initialized(marker) VALUES (1)')
            return {'ok': True}
        except (OSError, ValueError, UnicodeError, sqlite3.Error):
            return {'ok': False, 'error': 'workspace_storage_unavailable'}
