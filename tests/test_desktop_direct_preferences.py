import json
import os
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from supermonoagent import desktop_direct_preferences as preferences
from supermonoagent.desktop_assistant import DesktopAssistant


@pytest.fixture
def installed(tmp_path, monkeypatch):
    root = tmp_path / 'Installed Application'
    executable = root / 'versions/0.2.104/SuperMonoAgent/SuperMonoAgent.exe'
    executable.parent.mkdir(parents=True)
    executable.touch()
    executable.with_name('sma-direct.exe').touch()
    (root / 'current.json').write_text(json.dumps({
        'schema': 1, 'version': '0.2.104', 'entry': 'SuperMonoAgent/SuperMonoAgent.exe',
    }), encoding='utf-8')
    (root / 'config.json').write_text('{"schema":1,"direct_webrtc":true,"token_file":"private-marker"}',
                                    encoding='utf-8')
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(executable))
    return root, executable


def test_installed_preference_overrides_legacy_and_changes_only_bool_file(installed):
    root, _ = installed
    config = (root / 'config.json').read_bytes()
    pointer = (root / 'current.json').read_bytes()
    assert preferences.settings() == {'ok': True, 'enabled': True}
    assert not (root / 'direct.json').exists()
    for value in (False, True):
        assert preferences.save({'enabled': value}, allowed=lambda: True) == {'ok': True, 'enabled': value}
        assert json.loads((root / 'direct.json').read_bytes()) == {'schema': 1, 'enabled': value}
        assert preferences.settings() == {'ok': True, 'enabled': value}
    assert (root / 'config.json').read_bytes() == config and (root / 'current.json').read_bytes() == pointer
    assert not list(root.glob('.direct-*.tmp'))


def test_version_independent_preference_only_exposed_by_current_exe(installed, monkeypatch):
    root, _ = installed
    assert preferences.save({'enabled': False}, allowed=lambda: True)['ok']
    newest = root / 'versions/0.2.105/SuperMonoAgent/SuperMonoAgent.exe'
    newest.parent.mkdir(parents=True)
    newest.touch()
    newest.with_name('sma-direct.exe').touch()
    pointer = root / 'current.json'
    current = json.loads(pointer.read_bytes())
    pointer.write_text(json.dumps({**current, 'version': '0.2.105'}), encoding='utf-8')
    assert preferences.settings() == {'ok': False, 'error': 'unavailable'}
    monkeypatch.setattr(sys, 'executable', str(newest))
    assert preferences.settings() == {'ok': True, 'enabled': False}


@pytest.mark.parametrize('raw', [
    b'not json', b'{"schema":1,"enabled":"true"}', b'{"schema":true,"enabled":true}',
    b'{"schema":1,"enabled":true,"enabled":true}', b'{"schema":1,"enabled":true,"key":123}',
    b'{"schema":2,"enabled":true}', b' ' * 260 + b'{"schema":1,"enabled":true}',
])
def test_bad_managed_preference_disables_legacy_fallback_and_is_repairable(installed, raw):
    root, _ = installed
    marker = root / 'direct.json'
    marker.write_bytes(raw)
    assert preferences.settings() == {'ok': True, 'enabled': False}
    assert preferences.save({'enabled': True}, allowed=lambda: True) == {'ok': True, 'enabled': True}
    assert json.loads(marker.read_bytes()) == {'schema': 1, 'enabled': True}


@pytest.mark.parametrize('failure', ['portable', 'wrong-version', 'wrong-entry', 'bad-schema', 'no-peer', 'removing'])
def test_only_current_installed_window_can_write(installed, monkeypatch, failure):
    root, exe = installed
    pointer = root / 'current.json'
    state = json.loads(pointer.read_bytes())
    if failure == 'portable':
        monkeypatch.setattr(sys, 'frozen', False)
    elif failure == 'wrong-version':
        state['version'] = '0.2.105'
    elif failure == 'wrong-entry':
        state['entry'] = '../SuperMonoAgent.exe'
    elif failure == 'bad-schema':
        state['schema'] = True
    elif failure == 'no-peer':
        exe.with_name('sma-direct.exe').unlink()
        exe.with_name('sma-direct.exe').mkdir()
    elif failure == 'removing':
        (root / '.updates-disabled').touch()
    pointer.write_text(json.dumps(state), encoding='utf-8')
    assert preferences.settings() == {'ok': False, 'error': 'unavailable'}
    assert preferences.save({'enabled': True}, allowed=lambda: True) == {'ok': False, 'error': 'unavailable'}
    assert not (root / 'direct.json').exists()


def test_preferences_do_not_follow_links_or_replace_original_on_write_error(installed, tmp_path, monkeypatch):
    root, _ = installed
    outside = tmp_path / 'external-target.json'
    outside.write_bytes(b'{"schema":1,"enabled":true}')
    marker = root / 'direct.json'
    os.link(outside, marker)
    assert preferences.settings() == {'ok': True, 'enabled': False}
    assert preferences.save({'enabled': False}, allowed=lambda: True) == {'ok': False, 'error': 'unavailable'}
    assert marker.read_bytes() == outside.read_bytes()
    marker.unlink()
    previous = b'{"schema":1,"enabled":true}\n'
    marker.write_bytes(previous)

    def fail(*_):
        raise OSError('fixture path and secret')

    monkeypatch.setattr(preferences.os, 'replace', fail)
    assert preferences.save({'enabled': False}, allowed=lambda: True) == {'ok': False, 'error': 'unavailable'}
    assert marker.read_bytes() == previous and not list(root.glob('.direct-*.tmp'))


def test_native_origin_guard_and_strict_save_payload(installed):
    root, _ = installed
    original = 'http://127.0.0.1:8811/workspace?native_window=fixture'
    current = [original]
    assistant = DesktopAssistant.__new__(DesktopAssistant)
    assistant._origin, assistant._closed = urlsplit(original), False
    assistant._window = SimpleNamespace(get_current_url=lambda: current[0])
    for value in ({}, {'enabled': 1}, {'enabled': 'false'}, {'enabled': False, 'extra': True}, None):
        assert assistant.direct_host_save(value) == {'ok': False, 'error': 'invalid_input'}
    assert assistant.direct_host_settings() == {'ok': True, 'enabled': True}
    current[0] = original.replace('fixture', 'other')
    assert assistant.direct_host_settings() == {'ok': False, 'error': 'permission_denied'}
    assert assistant.direct_host_save({'enabled': False}) == {'ok': False, 'error': 'permission_denied'}
    assert not (root / 'direct.json').exists()
    allowed = iter([True, False])
    assert preferences.save({'enabled': False}, allowed=lambda: next(allowed)) == {
        'ok': False, 'error': 'permission_denied'}
    assert not (root / 'direct.json').exists() and not list(root.glob('.direct-*.tmp'))
