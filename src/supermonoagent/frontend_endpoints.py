"""Private, bounded local facade endpoint state and one-shot startup helpers."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import sys
import tempfile
from threading import Thread
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from .conversation_sources import check_private_file, private_directory, private_file


_MAX_RECORDS = 64
_RECORD_BYTES = 16384
_ID = re.compile(r'[a-f0-9]{32}')


def endpoint_record(record):
    return (isinstance(record, dict) and record.keys() == {'pid', 'port', 'instance'}
            and type(record['pid']) is int and 0 < record['pid'] <= 2**32 - 1
            and type(record['port']) is int and 0 < record['port'] <= 65535
            and isinstance(record['instance'], str) and _ID.fullmatch(record['instance']) is not None)


class FrontendEndpointRegistry:
    def __init__(self, directory):
        self.directory = directory
        self.path = directory / 'endpoints.json'

    @contextmanager
    def locked(self):
        private_directory(self.directory)
        path = self.directory / 'startup.lock'
        try:
            with path.open('xb') as marker:
                marker.write(b'\0')
            private_file(path)
        except FileExistsError:
            pass
        with check_private_file(path).open('r+b') as marker:
            deadline = time.monotonic() + 12
            while True:
                try:
                    if os.name == 'nt':
                        import msvcrt
                        marker.seek(0)
                        msvcrt.locking(marker.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(marker.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise ValueError('Local workspace startup is busy') from None
                    time.sleep(.05)
            yield  # Closing the file releases the process lock on both platforms.

    def load(self):
        try:
            with check_private_file(self.path).open('rb') as stream:
                raw = stream.read(_RECORD_BYTES + 1)
            if len(raw) > _RECORD_BYTES:
                return {}
            envelope = json.loads(raw)
            records = envelope['endpoints']
            if (type(envelope['version']) is not int or envelope['version'] != 1
                    or not isinstance(records, dict) or len(records) > _MAX_RECORDS):
                return {}
            return {scope: record for scope, record in records.items()
                    if _ID.fullmatch(scope) and endpoint_record(record)}
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return {}

    def save(self, records, scope, record):
        updated = {key: value for key, value in records.items() if key != scope}
        updated[scope] = record
        raw = json.dumps({'version': 1, 'endpoints': dict(list(updated.items())[-_MAX_RECORDS:])},
                         separators=(',', ':')).encode('ascii')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix='endpoints-', delete=False) as stream:
                temporary = Path(stream.name)
                private_file(temporary)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def read_startup(process, instance):
    reports = Queue(maxsize=1)

    def take():
        try:
            line = process.stdout.readline(513)
            record = json.loads(line) if line.endswith(b'\n') and len(line) <= 512 else None
        except (OSError, ValueError, TypeError, RecursionError):
            record = None
        finally:
            process.stdout.close()
        reports.put(record)

    Thread(target=take, name='sma-frontend-startup', daemon=True).start()
    try:
        record = reports.get(timeout=8)
    except Empty:
        return None
    if not endpoint_record(record) or record['instance'] != instance:
        return None
    if record['pid'] != process.pid:
        # A source checkout's Windows venv launcher can own the Python server
        # as its child. Require live OS ancestry rather than trusting its PID.
        if sys.platform != 'win32' or getattr(sys, 'frozen', False):
            return None
        from .file_companion_manager import _descendant, _process_birth
        try:
            if process.poll() is not None or not _descendant(record['pid'], process.pid, _process_birth(process.pid)):
                return None
        except (OSError, ValueError):
            return None
    return record


def dynamic_health(port):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(f'http://127.0.0.1:{port}/health', timeout=2) as response:
        raw = response.read(_RECORD_BYTES + 1)
    info = json.loads(raw) if len(raw) <= _RECORD_BYTES else None
    if not isinstance(info, dict) or info.get('ok') is not True:
        raise ValueError('Local workspace health unavailable')
    return info
