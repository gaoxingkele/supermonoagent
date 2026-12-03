import asyncio
import json
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from supermonoagent import managed_conversation
from supermonoagent.conversation_contract import JournalError
from supermonoagent.conversation_store import managed_creation_ids
from supermonoagent.daemon import Daemon
from supermonoagent.managed_process import ManagedProcessError
from supermonoagent.protocol import OP_HELLO, OP_JOURNAL, unpack
from supermonoagent.protocol import pack_json
from supermonoagent.managed_conversation import ManagedConversationService
from test_managed_conversation import FakeDriver
from test_client_integration import isolated_host
from websockets.asyncio.client import connect
from supermonoagent.hub import Session
from test_windows import FakePty


class FakeManagedService:
    def __init__(self):
        self.calls = []
        self.closed = False

    async def handle(self, action, params, **kwargs):
        assert kwargs['authorize']()
        self.calls.append((action, params, kwargs['owner_scope']))
        return {'state': 'starting'}

    async def aclose(self):
        self.closed = True


def test_managed_control_requires_separate_negotiation_and_never_falls_to_archive(tmp_path):
    async def run():
        with patch('supermonoagent.daemon.STATE', tmp_path):
            daemon = Daemon('owner')
        daemon.hub.persist = False
        service = FakeManagedService()
        daemon.managed = daemon.hub.managed_service = service
        class JournalIdentity:
            def owner_scope(self, token, **_kwargs):
                assert token == 'owner'
                return 'stable-owner'
            async def aclose(self):
                pass
        daemon.journals = JournalIdentity()
        client = daemon.hub.attach(asyncio.Queue(), token='owner')
        request = json.dumps(dict(request_id='create-one', action='create_managed',
            params=dict(session_id='native', process_generation='generation', provider='claude', nonce='nonce'))).encode()
        client.conversation_journal = True
        frames, close = await daemon._op(client, OP_JOURNAL, request)
        assert close is None
        assert json.loads(unpack(frames[0])[1])['error'] == 'not_negotiated'
        assert not service.calls
        frames, _ = await daemon._op(client, OP_HELLO, json.dumps(dict(token='owner', multiplex=True,
            conversation_journal=1, managed_conversation=1)).encode())
        assert json.loads(unpack(frames[0])[1])['capabilities']['managed_conversation'] == 1
        frames, close = await daemon._op(client, OP_JOURNAL, request)
        assert close is None
        assert json.loads(unpack(frames[0])[1])['ok'] is True
        assert service.calls[0][0] == 'create_managed'
        bad = json.loads(request)
        bad['params']['cwd'] = 'C:/caller-selected'
        frames, _ = await daemon._op(client, OP_JOURNAL, json.dumps(bad).encode())
        assert json.loads(unpack(frames[0])[1])['ok'] is False
        assert len(service.calls) == 1
        await daemon.close_sidecars()
        assert service.closed
    asyncio.run(run())


def test_legacy_controls_cannot_close_or_reassign_managed_sessions(tmp_path):
    async def run():
        with patch('supermonoagent.daemon.STATE', tmp_path):
            daemon = Daemon('owner')
        daemon.hub.persist = False
        daemon.hub.pty_factory = lambda *_: FakePty()
        daemon.hub.attach_loop(asyncio.get_running_loop())
        group = daemon.hub.add_group('managed group', owner=daemon.token)
        window = daemon.hub.open_window(group_id=group.id, owner=daemon.token)
        target = Session('managed-guard', window.id, 'claude', '.', FakePty(),
                         interaction_mode='managed', provider='claude')
        daemon.hub.sessions[target.id] = window.sessions[target.id] = target
        owner = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
        relay, code, generation = 'ws://127.0.0.1:6770/ws', 'room', object()
        daemon._relay_generations[relay] = generation
        daemon.relay_bindings.bind(relay, code, 'account-a', daemon.token)
        delegated = daemon.delegated_client(relay, code, generation, 1,
            {'account': 'account-a', 'expires': time.time() + 300}, 'relay-test')
        assert delegated is not None and daemon.client_authorized(delegated)
        try:
            for client in (owner, delegated):
                for op, body in [(9, {'session': target.id}), (9, {'window': window.id}),
                    (6, {'window': window.id, 'shell': 'cmd'}),
                    (15, {'action': 'move', 'window': window.id, 'group': 'default'}),
                    (15, {'action': 'delete', 'id': group.id}),
                    (15, {'action': 'rename', 'id': group.id, 'channel': 'different-room'})]:
                    frames, close = await daemon._op(client, op, json.dumps(body).encode())
                    assert close is None and frames
                    assert daemon.hub.sessions.get(target.id) is target
                    assert list(window.sessions) == [target.id]
                    assert window.group_id == group.id and group.id in daemon.hub.groups
                    assert daemon.hub.groups[group.id].channel != 'different-room'
            native_window = daemon.hub.open_window(owner=daemon.token)
            native = daemon.hub.open_cli(native_window.id, 'cmd')
            await daemon._op(delegated, 9, json.dumps({'session': native.id}).encode())
            assert native.id not in daemon.hub.sessions
        finally:
            for wid in list(daemon.hub.windows):
                daemon.hub.close_window(wid)
            await daemon.close_sidecars()
    asyncio.run(run())


