"""Read local legacy journals while their authenticated owner daemon keeps serving PTYs."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .conversation_contract import JournalError, checked_id, checked_integer, decode_json
from .conversation_sources import check_private_file
from .conversation_store import _CONVERSATION_FILTER, _DESCRIPTOR, _journal_cursor, _read_journal_cursor
from .file_companion_manager import _private


_RAW_PAGE = 32768
_READ_SECONDS = 3
_FINAL_FIELDS = ('seq', 'kind', 'state', 'proof', 'event_id', 'observed_at', 'preview')
_FINAL_QUERY = f'''SELECT seq, CASE WHEN json_extract({_DESCRIPTOR}, '$.kind') = 'assistant_final'
    AND {_CONVERSATION_FILTER} THEN descriptor END FROM events WHERE seq>? ORDER BY seq LIMIT ?'''


class LegacyJournalReader:
    def __init__(self, root):
        if not isinstance(root, str) or not Path(root).is_absolute() or root.startswith(('\\\\', '//')):
            raise JournalError('source_unavailable')
        self.root = Path(root)
        try:
            _private(self.root, directory=True)
            info = self.root.stat()
            self._identity = (info.st_dev, info.st_ino)
            self.installation = self._read_installation()
        except (OSError, ValueError, UnicodeError):
            raise JournalError('source_unavailable') from None
        self._owner = 'owner-' + hashlib.sha256((self.installation + ':host-owner').encode()).hexdigest()

    def _read_installation(self):
        path = check_private_file(self.root / '.host-installation-id')
        with path.open('rb') as stream:
            return checked_id(stream.read(129).decode('ascii').strip())

    def page(self, journal_id, target, cursor, limit):
        # Only UUID file names already enumerated by the authenticated live
        # owner connection (or previously pinned by it) reach this method.
        try:
            if str(uuid.UUID(journal_id)) != journal_id:
                raise JournalError('source_identity_changed')
            info = self.root.stat()
            if (info.st_dev, info.st_ino) != self._identity or self._read_installation() != self.installation:
                raise JournalError('source_identity_changed')
            file = self.root / f'{journal_id}.history.sqlite'
            check_private_file(file)
            for suffix in ('-wal', '-shm'):
                sidecar = file.with_name(file.name + suffix)
                try:
                    sidecar.lstat()
                except FileNotFoundError:
                    continue
                check_private_file(sidecar)
            through = _read_journal_cursor(cursor, journal_id, 'conversation')
            deadline = time.monotonic() + _READ_SECONDS
            with closing(sqlite3.connect(file.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
                db.execute('PRAGMA query_only=ON')
                db.execute('PRAGMA trusted_schema=OFF')
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 4096)
                db.execute('BEGIN')
                row = db.execute('SELECT value FROM manifest WHERE singleton=1').fetchone()
                if row is None:
                    raise JournalError('source_identity_changed')
                manifest = decode_json(row[0])
                expected_target = tuple(manifest.get(key) for key in ('window_id', 'session_id', 'process_generation'))
                if (manifest.get('journal_id') != journal_id or manifest.get('host_installation_id') != self.installation
                        or manifest.get('owner_scope') != self._owner or expected_target != target):
                    raise JournalError('source_identity_changed')
                last = checked_integer(manifest.get('last_seq'))
                if last < through:
                    raise JournalError('source_identity_changed')
                events, frontier = [], through
                more = False
                for index, (seq, raw) in enumerate(db.execute(_FINAL_QUERY, (through, _RAW_PAGE + 1))):
                    if index == _RAW_PAGE or raw is not None and len(events) == limit:
                        more = True
                        break
                    if raw is not None:
                        event = decode_json(raw)
                        if event.get('seq') != seq:
                            raise JournalError('source_identity_changed')
                        events.append({key: event.get(key) for key in _FINAL_FIELDS})
                    frontier = seq
            if more and frontier == through:
                raise JournalError('source_unavailable')
            resume = _journal_cursor(journal_id, 'conversation', frontier if more else last)
            return dict(journal=manifest, events=events, next_cursor=resume if more else None, resume_cursor=resume)
        except JournalError:
            raise
        except sqlite3.Error as error:
            if getattr(error, 'sqlite_errorcode', None) == sqlite3.SQLITE_INTERRUPT:
                raise TimeoutError from None
            raise JournalError('source_unavailable') from None
        except (OSError, ValueError, UnicodeError):
            raise JournalError('source_unavailable') from None
