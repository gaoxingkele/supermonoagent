import asyncio
from copy import deepcopy
import json
import os
from types import SimpleNamespace

import pytest

from supermonoagent import desktop, desktop_cockpit as cockpit
from supermonoagent.conversation_sources import private_file
from supermonoagent.protocol import OP_HELLO, OP_HELLO_OK, OP_JOURNAL, pack_json, unpack, unpack_json


@pytest.fixture
def profile_files(tmp_path):
    def write(name, content):
        file = tmp_path / name
        file.write_text(content, encoding='utf-8')
        return private_file(file)

    write('routes.json', '{}')
    write('owner-token', 'fixture-cockpit-token')
    write('providers.env', 'deepseek_api_key=synthetic-key')
    write('claude.env', 'deepseek_api_key=synthetic-key')
    write('glm-coding.env', 'GLM_CODING_PLAN_API_KEY=synthetic.coding')
    write('sources.json', json.dumps([
        {'source_id': 'fixture', 'endpoint': 'ws://127.0.0.1:18104/ws',
         'room': '', 'token_file': 'owner-token'},
    ]))
    (tmp_path / 'project').mkdir()
    (tmp_path / 'codex-readers').mkdir()
    document = {
        'version': 1, 'workspace_routes_file': 'routes.json', 'ui_update_dir': 'updates',
        'collector': {'port': 18103, 'state_dir': 'collector-state', 'project_dir': 'project',
                      'providers': ['deepseek'], 'provider_file': 'providers.env', 'sources_file': 'sources.json'},
        'targets': [{'port': 18104, 'state_dir': 'target-state', 'token_file': 'owner-token',
                     'deepseek_provider_file': 'claude.env', 'glm_coding_provider_file': 'glm-coding.env',
                     'codex_passive_runtime_dir': 'codex-readers'}],
    }
    return document, lambda value: write('profile.json', json.dumps(value))


def test_profile_fields_resolve_without_creating_directories(profile_files, tmp_path, monkeypatch):
    document, write = profile_files
    monkeypatch.chdir(tmp_path.parent)
    profile = cockpit.load_profile(write(document), primary_port=18101)
    assert profile.collector_port == 18103
    assert profile.collector_state == tmp_path / 'collector-state'
    assert profile.workspace_routes_file == tmp_path / 'routes.json'
    assert profile.ui_update_dir == tmp_path / 'updates'
    assert not profile.collector_state.exists()
    assert not profile.ui_update_dir.exists()


def test_provider_files_keep_existing_reader_permissions(profile_files, monkeypatch):
    document, write = profile_files
    checked = []

    def owner_file(path):
        checked.append(path.name)
        return private_file(path)

    monkeypatch.setattr(cockpit, 'check_private_file', owner_file)
    cockpit.load_profile(write(document), primary_port=18101)
    assert checked == ['profile.json', 'owner-token']


@pytest.fixture
def expanded_sources(profile_files, tmp_path):
    document, write = profile_files
    current = tmp_path / 'sources.json'
    previous = tmp_path / 'previous-sources.json'
    original = json.loads(current.read_text(encoding='utf-8'))
    previous.write_text(json.dumps(original), encoding='utf-8')
    private_file(previous)
    additional = {'source_id': 'added', 'endpoint': 'ws://127.0.0.1:18105/ws',
                  'room': '', 'token_file': 'owner-token'}
    current.write_text(json.dumps([*original, additional]), encoding='utf-8')
    document['collector']['previous_sources_file'] = previous.name
    return document, write, current, previous


@pytest.mark.parametrize('case', ['same-roster', 'changed-credential', 'missing-file', 'untrusted-current', 'untrusted-previous'])
def test_profile_rejects_invalid_collector_migration(expanded_sources, tmp_path, monkeypatch, case):
    document, write, current, previous = expanded_sources
    if case == 'same-roster':
        current.write_text(previous.read_text(encoding='utf-8'), encoding='utf-8')
    elif case == 'changed-credential':
        alternate_token = tmp_path / 'alternate-token'
        alternate_token.write_text('synthetic-alternate-token', encoding='utf-8')
        private_file(alternate_token)
        entries = json.loads(current.read_text(encoding='utf-8'))
        entries[0]['token_file'] = alternate_token.name
        current.write_text(json.dumps(entries), encoding='utf-8')
    elif case == 'missing-file':
        document['collector']['previous_sources_file'] = 'missing.json'
    else:
        untrusted = current if case == 'untrusted-current' else previous
        checked = cockpit.check_private_file

        def check(path):
            if path == untrusted:
                raise ValueError('synthetic-permission-error')
            return checked(path)

        monkeypatch.setattr(cockpit, 'check_private_file', check)

    with pytest.raises(cockpit.CockpitProfileError, match='Cockpit profile is invalid') as result:
        cockpit.load_profile(write(document), primary_port=18101)
    assert 'synthetic-' not in str(result.value)
    assert not (tmp_path / 'collector-state').exists()


