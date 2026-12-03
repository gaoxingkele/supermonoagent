"""Version-independent Direct preference for an installed Windows desktop."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import tempfile

from .conversation_contract import decode_json
from .conversation_sources import _plain_file


_ENTRY = 'SuperMonoAgent/SuperMonoAgent.exe'
_VERSION = re.compile(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}')
_PREFERENCE = 'direct.json'
_UNAVAILABLE = {'ok': False, 'error': 'unavailable'}
_DENIED = {'ok': False, 'error': 'permission_denied'}


def _read(path, limit):
    with _plain_file(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError
    obj = decode_json(raw.decode('utf-8-sig'))
    if type(obj.get('schema')) is not int or obj['schema'] != 1:
        raise ValueError
    return obj


def _installed_root():
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        raise ValueError
    executable = Path(sys.executable)
    if (not executable.is_absolute() or '..' in executable.parts
            or len(executable.parents) < 4 or executable.name.casefold() != 'supermonoagent.exe'
            or executable.parent.name.casefold() != 'supermonoagent'):
        raise ValueError
    version = executable.parents[1]
    if version.parent.name.casefold() != 'versions' or not _VERSION.fullmatch(version.name):
        raise ValueError
    root = version.parent.parent
    _plain_file(executable)
    _plain_file(executable.with_name('sma-direct.exe'))
    try:
        (root / '.updates-disabled').lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError
    pointer = _read(root / 'current.json', 16384)
    if pointer.get('version') != version.name or pointer.get('entry') != _ENTRY:
        raise ValueError
    return root, _read(root / 'config.json', 32768)


def settings():
    try:
        root, config = _installed_root()
    except (OSError, ValueError):
        return dict(_UNAVAILABLE)
    try:
        preference = _read(root / _PREFERENCE, 256)
    except FileNotFoundError:
        enabled = config.get('direct_webrtc') is True
    except (OSError, ValueError):
        enabled = False
    else:
        enabled = preference.keys() == {'schema', 'enabled'} and preference['enabled'] is True
    return {'ok': True, 'enabled': enabled}


def save(params, *, allowed):
    if not isinstance(params, dict) or params.keys() != {'enabled'} or type(params['enabled']) is not bool:
        return {'ok': False, 'error': 'invalid_input'}
    if not allowed():
        return dict(_DENIED)
    temporary = None
    try:
        root, _ = _installed_root()
        target = root / _PREFERENCE
        payload = b'{"schema":1,"enabled":true}\n' if params['enabled'] else b'{"schema":1,"enabled":false}\n'
        with tempfile.NamedTemporaryFile(mode='wb', dir=root, prefix='.direct-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if _installed_root()[0] != root:
            raise ValueError
        try:
            _plain_file(target)
        except FileNotFoundError:
            pass
        if not allowed():
            return dict(_DENIED)
        os.replace(temporary, target)
        return {'ok': True, 'enabled': params['enabled']}
    except (OSError, ValueError):
        return dict(_UNAVAILABLE)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