def test_real_socket_managed_acceptance_uses_canonical_journal_and_keeps_native_session():
    async def run():
        async with isolated_host() as (daemon, direct, _relay):
            await daemon.managed.aclose()
            drivers = []
            def factory(*args, **kwargs):
                driver = FakeDriver(*args, **kwargs)
                drivers.append(driver)
                return driver
            service = ManagedConversationService(daemon.hub, daemon.journals,
                credential_authorized=daemon._managed_credential_authorized, driver_factory=factory)
            daemon.managed = daemon.hub.managed_service = daemon.journals.managed_sources = service
            original = daemon.hub.open_window('Native anchor', owner=daemon.token)
            anchor = daemon.hub.open_cli(original.id, 'cmd')
            async with connect(direct) as ws:
                async def result(op, rid=None):
                    async with asyncio.timeout(10):
                        async for raw in ws:
                            if not isinstance(raw, bytes):
                                continue
                            actual, body = unpack(raw)
                            if actual == op:
                                value = json.loads(body)
                                if rid is None or value.get('request_id') == rid:
                                    return value
                async def rpc(action, params, rid='rpc'):
                    await ws.send(pack_json(OP_JOURNAL, dict(request_id=rid, action=action, params=params)))
                    response = await result(OP_JOURNAL, rid)
                    assert response['ok'], response
                    return response['result']
                await ws.send(pack_json(OP_HELLO, dict(token=daemon.token, multiplex=True,
                    conversation_journal=1, managed_conversation=1)))
                hello = await result(2)
                assert hello['capabilities']['managed_conversation'] == 1
                created = await rpc('create_managed', dict(session_id=anchor.id,
                    process_generation=anchor.process_generation, provider='codex', nonce='new-mode'))
                target = {name: created[name] for name in ('window_id', 'session_id', 'process_generation', 'journal_id')}
                for _ in range(200):
                    state = await rpc('managed_status', target)
                    if state['state'] == 'ready':
                        break
                    await asyncio.sleep(.01)
                assert state['state'] == 'ready'
                accepted = await rpc('submit_managed', dict(target, nonce='human-one', text='original human request'))
                assert accepted['state'] == 'accepted'
                assert accepted['seq'] > 0
                again = await rpc('submit_managed', dict(target, nonce='human-one', text='original human request'))
                assert again['event_id'] == accepted['event_id']
                await asyncio.wait_for(drivers[0].entered.wait(), 3)
                assert len(drivers[0].sent) == 1
                page = await rpc('read_page', dict(journal_id=target['journal_id'], projection='conversation'))
                inputs = [item for item in page['events'] if item['kind'] == 'user_input']
                assert len(inputs) == 1 and inputs[0]['preview'] == 'original human request'
                assert daemon.hub.sessions[anchor.id] is anchor
                assert not anchor.pty.written
    asyncio.run(run())