def test_private_agy_marker_keeps_the_existing_profile_compatible(profile_files, tmp_path):
    document, write = profile_files
    profile_path = write(document)
    first = cockpit.load_profile(profile_path, primary_port=18101)
    assert first._collector.providers == ('deepseek',)
    first.collector_state.mkdir()
    marker = first.collector_state / 'agy-question.enabled'
    marker.touch()
    private_file(marker)
    enabled = cockpit.load_profile(profile_path, primary_port=18101)
    assert enabled._collector.providers == ('deepseek', 'agy')
    assert dict(enabled._collector.environment)['SUPERMONO_COORDINATOR_PROVIDERS'] == 'deepseek,agy'
    assert json.loads(profile_path.read_text()) == document


@pytest.mark.parametrize('modifier', [
    lambda p: p.update(version=True),
    lambda p: p.update(workspace_routes_file='absent-routes.json'),
    lambda p: p.update(environment={'SECRET': 'value'}),
    lambda p: p['collector'].update(port=18101),
    lambda p: p['collector'].update(providers=['deepseek', 'deepseek']),
    lambda p: p['collector'].update(providers=['  ']),
    lambda p: p['collector'].update(port=True),
    lambda p: p['targets'][0].update(port=p['collector']['port']),
    lambda p: p['targets'][0].update(state_dir=p['collector']['state_dir']),
    lambda p: p['targets'][0].update(host='192.0.2.1'),
    lambda p: p['targets'][0].update(token='never-in-the-profile'),
    lambda p: p['targets'][0].update(token_file='not-there'),
])
def test_invalid_profiles_fail_closed(profile_files, modifier):
    original, write = profile_files
    document = deepcopy(original)
    modifier(document)
    with pytest.raises(cockpit.CockpitProfileError, match='Cockpit profile is invalid') as result:
        cockpit.load_profile(write(document), primary_port=18101)
    assert 'never-in-the-profile' not in str(result.value)


def test_occupied_port_conflict_prevents_companion_launch(profile_files, monkeypatch):
    document, write = profile_files
    profile = cockpit.load_profile(write(document), primary_port=18101)
    launched = []
    monkeypatch.setattr(desktop, 'port_open', lambda host, port: port == 18103)
    monkeypatch.setattr(cockpit, '_start_companion', launched.append)
    with pytest.raises(cockpit.CockpitProfileError, match='18103.*authenticated'):
        profile.start()
    assert not launched
    assert not profile.collector_state.exists()


@pytest.mark.parametrize('migration', [False, True])
def test_cold_start_and_reopen_use_role_environment_and_do_not_stop(request, profile_files, monkeypatch, migration):
    if migration:
        document, write, _, previous = request.getfixturevalue('expanded_sources')
    else:
        document, write = profile_files
    profile = cockpit.load_profile(write(document), primary_port=18101)
    launched = []
    verification = []
    active = {}

    def spawn(args, **kwargs):
        port = int(args[args.index('--port') + 1])
        assert args[args.index('--host') + 1] == '127.0.0.1'
        assert '--no-relay' in args and '--no-log-window' in args
        assert '--token' not in args and all('fixture-cockpit-token' not in arg for arg in args)
        assert kwargs['close_fds'] and kwargs['stdout'] == kwargs['stderr'] == cockpit.subprocess.DEVNULL
        if os.name == 'nt':
            assert kwargs['creationflags'] & cockpit.subprocess.CREATE_NO_WINDOW
        launched.append((port, args, kwargs['env']))
        process = SimpleNamespace(pid=port * 2, poll=lambda: None)
        active[port] = process
        return process

    def verify(companion):
        verification.append(companion.port)
        return active[companion.port].pid

    monkeypatch.setattr(desktop, 'port_open', lambda host, port: port in active)
    monkeypatch.setattr(cockpit, '_verify_listener', verify)
    monkeypatch.setattr(cockpit.subprocess, 'Popen', spawn)
    monkeypatch.setenv('SUPERMONO_COORDINATOR_GEMINI_KEY', 'never-inherited')
    monkeypatch.setenv('SUPERMONO_COCKPIT_PREVIOUS_SOURCES_FILE', 'never-inherited')
    monkeypatch.setenv('SUPERMONO_TOKEN_FILE', 'never-inherited')
    monkeypatch.setenv('SUPERMONO_DIRECT_STUN_SERVERS', 'never-inherited')
    monkeypatch.setenv('SUPERMONO_CODEX_PASSIVE_RUNTIME_DIR', 'never-inherited')
    with pytest.raises(cockpit.CockpitProfileError, match='18104'):
        profile.start(start_missing=False)
    assert not launched and not profile.collector_state.exists()
    profile.start()
    assert [port for port, _, _ in launched] == [18104, 18103]
    (_, target_args, target_env), (_, collector_args, collector_env) = launched
    assert '--token-file' in target_args and '--token-file' not in collector_args
    assert target_env['SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE'].endswith('claude.env')
    assert target_env['SUPERMONO_MANAGED_GLM_CODING_ENV_FILE'].endswith('glm-coding.env')
    assert target_env['SUPERMONO_CODEX_PASSIVE_RUNTIME_DIR'].endswith('codex-readers')
    assert 'SUPERMONO_COORDINATOR' not in target_env
    assert 'SUPERMONO_COCKPIT_SOURCES_FILE' not in target_env
    migration_env = 'SUPERMONO_COCKPIT_PREVIOUS_SOURCES_FILE'
    assert migration_env not in target_env
    if migration:
        assert collector_env[migration_env] == str(previous)
    else:
        assert migration_env not in collector_env
    assert collector_env['SUPERMONO_COCKPIT_SOURCES_FILE'].endswith('sources.json')
    assert collector_env['SUPERMONO_COORDINATOR_ENV_FILE'].endswith('providers.env')
    assert collector_env['SUPERMONO_COORDINATOR_PROVIDERS'] == 'deepseek'
    assert 'SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE' not in collector_env
    assert 'SUPERMONO_MANAGED_GLM_CODING_ENV_FILE' not in collector_env
    assert 'SUPERMONO_CODEX_PASSIVE_RUNTIME_DIR' not in collector_env
    assert all('never-inherited' not in env.values() for env in (target_env, collector_env))
    profile.start()
    profile.start(start_missing=False)
    assert len(launched) == 2
    assert verification == [18104, 18103] * 3


