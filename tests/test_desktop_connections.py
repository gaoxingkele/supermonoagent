from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import urlsplit

from supermonoagent.desktop_assistant import DesktopAssistant
from supermonoagent.desktop_connections import DesktopConnections


def workspace(identity='host-one', **options):
    return {'id': identity, 'name': 'Fixture computer', 'relay': 'wss://relay.example.test/ws',
            'code': 'test-room', 'authMode': 'manual', **options}


def test_desktop_connections_reopen_without_using_the_webview_origin(tmp_path):
    path = tmp_path / 'workspace-connections'
    store = DesktopConnections(path)
    assert store.load() == {'ok': True, 'initialized': False, 'workspaces': [], 'profiles': []}
    assert not path.exists()
    kept = workspace(remembered_token='explicit-synthetic-token')
    one_time = workspace('host-two')
    profile = {'id': 'profile-one', 'endpoint': 'wss://relay.example.test/ws', 'code': '',
               'excludedRooms': ['not-selected'], 'remembered_token': 'relay-fixture-token'}
    assert store.update({'seed': {'workspaces': [kept, one_time], 'profiles': [profile]}}) == {'ok': True}
    reopened = DesktopConnections(path)
    assert reopened.load() == {'ok': True, 'initialized': True, 'workspaces': [kept, one_time], 'profiles': [profile]}
    assert reopened.update({'kind': 'workspace', 'entry': workspace()}) == {'ok': True}
    assert reopened.update({'kind': 'profile', 'remove': profile['id']}) == {'ok': True}
    assert reopened.update({'kind': 'workspace', 'remove': one_time['id']}) == {'ok': True}
    assert DesktopConnections(path).load()['workspaces'] == [workspace()]
    assert DesktopConnections(path).load()['profiles'] == []
    assert reopened.update({'kind': 'workspace', 'remove': kept['id']}) == {'ok': True}
    assert reopened.update({'seed': {'workspaces': [kept], 'profiles': [profile]}}) == {'ok': True}
    assert reopened.load() == {'ok': True, 'initialized': True, 'workspaces': [], 'profiles': []}


def test_validation_rejects_credentials_in_urls_and_account_sessions(tmp_path):
    store = DesktopConnections(tmp_path / 'workspace-connections')
    for invalid in (workspace('local'), workspace(relay='ws://other.example/ws'),
                    workspace(relay='wss://user:pass@relay.example/ws'),
                    workspace(relay='wss://relay.example/ws?token=secret'),
                    workspace(authMode='account', remembered_token='fixture-account-session'),
                    workspace(remembered_token='header\ninjection')):
        assert store.update({'kind': 'workspace', 'entry': invalid}) == {'ok': False, 'error': 'invalid_input'}
    assert not store.path.exists()


def test_two_desktop_windows_preserve_independent_connection_edits(tmp_path):
    directory = tmp_path / 'workspace-connections'

    def save(index):
        return DesktopConnections(directory).update({'kind': 'workspace', 'entry': workspace(f'host-{index}')})

    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(save, range(8))) == [{'ok': True}] * 8
    assert {entry['id'] for entry in DesktopConnections(directory).load()['workspaces']} == {
        f'host-{index}' for index in range(8)}


def test_native_connection_database_requires_the_authorized_local_workspace(tmp_path):
    target = 'http://127.0.0.1:6971/workspace?native_window=owner-window'
    assistant = DesktopAssistant.__new__(DesktopAssistant)
    assistant._origin = urlsplit(target)
    assistant._closed = False
    assistant._window = SimpleNamespace(get_current_url=lambda: target)
    assistant._workspace_connections = DesktopConnections(tmp_path / 'workspace-connections')
    mutation = {'kind': 'workspace', 'entry': workspace()}
    assert assistant.workspace_connections_update(mutation) == {'ok': True}
    assert assistant.workspace_connections_load()['workspaces'] == [workspace()]
    target = target.replace('owner-window', 'another-window')
    assert assistant.workspace_connections_load() == {'ok': False, 'error': 'permission_denied'}
    assert assistant.workspace_connections_update(mutation) == {'ok': False, 'error': 'permission_denied'}
