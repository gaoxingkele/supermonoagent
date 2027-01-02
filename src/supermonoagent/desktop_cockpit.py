"""Opt-in local startup for the desktop cockpit's companion daemons."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

from websockets.exceptions import WebSocketException

from .assistant_provider import AnalysisError
from .cockpit_feed import _configured_sources
from .cockpit_feed_source import _PinnedSocket, _receive, _request
from .conversation_contract import checked_id, decode_json
from .conversation_sources import check_private_file, private_directory
from .protocol import MAX_FRAME, OP_HELLO, OP_HELLO_OK, pack_json
from .token_config import read_default_token

_HOST = '127.0.0.1'
_PORT_RANGE = range(1024, 65536)
_PROVIDERS = frozenset({'codex', 'agy', 'deepseek', 'kimi', 'kimi_coding', 'doubao', 'glm', 'qwen', 'minimax', 'gemini'})
_CLI_PROVIDER_IDS = {'codex': 'codex_cli', 'agy': 'agy_cli'}
_PROFILE_FIELDS = {'version', 'workspace_routes_file', 'ui_update_dir', 'collector', 'targets'}
_COLLECTOR_FIELDS = {'port', 'state_dir', 'sources_file', 'provider_file', 'project_dir', 'providers'}
_COLLECTOR_OPTIONAL = {'previous_sources_file'}
_TARGET_FIELDS = {'port', 'state_dir', 'token_file'}
_TARGET_OPTIONAL = {'sources_file', 'deepseek_provider_file', 'glm_coding_provider_file', 'codex_passive_runtime_dir'}
_HELLO = {'multiplex': True, 'conversation_journal': 1, 'managed_conversation': 1, 'managed_events': 1}
_START_TIMEOUT = 15


class CockpitProfileError(ValueError):
    """An error safe to display without exposing manifest contents."""


@dataclass(frozen=True)
class _Companion:
    port: int
    state_dir: Path
    environment: tuple[tuple[str, str], ...]
    token_file: Path | None = None
    sources: frozenset[tuple[str, str, str]] | None = None
    providers: tuple[str, ...] = ()


@dataclass(frozen=True)
class CockpitProfile:
    workspace_routes_file: Path
    ui_update_dir: Path
    _collector: _Companion
    _targets: tuple[_Companion, ...]

    @property
    def collector_state(self) -> Path:
        return self._collector.state_dir

    @property
    def collector_port(self) -> int:
        return self._collector.port

    def start(self, *, start_missing: bool = True) -> None:
        """Validate occupied ports before starting missing targets and collector."""
        guard = _startup_guard(self.collector_state) if start_missing else nullcontext()
        with guard:
            self._start(start_missing)

    def _start(self, start_missing: bool) -> None:
        from .desktop import port_open

        missing = []
        for companion in (*self._targets, self._collector):
            if port_open(_HOST, companion.port):
                _verify_listener(companion)
            else:
                missing.append(companion)
        if missing and not start_missing:
            raise CockpitProfileError(f'Cockpit companion is not running on port {missing[0].port}.')
        for companion in missing:
            if port_open(_HOST, companion.port):
                _verify_listener(companion)
            else:
                _start_companion(companion)


@contextmanager
def _startup_guard(state: Path):
    """Serialize desktop and logon startup for the same collector in this session."""
    if sys.platform != 'win32':
        yield
        return

    import ctypes
    from ctypes import wintypes

    identity = hashlib.sha256(os.path.normcase(str(state)).encode('utf-8')).hexdigest()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.ReleaseMutex.restype = kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateMutexW(None, False, 'Local\\SuperMonoAgent.CockpitStart.' + identity)
    if not handle:
        raise CockpitProfileError('Unable to coordinate cockpit startup.')
    try:
        if kernel.WaitForSingleObject(handle, 180_000) not in (0, 0x80):  # Ready or abandoned.
            raise CockpitProfileError('Unable to acquire the cockpit startup lock.')
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _path(base: Path, value: str, *, directory: bool, required: bool = True) -> Path:
    if (not isinstance(value, str) or not value.strip() or len(value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError
    name = Path(value)
    if value.startswith(('\\\\', '//')) or name.anchor and not name.is_absolute():
        raise ValueError
    path = Path(os.path.abspath(base / name))
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if required:
                raise
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError
        expected = stat.S_ISDIR if part != path or directory else stat.S_ISREG
        if not expected(info.st_mode):
            raise ValueError
    return path


def _port(value):
    if type(value) is not int or value not in _PORT_RANGE:
        raise ValueError
    return value


def _source_bindings(path):
    return {binding for _, _, binding in _configured_sources(path)}


def _source_roster(bindings):
    return frozenset(binding[:3] for binding in bindings)


def _collector(base, value) -> _Companion:
    if (not isinstance(value, dict) or not _COLLECTOR_FIELDS <= value.keys()
            or value.keys() - _COLLECTOR_FIELDS - _COLLECTOR_OPTIONAL):
        raise ValueError
    providers = value['providers']
    if (not isinstance(providers, list) or not 1 <= len(providers) <= len(_PROVIDERS)
            or not all(isinstance(name, str) and name in _PROVIDERS for name in providers)
            or len(set(providers)) != len(providers)):
        raise ValueError
    sources = _path(base, value['sources_file'], directory=False)
    previous_sources = None
    if 'previous_sources_file' in value:
        sources = check_private_file(sources)
        previous_sources = check_private_file(_path(base, value['previous_sources_file'], directory=False))
    bindings = _source_bindings(sources)
    if previous_sources is not None and not _source_bindings(previous_sources) < bindings:
        raise ValueError
    provider = _path(base, value['provider_file'], directory=False)
    project = _path(base, value['project_dir'], directory=True)
    state = _path(base, value['state_dir'], directory=True, required=False)
    marker = state / 'agy-question.enabled'
    if 'agy' not in providers and marker.exists():
        check_private_file(_path(state, marker.name, directory=False))
        providers = [*providers, 'agy']
    env = (('SUPERMONO_COCKPIT_SOURCES_FILE', str(sources)), ('SUPERMONO_COORDINATOR', '1'),
           ('SUPERMONO_COORDINATOR_PROJECT', str(project)), ('SUPERMONO_COORDINATOR_ENV_FILE', str(provider)),
           ('SUPERMONO_COORDINATOR_PROVIDERS', ','.join(providers)))
    if previous_sources is not None:
        env += (('SUPERMONO_COCKPIT_PREVIOUS_SOURCES_FILE', str(previous_sources)),)
    return _Companion(_port(value['port']), state, env, sources=_source_roster(bindings), providers=tuple(providers))


def _target(base, value) -> _Companion:
    if (not isinstance(value, dict) or not _TARGET_FIELDS <= value.keys()
            or value.keys() - _TARGET_FIELDS - _TARGET_OPTIONAL):
        raise ValueError
    token = check_private_file(_path(base, value['token_file'], directory=False))
    if not read_default_token(token):
        raise ValueError
    env = {}
    scope = None
    if 'sources_file' in value:
        sources = _path(base, value['sources_file'], directory=False)
        env['SUPERMONO_COCKPIT_SOURCES_FILE'] = str(sources)
        scope = _source_roster(_source_bindings(sources))
    for field, variable in (('deepseek_provider_file', 'SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE'),
                            ('glm_coding_provider_file', 'SUPERMONO_MANAGED_GLM_CODING_ENV_FILE')):
        if field in value:
            env[variable] = str(_path(base, value[field], directory=False))
    if 'codex_passive_runtime_dir' in value:
        env['SUPERMONO_CODEX_PASSIVE_RUNTIME_DIR'] = str(_path(base, value['codex_passive_runtime_dir'], directory=True))
    return _Companion(_port(value['port']), _path(base, value['state_dir'], directory=True, required=False),
                      tuple(env.items()), token_file=token, sources=scope)


def load_profile(path: str | Path, *, primary_port: int) -> CockpitProfile:
    """Load a trusted local profile without touching a listener or creating state."""
    try:
        path = check_private_file(_path(Path.cwd(), str(path), directory=False))
        with path.open('rb') as stream:
            data = stream.read(32 * 1024 + 1)
        if len(data) > 32 * 1024:
            raise ValueError
        value = decode_json(data.decode('utf-8-sig'))
        if (value.keys() != _PROFILE_FIELDS or type(value['version']) is not int or value['version'] != 1
                or not isinstance(value['targets'], list) or len(value['targets']) > 16):
            raise ValueError
        collector = _collector(path.parent, value['collector'])
        targets = tuple(_target(path.parent, target) for target in value['targets'])
        routes = _path(path.parent, value['workspace_routes_file'], directory=False)
        updates = _path(path.parent, value['ui_update_dir'], directory=True, required=False)
        ports = {_port(primary_port)}
        directories = set()
        for companion in (*targets, collector):
            state = companion.state_dir
            if companion.port in ports or state in directories or state == updates:
                raise ValueError
            ports.add(companion.port)
            directories.add(state)
        return CockpitProfile(routes, updates, collector, targets)
    except (AnalysisError, OSError, TypeError, ValueError, RuntimeError):
        raise CockpitProfileError('Cockpit profile is invalid or its required private files are unavailable.') from None


async def _owner_status(socket, installation, *, token=None):
    hello = _HELLO if token is None else {**_HELLO, 'token': token}
    await socket.send(pack_json(OP_HELLO, hello))
    reply = await _receive(socket, OP_HELLO_OK)
    service = reply.get('service')
    if (reply.get('host_installation_id') != installation or not isinstance(service, dict)
            or service.get('ok') is not True or service.get('owner_authenticated') is not True
            or type(service.get('pid')) is not int or service['pid'] <= 0):
        raise ValueError
    return service['pid']


async def _probe(companion, installation, token):
    async with asyncio.timeout(4):
        async with _PinnedSocket(f'ws://{_HOST}:{companion.port}/ws', proxy=None,
                                 open_timeout=2, close_timeout=0.5, max_size=MAX_FRAME + 4) as socket:
            # Establish installation identity before the configured credential leaves memory.
            pid = await _owner_status(socket, installation)
            if await _owner_status(socket, installation, token=token) != pid:
                raise ValueError
            if companion.sources is not None:
                result = await _request(socket, 'cockpit_feed_list', {})
                if not isinstance(result, dict) or result.get('enabled') is not True:
                    raise ValueError
                actual_sources = [(row['source_id'], row['endpoint'], row['room']) for row in result['sources']]
                if len(actual_sources) != len(companion.sources) or set(actual_sources) != companion.sources:
                    raise ValueError
                actual_providers = {row['provider'] for row in result.get('question_providers', result['providers'])}
                if not actual_providers <= {_CLI_PROVIDER_IDS.get(name, f'{name}_api')
                                            for name in companion.providers}:
                    raise ValueError
            return pid


def _verify_listener(companion):
    try:
        identity_file = _path(companion.state_dir, 'journals/.host-installation-id', directory=False)
        with identity_file.open('rb') as stream:
            installation = checked_id(stream.read(129).decode('ascii').strip())
        saved = read_default_token(_path(companion.state_dir, 'token', directory=False))
        token = read_default_token(check_private_file(companion.token_file)) if companion.token_file else saved
        if not token or not hmac.compare_digest(token.encode('utf-8'), saved.encode('utf-8')):
            raise ValueError
        return asyncio.run(_probe(companion, installation, token))
    except (KeyError, OSError, TypeError, ValueError, WebSocketException):
        raise CockpitProfileError(f'Port {companion.port} does not serve the authenticated cockpit companion.') from None


def _start_companion(companion):
    from .desktop import host_command, port_open

    try:
        if not companion.state_dir.exists():
            private_directory(companion.state_dir)
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith(('SUPERMONO_COCKPIT_', 'SUPERMONO_COORDINATOR',
                                              'SUPERMONO_DESKTOP_', 'SUPERMONO_DIRECT_'))
               and key.upper() not in {'SUPERMONO_STATE_DIR', 'SUPERMONO_TOKEN_FILE',
                                       'SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE', 'SUPERMONO_MANAGED_GLM_CODING_ENV_FILE',
                                       'SUPERMONO_CODEX_PASSIVE_RUNTIME_DIR'}}
        env.update(companion.environment)
        command = host_command(_HOST, companion.port, str(companion.state_dir),
                               token_file=str(companion.token_file) if companion.token_file else None,
                               log_window=False)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        process = subprocess.Popen([*command, '--no-relay'], env=env, creationflags=flags,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, close_fds=True)
    except (OSError, ValueError):
        raise CockpitProfileError(f'Could not start the cockpit companion on port {companion.port}.') from None
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        if port_open(_HOST, companion.port):
            if _verify_listener(companion) != process.pid:
                raise CockpitProfileError(f'Port {companion.port} is owned by another process.')
            return
        time.sleep(0.15)
    raise CockpitProfileError(f'The cockpit companion did not start on port {companion.port}.')