def test_matching_installation_must_precede_owner_token_and_scope(profile_files, monkeypatch):
    document, write = profile_files
    profile = cockpit.load_profile(write(document), primary_port=18101)

    class Peer:
        def __init__(self, installation, *, owner=True, endpoint='ws://127.0.0.1:18104/ws'):
            self.installation, self.owner, self.endpoint = installation, owner, endpoint
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            pass

        async def send(self, frame):
            op, payload = unpack(frame)
            self.calls.append((op, unpack_json(payload)))

        async def recv(self):
            op, payload = self.calls[-1]
            if op == OP_HELLO:
                return pack_json(OP_HELLO_OK, {'host_installation_id': self.installation,
                    'service': {'owner_authenticated': self.owner, 'ok': True, 'pid': 1234}})
            return pack_json(OP_JOURNAL, {'request_id': payload['request_id'], 'ok': True, 'result': {
                'enabled': True, 'sources': [{'source_id': 'fixture', 'endpoint': self.endpoint, 'room': ''}],
                'providers': [{'provider': 'deepseek_api', 'model': 'synthetic'}],
            }})

    fake = Peer('other-installation')

    def connect(endpoint, **options):
        assert endpoint == 'ws://127.0.0.1:18103/ws'
        assert options['proxy'] is None
        return fake

    monkeypatch.setattr(cockpit, '_PinnedSocket', connect)
    with pytest.raises(ValueError):
        asyncio.run(cockpit._probe(profile._collector, 'expected-installation', 'test-owner'))
    assert fake.calls == [(OP_HELLO, cockpit._HELLO)]

    fake = Peer('expected-installation', owner=False)
    with pytest.raises(ValueError):
        asyncio.run(cockpit._probe(profile._collector, 'expected-installation', 'test-owner'))
    assert fake.calls == [(OP_HELLO, cockpit._HELLO)]

    fake = Peer('expected-installation', endpoint='ws://127.0.0.1:18199/ws')
    with pytest.raises(ValueError):
        asyncio.run(cockpit._probe(profile._collector, 'expected-installation', 'test-owner'))
    assert fake.calls[1] == (OP_HELLO, {**cockpit._HELLO, 'token': 'test-owner'})
    assert fake.calls[2][1]['action'] == 'cockpit_feed_list'

    fake = Peer('expected-installation')
    assert asyncio.run(cockpit._probe(profile._collector, 'expected-installation', 'test-owner')) == 1234


def test_changed_target_token_fails_without_dialing(profile_files, monkeypatch):
    document, write = profile_files
    profile = cockpit.load_profile(write(document), primary_port=18101)
    [target] = profile._targets
    journal_dir = target.state_dir / 'journals'
    journal_dir.mkdir(parents=True)
    (journal_dir / '.host-installation-id').write_text('expected-installation', encoding='ascii')
    (target.state_dir / 'token').write_text('old-saved-token', encoding='utf-8')

    async def unexpected_probe(*args):
        pytest.fail('A mismatching configured owner token must be caught before dialing.')

    monkeypatch.setattr(cockpit, '_probe', unexpected_probe)
    with pytest.raises(cockpit.CockpitProfileError, match='18104.*authenticated') as result:
        cockpit._verify_listener(target)
    assert not {'old-saved-token', 'fixture-cockpit-token'} & set(str(result.value).split())