def test_empty_workspace_managed_support_is_native_owned_and_creation_is_exact(tmp_path, monkeypatch):
    from test_coordinator_rpc import hello
    from test_worker_rpc import _request, _rpc

    cwd = [str(tmp_path)]
    monkeypatch.setattr('supermonoagent.pty.default_cwd', lambda: cwd[0])

    async def run():
        async with isolated_host() as (daemon, direct, relay):
            managed = daemon.managed
            owned = daemon.hub.add_group('New folder', 'fixture-workspace', daemon.token)
            another = daemon.hub.add_group('Another folder', 'fixture-other', daemon.token)
            other_token = daemon.accounts.register('workspace@example.test', 'isolated-password')
            foreign = daemon.hub.ensure_owner(other_token)
            starts, probes, raw = [], [], []
            config = SimpleNamespace(key='secret-fixture-never-published')
            managed.deepseek_profile = config
            states = {'codex': 'available', 'claude': 'available'}

            async def probe(provider, _configured):
                probes.append(provider)
                state = states[provider]
                return {'provider': provider, 'state': state, **(
                    {'version': '2.1.310' if provider == 'claude' else '0.167.0'} if state == 'available' else {})}

            def spawn(*args):
                raw.append(args)
                pytest.fail('No native process may be opened for a managed workspace.')

            def driver(provider, project, binding, emit, can_send, **options):
                starts.append((provider, project, options))
                return FakeDriver(provider, project, binding, emit, can_send, **options)

            monkeypatch.setattr(managed, '_probe_provider', probe)
            monkeypatch.setattr(managed, 'driver_factory', driver)
            monkeypatch.setattr(daemon.hub, 'pty_factory', spawn)
            async with connect(relay) as remote, connect(direct) as local, connect(direct) as peer, connect(direct) as other:
                caps = (await hello(remote, daemon.token, relay=True))['capabilities']
                assert 'managed_workspace_create' not in caps
                assert (await _request(remote, 'managed_workspace_status', group=owned.id))['error'] == 'permission_denied'
                assert (await _request(remote, 'create_managed_workspace', group=owned.id, provider='codex',
                                       workspace_scope='0' * 64, nonce='remote'))['error'] == 'permission_denied'
                assert 'managed_workspace_create' not in (await hello(other, other_token))['capabilities']
                assert (await _request(other, 'managed_workspace_status', group=foreign.id))['error'] == 'permission_denied'
                legacy_viewer = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
                legacy_viewer.native_local = True
                assert 'managed_workspace_create' not in await readiness_hello(daemon, legacy_viewer, managed=False)
                daemon.relay_bindings.bind(relay, 'local-test', 'workspace-delegation', daemon.token)
                delegated = daemon.delegated_client(relay, 'local-test', daemon._relay_generations[relay], 1,
                    {'account': 'workspace-delegation', 'expires': time.time() + 60}, 'relay-workspace-test')
                assert delegated is not None and 'managed_workspace_create' not in await readiness_hello(daemon, delegated)
                # The local frontend can authenticate a native owner with a
                # tokenless SMP HELLO over the exact IPv4 loopback endpoint.
                cap = (await hello(local, ''))['capabilities']
                assert cap['managed_workspace_create'] == cap['managed_provider_readiness'] == 1
                await hello(peer, daemon.token)
                assert (await _request(local, 'managed_workspace_status', group=foreign.id))['error'] == 'not_authorized'
                assert (await _request(local, 'managed_workspace_status', group=owned.id, cwd='untrusted'))[
                    'error'] == 'invalid_request'
                assert not probes and not daemon.hub.windows and not daemon.hub.sessions

                preview = await _rpc(local, 'managed_workspace_status', group=owned.id)
                assert preview['group'] == owned.id and preview['cwd'] == cwd[0]
                assert len(preview['workspace_scope']) == 64 and preview['profiles'][0]['profile'] == 'claude_deepseek'
                assert config.key not in json.dumps(preview)
                assert not starts and not daemon.hub.windows and not daemon.hub.sessions
                request = dict(group=owned.id, workspace_scope=preview['workspace_scope'], provider='claude',
                               profile='claude_deepseek', nonce='one-empty-workspace')
                cwd[0] = str(tmp_path / 'changed')
                stale = await _request(local, 'create_managed_workspace', **request)
                cwd[0] = str(tmp_path)
                assert stale['error'] == 'preview_stale' and not starts and not daemon.hub.sessions
                states['codex'] = 'unsupported'
                assert (await _request(local, 'create_managed_workspace', **request))['error'] == 'preview_stale'
                limited = await _rpc(local, 'managed_workspace_status', group=owned.id)
                assert (await _request(local, 'create_managed_workspace', group=owned.id,
                                       workspace_scope=limited['workspace_scope'], provider='codex', nonce='unsupported'))[
                    'error'] == 'managed_provider_unavailable'
                assert not starts and not daemon.hub.sessions
                request['workspace_scope'] = limited['workspace_scope']
                created, replay = await asyncio.gather(*(_rpc(socket, 'create_managed_workspace', **request)
                                                         for socket in (local, peer)))
                assert {created['replayed'], replay['replayed']} == {True, False}
                target = {field: created[field] for field in ('window_id', 'session_id', 'process_generation', 'journal_id')}
                assert all(replay[key] == value for key, value in target.items())
                assert created['profile'] == replay['profile'] == 'claude_deepseek'
                assert created['cwd'] == cwd[0]
                assert len(daemon.hub.sessions) == len(daemon.hub.windows) == len(starts) == 1 and not raw
                assert daemon.hub.windows[target['window_id']].group_id == owned.id
                assert daemon.hub.sessions[target['session_id']].interaction_mode == 'managed'
                assert starts[0][0:2] == ('claude', cwd[0]) and starts[0][2]['profile_config'] is config
                owner = daemon.journals.owner_scope(daemon.token)
                durable = daemon.journals.store.get_managed_creation(owner, target['journal_id'])
                assert durable['request']['anchor_process_generation'] == request['workspace_scope']
                assert durable['request']['profile'] == 'claude_deepseek' and config.key not in json.dumps(durable)
                legacy = managed_creation_ids(daemon.journals.store.host_installation_id, owner, request['nonce'])
                assert legacy['journal_id'] != target['journal_id']
                for updated in ({'workspace_scope': '1' * 64}, {'group': another.id},
                                {'provider': 'codex', 'profile': None}, {'profile': 'claude_glm_coding'}):
                    changed = {**request, **updated}
                    if changed.get('profile') is None:
                        changed.pop('profile', None)
                    assert (await _request(local, 'create_managed_workspace', **changed))['error'] == 'creation_conflict'
                assert len(starts) == 1 and not raw

    asyncio.run(run())


