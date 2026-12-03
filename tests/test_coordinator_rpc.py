"""Exercise negotiation and authorized evidence using real WebSocket clients."""
import asyncio
import json
import os

import pytest
from websockets.asyncio.client import connect

from supermonoagent.protocol import OP_HELLO, OP_HELLO_OK, pack_json
from supermonoagent.runtime_state import ManagedRuntimeSnapshot
from test_client_integration import barrier, isolated_host, receive_op
from test_coordinator_service import FakeProvider, until
from test_worker_rpc import _request, _rpc


async def hello(socket, token, *, relay=False, capability=1, channel=None):
    if relay:
        await socket.send(json.dumps(dict(op='phone', code='local-test', token=token, reliable=True)))
        assert json.loads(await socket.recv())['op'] == 'ready'
    body = dict(token=token, multiplex=True, reliable=True, conversation_journal=1,
                managed_conversation=1, coordinator=capability)
    if channel is not None:
        body['channel'] = channel
    await socket.send(pack_json(OP_HELLO, body))
    return json.loads(await receive_op(socket, OP_HELLO_OK))


@pytest.mark.parametrize('relay', [False, True])
def test_authority_preview_ack_transport_failure_and_disable(tmp_path, monkeypatch, relay):
    provider = FakeProvider()
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: provider)
    monkeypatch.setenv('SUPERMONO_COORDINATOR', '1')
    monkeypatch.setenv('SUPERMONO_COORDINATOR_PROJECT', str(tmp_path))
    monkeypatch.setenv('SUPERMONO_COORDINATOR_MODEL', 'fixture')
    monkeypatch.setenv('SUPERMONO_COORDINATOR_GEMINI_KEY', 'fixture-key')

    async def run():
        async with isolated_host() as (daemon, local_url, relay_url):
            token = daemon.token
            assert daemon.coordinator is not None
            assert 'SUPERMONO_COORDINATOR_GEMINI_KEY' not in os.environ
            assert daemon._coordinator_key is None
            alternate = daemon.hub.add_group('Other room', 'other', token)
            foreign = daemon.hub.open_window(group_id=alternate.id, owner=token)
            foreign_session = daemon.hub.open_cli(foreign.id, 'cmd', str(tmp_path))
            own = [daemon.hub.open_window(owner=token) for _ in range(3)]
            session, peer = [daemon.hub.open_cli(window.id, 'cmd', str(tmp_path)) for window in own[:2]]
            excluded = daemon.hub.open_cli(own[2].id, 'cmd', str(tmp_path.parent))
            url = relay_url if relay else local_url
            async with connect(url) as socket, connect(local_url) as desktop:
                negotiated = await hello(socket, token, relay=relay)
                assert negotiated['capabilities'].get('coordinator') == 1, (
                    {gid: (g.owner == token, g.channel) for gid, g in daemon.hub.groups.items()},
                    [(c.token == token, c.coordinator, c.channel, daemon._coordinator_allowed(c))
                     for c in daemon.hub.clients.values()], negotiated['capabilities'])
                assert (await hello(desktop, token))['capabilities']['coordinator'] == 1
                async with connect(local_url) as older, connect(local_url) as other:
                    assert 'coordinator' not in (await hello(older, token, capability=0))['capabilities']
                    assert 'coordinator' not in (await hello(other, token, channel='other'))['capabilities']
                    denied = await _request(older, 'coordinator_scope')
                    assert denied['error'] == 'permission_denied'
                    assert not (await _request(other, 'coordinator_scope'))['ok']
                scope = await _rpc(socket, 'coordinator_scope')
                assert {entry['session_id'] for entry in scope['evidence']} == {session.id, peer.id}
                for out in (excluded, foreign_session):
                    unavailable = await _request(socket, 'coordinator_preview', kind='window', session_id=out.id)
                    assert unavailable['error'] == 'not_found'
                assert not (await _request(socket, 'coordinator_scope', project=str(tmp_path.parent)))['ok']
                test = await _rpc(socket, 'coordinator_preview', kind='test')
                assert not test['input']['evidence'] and 'synthetic' in test['input']['question']
                preview = await _rpc(socket, 'coordinator_preview', kind='project')
                assert str(tmp_path) not in json.dumps(preview)
                request = dict(kind='project', revision=preview['revision'], nonce='observed-nonce')
                denied = await _request(socket, 'coordinator_submit', **dict(request, revision=1))
                assert denied['error'] == 'preview_stale' and not provider.requests
                queued = await _rpc(socket, 'coordinator_submit', **request)
                await until(lambda: provider.requests)
                replay = await _rpc(desktop, 'coordinator_status', nonce='observed-nonce')
                assert replay['request_id'] == queued['request_id']
                await barrier(desktop)
                await barrier(socket)
                provider.release.set()
                await asyncio.wait_for(daemon.coordinator.pending.join(), 5)
                reply = await _rpc(desktop, 'coordinator_status', last_ready=True)
                assert reply['status'] == 'ready' and len(reply['result']['items']) == 2
                assert preview['input'] == provider.requests[0]
                owner = daemon.journals.owner_scope(token, default_token=token, accounts=daemon.accounts)
                assert len(provider.requests) == 1 and not daemon.worker_service.store.list_workers(owner)
                # Revisions are consumed from the OP26 commit path, including
                # transitions that arrived since the previous preview.
                daemon.managed.events.observe(session, ManagedRuntimeSnapshot.capture(
                    dict(window_id=session.window_id, session_id=session.id,
                         journal_id='fixture', process_generation=session.process_generation),
                    state='ready', provider='codex', descriptor={}, active=None,
                    permissions=[], last_outcome=None, source_revision=1))
                stale = await _rpc(desktop, 'coordinator_status', request_id=queued['request_id'])
                assert stale['status'] == 'stale' and stale['result'] is None
                alternate.channel = daemon.coordinator_room  # A legacy duplicate room label.
                current = (await _rpc(desktop, 'coordinator_scope'))['evidence']
                assert {entry['session_id'] for entry in current} == {session.id, peer.id}
                assert next(entry for entry in current if entry['session_id'] == session.id)['status'] == 'ready'
                provider.error = 'rate_limited'
                candidate = await _rpc(desktop, 'coordinator_preview', kind='project')
                await _rpc(desktop, 'coordinator_submit', kind='project',
                           revision=candidate['revision'], nonce='rate-limit')
                await asyncio.wait_for(daemon.coordinator.pending.join(), 5)
                failed = await _rpc(socket, 'coordinator_status', nonce='rate-limit')
                assert failed['status'] == 'failed' and failed['error'] == 'rate_limited'
                await barrier(desktop)
                (daemon.log_state_dir / 'coordinator.disabled').touch()
                assert not (await _request(socket, 'coordinator_scope'))['ok']
                await barrier(socket)
                assert len(provider.requests) == 2
    asyncio.run(run())


def test_disabled_daemon_consumes_key_without_starting_provider(monkeypatch):
    def reject_provider(**_):
        pytest.fail('Default-disabled daemon started a provider')

    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', reject_provider)
    monkeypatch.delenv('SUPERMONO_COORDINATOR', raising=False)
    monkeypatch.setenv('SUPERMONO_COORDINATOR_GEMINI_KEY', 'fixture-key')

    async def run():
        async with isolated_host() as (daemon, url, _):
            assert daemon.coordinator is None and daemon._coordinator_key is None
            assert 'SUPERMONO_COORDINATOR_GEMINI_KEY' not in os.environ
            async with connect(url) as socket:
                assert 'coordinator' not in (await hello(socket, daemon.token))['capabilities']
                assert (await _request(socket, 'coordinator_scope'))['error'] == 'permission_denied'
                await barrier(socket)
    asyncio.run(run())