@pytest.mark.parametrize('phase', ['readiness', 'after_durable_create'])
def test_managed_workspace_revocation_is_fenced_before_provider_start(tmp_path, monkeypatch, phase):
    async def run():
        daemon = profile_daemon(tmp_path, monkeypatch)
        service = daemon.managed
        group = daemon.hub.ensure_owner(daemon.token)
        peer = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
        peer.native_local = True
        await readiness_hello(daemon, peer)
        monkeypatch.setattr('supermonoagent.pty.default_cwd', lambda: str(tmp_path))
        started, entered, release = [], asyncio.Event(), asyncio.Event()
        stored, finish_store = threading.Event(), threading.Event()
        block_probe = False
        original = group.channel

        async def probe(provider, _configured):
            if block_probe and provider == 'codex':
                entered.set()
                await release.wait()
            return dict(provider=provider, state='available', version='0.167.0')

        def driver(*args, **options):
            started.append((args, options))
            pytest.fail('Revoked approval must never start the provider.')

        def raw(*_):
            pytest.fail('A managed workspace cannot fall back to a PTY.')

        async def request(action, params):
            payload = json.dumps(dict(request_id='workspace-fixture', action=action, params=params)).encode()
            frames, close = await daemon._op(peer, OP_JOURNAL, payload)
            assert close is None
            return json.loads(unpack(frames[0])[1])

        monkeypatch.setattr(service, '_probe_provider', probe)
        monkeypatch.setattr(service, 'driver_factory', driver)
        monkeypatch.setattr(daemon.hub, 'pty_factory', raw)
        try:
            preview = (await request('managed_workspace_status', {'group': group.id}))['result']
            params = dict(group=group.id, provider='codex', workspace_scope=preview['workspace_scope'], nonce='revoked')
            if phase == 'after_durable_create':
                register = daemon.journals.register_managed_session

                def wait_register(*args, **kwargs):
                    stored.set()
                    assert finish_store.wait(5)
                    return register(*args, **kwargs)

                monkeypatch.setattr(daemon.journals, 'register_managed_session', wait_register)
            else:
                block_probe = True
            launch = asyncio.create_task(request('create_managed_workspace', params))
            if phase == 'after_durable_create':
                assert await asyncio.to_thread(stored.wait, 5)
            else:
                await asyncio.wait_for(entered.wait(), 5)
            group.channel = 'moved'
            finish_store.set()
            release.set()
            denied = await launch
            assert denied['error'] == 'not_authorized'
            assert not daemon.hub.sessions and not daemon.hub.windows and not started
            if phase == 'after_durable_create':
                assert (await request('create_managed_workspace', params))['error'] == 'creation_conflict'
                group.channel = original
                prior = (await request('create_managed_workspace', params))['result']
                assert prior['state'] == 'ambiguous' and prior['replayed'] and not started
            else:
                assert not daemon.journals.store.list_journals(daemon.journals.owner_scope(daemon.token))['journals']
        finally:
            finish_store.set()
            release.set()
            group.channel = original
            await daemon.close_sidecars()

    asyncio.run(run())


def test_managed_workspace_receipt_replays_after_daemon_restart(tmp_path, monkeypatch):
    monkeypatch.setattr('supermonoagent.pty.default_cwd', lambda: str(tmp_path))
    launches = []

    async def run():
        async def rpc(daemon, action, params):
            client = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
            client.native_local = True
            await readiness_hello(daemon, client)
            payload = json.dumps(dict(request_id='restart-fixture', action=action, params=params)).encode()
            frames, close = await daemon._op(client, OP_JOURNAL, payload)
            assert close is None
            return json.loads(unpack(frames[0])[1])

        async def probe(provider, _configured):
            return dict(provider=provider, state='available', version='0.167.0')

        def driver(*args, **kwargs):
            launches.append(args[0])
            return FakeDriver(*args, **kwargs)

        first = profile_daemon(tmp_path, monkeypatch)
        try:
            # Production preserves group IDs across restart. Other fixtures
            # disable roster persistence to keep their groups transient.
            first.hub.persist = True
            monkeypatch.setattr(first.managed, '_probe_provider', probe)
            monkeypatch.setattr(first.managed, 'driver_factory', driver)
            group = first.hub.ensure_owner(first.token).id
            preview = await rpc(first, 'managed_workspace_status', dict(group=group))
            params = dict(group=group, workspace_scope=preview['result']['workspace_scope'], nonce='restart',
                          provider='codex')
            created = await rpc(first, 'create_managed_workspace', params)
            assert created['ok'] and not created['result']['replayed']
        finally:
            for window in list(first.hub.windows):
                first.hub.close_window(window)
            await first.close_sidecars()
        assert launches == ['codex']

        after = profile_daemon(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(after.managed, 'driver_factory', driver)
            monkeypatch.setattr(after.managed, '_probe_provider', probe)
            replayed = await rpc(after, 'create_managed_workspace', params)
            assert replayed['ok'], replayed
            assert replayed['result']['journal_id'] == created['result']['journal_id']
            assert replayed['result']['replayed'] and replayed['result']['state'] == 'ambiguous'
            stale = await rpc(after, 'create_managed_workspace', {**params, 'nonce': 'not-recorded'})
            assert stale['error'] == 'preview_stale'
            assert not after.hub.windows and not after.hub.sessions and launches == ['codex']
        finally:
            await after.close_sidecars()

    asyncio.run(run())


def test_physical_credential_fence_binds_original_manager_and_service():
    async def run():
        async with isolated_host() as (daemon, _direct, _relay):
            manager, service = daemon.journals, daemon.managed
            window = daemon.hub.open_window(owner=daemon.token)
            target = daemon.hub.open_cli(window.id, 'cmd')
            owner = manager.owner_scope(daemon.token)
            room = daemon.hub.groups[window.group_id].channel
            allowed = service.credential_authorized
            assert allowed(owner, daemon.token, room, target)
            daemon.managed = object()
            assert not allowed(owner, daemon.token, room, target)
            daemon.managed = service
            daemon.hub.managed_service = object()
            assert not allowed(owner, daemon.token, room, target)
            daemon.hub.managed_service = service
            daemon.journals = object()
            assert not allowed(owner, daemon.token, room, target)
            daemon.journals = manager
            assert allowed(owner, daemon.token, room, target)
    asyncio.run(run())


async def readiness_hello(daemon, client, *, journals=True, managed=True):
    params = dict(multiplex=True, conversation_journal=int(journals), managed_conversation=int(managed))
    if not client.delegated:
        params['token'] = client.token
    frames, closed = await daemon._op(client, OP_HELLO, json.dumps(params).encode())
    assert closed is None
    return json.loads(unpack(frames[0])[1])['capabilities']


async def readiness_rpc(daemon, client, target, **updates):
    params = dict(session_id=target.id, process_generation=target.process_generation, **updates)
    frames, closed = await daemon._op(client, OP_JOURNAL, json.dumps(dict(request_id='provider-readiness',
        action='managed_provider_status', params=params)).encode())
    return (json.loads(unpack(frames[0])[1]) if frames else None), closed


def test_readiness_is_negotiated_and_checks_the_exact_authorized_native_anchor(monkeypatch):
    async def run():
        async with isolated_host() as (daemon, _endpoint, relay):
            native = daemon.hub.open_window(owner=daemon.token)
            anchor = daemon.hub.open_cli(native.id, 'cmd')
            owner = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
            other_token = daemon.accounts.register('other@example.test', 'isolated-password')
            other = daemon.hub.attach(asyncio.Queue(), token=other_token)
            generation = daemon._relay_generations[relay]
            daemon.relay_bindings.bind(relay, 'local-test', 'delegation', daemon.token)
            delegated = daemon.delegated_client(relay, 'local-test', generation, 1,
                {'account': 'delegation', 'expires': time.time() + 60}, 'relay-readiness-test')
            assert delegated is not None
            seen = []

            async def probe(provider, configured):
                seen.append((provider, configured))
                return {'provider': provider, 'state': 'missing'}

            monkeypatch.setattr(daemon.managed, '_probe_provider', probe)
            for client, managed in ((owner, False), (delegated, True)):
                hello = await readiness_hello(daemon, client, managed=managed)
                assert 'managed_provider_readiness' not in hello
                assert 'managed_provider_readiness' not in daemon.hub._client_summary(client)['capabilities']
                reply, closed = await readiness_rpc(daemon, client, anchor)
                assert closed is None and reply['error'] in {'not_negotiated', 'permission_denied'}
            await readiness_hello(daemon, other)
            denied, closed = await readiness_rpc(daemon, other, anchor)
            assert closed is None and denied['error'] == 'not_authorized'
            hello = await readiness_hello(daemon, owner)
            assert hello['managed_provider_readiness'] == 1
            assert daemon.hub._client_summary(owner)['capabilities']['managed_provider_readiness'] == 1
            malformed, closed = await readiness_rpc(daemon, owner, anchor, binary='C:/not-from-the-client.exe')
            assert closed is None and malformed['error'] == 'invalid_request'
            assert not seen
            result, closed = await readiness_rpc(daemon, owner, anchor)
            assert closed is None and result['ok']
            assert result['result'] == {'providers': [{'provider': 'codex', 'state': 'missing'},
                                                       {'provider': 'claude', 'state': 'missing'}]}
            assert [value[0] for value in seen] == ['codex', 'claude']
            assert not anchor.pty.written

    asyncio.run(run())


def test_readiness_shares_version_probes_and_rechecks_each_connection_after_await(monkeypatch):
    async def run():
        async with isolated_host() as (daemon, _endpoint, _relay):
            service = daemon.managed
            binaries = {'codex': 'C:/private/first.exe', 'claude': 'C:/private/second.exe'}
            service.binaries = dict(binaries)
            entered, release = asyncio.Event(), asyncio.Event()
            checked, resolved = [], []

            def resolve(provider, configured):
                resolved.append((provider, configured))
                return configured

            async def verify(binary, expected):
                checked.append((binary, expected))
                if len(checked) == 2:
                    entered.set()
                await release.wait()
                return expected if isinstance(expected, str) else '0.166.0'

            monkeypatch.setattr(managed_conversation, 'resolve_native_binary', resolve)
            monkeypatch.setattr(managed_conversation, 'verify_version', verify)
            foreign_token = daemon.accounts.register('revoked@example.test', 'isolated-password')
            views = []
            for token in (daemon.token, daemon.token, foreign_token):
                window = daemon.hub.open_window(owner=token)
                anchor = daemon.hub.open_cli(window.id, 'cmd')
                client = daemon.hub.attach(asyncio.Queue(), token=token)
                await readiness_hello(daemon, client)
                views.append((client, anchor))
            jobs = [asyncio.create_task(readiness_rpc(daemon, client, anchor)) for client, anchor in views]
            stale = views[1][1]
            original_generation = stale.process_generation
            try:
                async with asyncio.timeout(4):
                    await entered.wait()
                    while len(service._operations) < 3:
                        await asyncio.sleep(.01)
                assert sorted(resolved) == sorted(binaries.items())
                assert len(checked) == 2
                stale.process_generation = 'replacement-generation'
                daemon.accounts.users[0]['token'] = 'revoked-fixture'
                release.set()
                valid, moved, revoked = await asyncio.gather(*jobs)
            finally:
                stale.process_generation = original_generation
                release.set()
                await asyncio.gather(*jobs, return_exceptions=True)
            assert moved[1] is None and moved[0]['error'] == 'not_authorized'
            assert revoked == (None, 4001)
            expected = [{'provider': 'codex', 'state': 'available', 'version': '0.166.0'},
                        {'provider': 'claude', 'state': 'available', 'version': '2.1.310'}]
            assert valid[0]['result']['providers'] == expected and valid[1] is None
            cached, _ = await readiness_rpc(daemon, *views[0])
            assert cached['result']['providers'] == expected and len(checked) == 2
            assert 'C:/private' not in json.dumps(cached)

    asyncio.run(run())


@pytest.mark.parametrize('reason,expected', [('managed_native_executable_required', 'missing'),
    ('managed_version_unsupported', 'unsupported'), ('managed_version_unavailable', 'unavailable')])
def test_readiness_maps_probe_failures_without_exposing_details(monkeypatch, reason, expected):
    def resolve(provider, configured):
        if expected == 'missing':
            raise ManagedProcessError(reason)
        return 'C:/private/runtime.exe'

    async def verify(binary, version):
        assert binary == 'C:/private/runtime.exe' and version == frozenset({'0.166.0', '0.167.0', '0.170.0', '0.172.0'})
        raise ManagedProcessError(reason)

    monkeypatch.setattr(managed_conversation, 'resolve_native_binary', resolve)
    monkeypatch.setattr(managed_conversation, 'verify_version', verify)
    result = asyncio.run(ManagedConversationService._probe_provider('codex', None))
    assert result == {'provider': 'codex', 'state': expected}


def test_readiness_retry_reprobes_after_transient_failure(monkeypatch):
    async def run():
        async with isolated_host() as (daemon, _endpoint, _relay):
            window = daemon.hub.open_window(owner=daemon.token)
            anchor = daemon.hub.open_cli(window.id, 'cmd')
            owner = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
            await readiness_hello(daemon, owner)
            calls = []

            async def probe(provider, _configured):
                calls.append(provider)
                state = 'unavailable' if calls == ['codex'] else 'missing'
                return {'provider': provider, 'state': state}

            monkeypatch.setattr(daemon.managed, '_probe_provider', probe)
            result, _ = await readiness_rpc(daemon, owner, anchor)
            assert result['result']['providers'][0]['state'] == 'unavailable'
            again, _ = await readiness_rpc(daemon, owner, anchor)
            assert [item['state'] for item in again['result']['providers']] == ['missing', 'missing']
            cached, _ = await readiness_rpc(daemon, owner, anchor)
            assert cached == again
            assert calls == ['codex', 'claude', 'codex', 'claude']

    asyncio.run(run())


def test_readiness_runs_real_local_version_check_and_omits_unmatched_version():
    # The fixture's Python runtime is a real executable with a non-Codex version.
    result = asyncio.run(ManagedConversationService._probe_provider('codex', sys.executable))
    assert result == {'provider': 'codex', 'state': 'unsupported'}


def profile_daemon(tmp_path, monkeypatch, *, profile_file=None):
    monkeypatch.setattr('supermonoagent.daemon.STATE', tmp_path)
    monkeypatch.setenv('SUPERMONO_STATE_DIR', str(tmp_path))
    for key in ('SUPERMONO_COORDINATOR', 'SUPERMONO_COCKPIT_SOURCES_FILE',
                'SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE', 'SUPERMONO_MANAGED_GLM_CODING_ENV_FILE'):
        monkeypatch.delenv(key, raising=False)
    if profile_file is not None:
        monkeypatch.setenv('SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE', str(profile_file))
    daemon = Daemon('fixture-owner')
    daemon.hub.persist = False
    daemon.hub.pty_factory = lambda *_: FakePty()
    daemon.hub.attach_loop(asyncio.get_running_loop())
    return daemon


async def profile_create(daemon, client, anchor, *, nonce='profile-create', provider='claude', **extra):
    params = dict(session_id=anchor.id, process_generation=anchor.process_generation, provider=provider, nonce=nonce, **extra)
    frames, closed = await daemon._op(client, OP_JOURNAL, json.dumps(dict(request_id='profile-create',
        action='create_managed', params=params)).encode())
    assert closed is None and len(frames) == 1
    return json.loads(unpack(frames[0])[1])


@pytest.mark.parametrize('profile,attribute,model,title', [
    ('claude_deepseek','deepseek_profile','deepseek-flash','DeepSeek'),
    ('claude_glm_coding','glm_coding_profile','glm-5.3-flash','GLM Coding Plan'),
])
def test_claude_api_option_is_local_and_creation_persists_only_the_profile_id(
        tmp_path, monkeypatch, profile, attribute, model, title):
    secret = 'synthetic-private-profile-key'
    private = SimpleNamespace(key=secret)

    async def run():
        daemon = profile_daemon(tmp_path, monkeypatch)
        try:
            service = daemon.managed
            setattr(service, attribute, private)
            seen = []

            def driver(provider, cwd, binding, emit, can_send, **options):
                seen.append((provider, options))
                return FakeDriver(provider, cwd, binding, emit, can_send, **options)

            async def probe(provider, configured):
                return {'provider': provider, 'state': 'available',
                        'version': '2.1.310' if provider == 'claude' else '0.167.0'}

            service.driver_factory = driver
            monkeypatch.setattr(service, '_probe_provider', probe)
            anchor = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
            local = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
            local.native_local = True
            remote = daemon.hub.attach(asyncio.Queue(), key='relay-profile-test', token=daemon.token)
            await readiness_hello(daemon, local)
            await readiness_hello(daemon, remote)
            readiness, _ = await readiness_rpc(daemon, local, anchor)
            assert readiness['result']['profiles'] == [dict(profile=profile, provider='claude',
                model=model, state='available', version='2.1.310')]
            external, _ = await readiness_rpc(daemon, remote, anchor)
            assert 'profiles' not in external['result']
            denied = await profile_create(daemon, remote, anchor, profile=profile)
            assert denied['error'] == 'permission_denied'
            invalid = await profile_create(daemon, local, anchor, provider='codex', profile=profile)
            assert invalid['error'] == 'invalid_provider_profile'
            forged = await profile_create(daemon, local, anchor, profile={'api_key': secret})
            assert forged['error'] == 'invalid_provider_profile'
            assert not seen and len(daemon.hub.sessions) == 1

            accepted = await profile_create(daemon, local, anchor, profile=profile)
            assert accepted['ok'] and accepted['result']['profile'] == profile
            assert not accepted['result']['replayed']
            target = accepted['result']
            ordinary = await profile_create(daemon, local, anchor, nonce='ordinary-create')
            assert ordinary['ok'] and 'profile' not in ordinary['result']
            assert len(seen) == 2 and seen[0][1]['profile_config'] is private
            assert 'profile_config' not in seen[1][1]

            setattr(service, attribute, None)
            recovered = await profile_create(daemon, local, anchor, profile=profile)
            assert recovered['result']['replayed'] and recovered['result']['journal_id'] == target['journal_id']
            assert recovered['result']['profile'] == profile and len(seen) == 2
            conflict = await profile_create(daemon, local, anchor)
            assert conflict['error'] == 'creation_conflict'
            scope = daemon.journals.owner_scope(daemon.token)
            creation = daemon.journals.store.get_managed_creation(scope, target['journal_id'])
            assert creation['request']['profile'] == profile and 'profile_config' not in creation['request']
            window = daemon.hub.windows[target['window_id']]
            assert title in window.title
            assert secret not in json.dumps([readiness, external, accepted, recovered, creation, forged])
            assert all(secret.encode() not in path.read_bytes() for path in (tmp_path / 'journals').glob('*.sqlite'))
        finally:
            for window_id in list(daemon.hub.windows):
                daemon.hub.close_window(window_id)
            await daemon.close_sidecars()

    asyncio.run(run())


def test_deepseek_declines_unavailable_and_stale_launches_without_a_journal(tmp_path, monkeypatch):
    async def run():
        daemon = profile_daemon(tmp_path, monkeypatch)
        anchor = daemon.hub.open_cli(daemon.hub.open_window(owner=daemon.token).id, 'cmd')
        generation = anchor.process_generation
        viewer = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
        viewer.native_local = True
        await readiness_hello(daemon, viewer)
        service = daemon.managed
        entered, release = asyncio.Event(), asyncio.Event()
        try:
            unconfigured = await profile_create(daemon, viewer, anchor, profile='claude_deepseek')
            assert unconfigured['error'] == 'managed_profile_unavailable'
            service.deepseek_profile = object()

            async def available(provider, configured):
                if provider == 'claude':
                    return dict(provider=provider, state='available', version='2.1.310')
                return dict(provider=provider, state='missing')

            monkeypatch.setattr(service, '_probe_provider', available)
            initial, _ = await readiness_rpc(daemon, viewer, anchor)
            assert initial['result']['profiles']

            async def unsupported(provider, configured):
                return dict(provider=provider, state='unsupported')

            monkeypatch.setattr(service, '_probe_provider', unsupported)
            blocked = await profile_create(daemon, viewer, anchor, profile='claude_deepseek')
            assert blocked['error'] == 'managed_profile_unavailable'
            assert len(daemon.hub.sessions) == 1
            room = daemon.journals.owner_scope(daemon.token)
            ids = managed_creation_ids(daemon.journals.store.host_installation_id, room, 'profile-create')
            with pytest.raises(JournalError, match='not_found'):
                daemon.journals.store.get_managed_creation(room, ids['journal_id'])

            async def slow_probe(provider, configured):
                if provider == 'claude':
                    entered.set()
                    await release.wait()
                    return dict(provider=provider, state='available', version='2.1.310')
                return dict(provider=provider, state='missing')

            service._provider_cache = None
            monkeypatch.setattr(service, '_probe_provider', slow_probe)
            launch = asyncio.create_task(profile_create(daemon, viewer, anchor, profile='claude_deepseek'))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                anchor.process_generation = 'next-generation'
                release.set()
                stale = await launch
                assert stale['error'] == 'not_authorized'
            finally:
                release.set()
                anchor.process_generation = generation
                await asyncio.gather(launch, return_exceptions=True)
            assert len(daemon.hub.sessions) == 1
            with pytest.raises(JournalError, match='not_found'):
                daemon.journals.store.get_managed_creation(room, ids['journal_id'])

            service._provider_cache = None
            entered.clear()
            release.clear()
            check = asyncio.create_task(readiness_rpc(daemon, viewer, anchor))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                viewer.native_local = False
                release.set()
                reply, closed = await check
                assert closed is None and reply['ok']
                assert reply['result']['providers'][1]['state'] == 'available'
                assert 'profiles' not in reply['result']
            finally:
                release.set()
                await asyncio.gather(check, return_exceptions=True)
        finally:
            for window_id in list(daemon.hub.windows):
                daemon.hub.close_window(window_id)
            await daemon.close_sidecars()

    asyncio.run(run())


def test_opt_in_config_failure_does_not_disable_ordinary_managed(tmp_path, monkeypatch, caplog):
    fake_path = tmp_path / 'synthetic-not-a-real-profile.env'
    seen = []

    def invalid(path):
        seen.append(path)
        raise RuntimeError('synthetic-loader-secret')

    monkeypatch.setattr('supermonoagent.managed_claude.load_deepseek_profile', invalid, raising=False)

    async def run():
        daemon = profile_daemon(tmp_path, monkeypatch, profile_file=fake_path)
        try:
            assert daemon.managed is not None and daemon.managed.deepseek_profile is None
            assert seen == [str(fake_path)]
            root = daemon.hub.attach(asyncio.Queue(), token=daemon.token)
            assert (await readiness_hello(daemon, root))['managed_conversation'] == 1
        finally:
            await daemon.close_sidecars()

    asyncio.run(run())
    assert 'synthetic-loader-secret' not in caplog.text and str(fake_path) not in caplog.text
