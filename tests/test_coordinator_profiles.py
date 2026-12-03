import asyncio
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from supermonoagent import coordinator_agy
from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.cockpit_feed import CockpitFeed
from supermonoagent.coordinator_config import FILE_LIMIT, configured_providers, read_provider_file
from supermonoagent.coordinator_service import CoordinatorService
from supermonoagent.desktop_assistant import DesktopAssistant
from supermonoagent.runtime_store import RuntimeStore, RuntimeStoreError
from test_coordinator_service import FakeProvider, Sources, prepare


def test_provider_file_accepts_given_aliases_without_executing_config(tmp_path):
    path = tmp_path / 'env.txt'
    path.write_text(
        'kimi="fixture-kimi"\ndeepseek=fixture-deepseek\ndoubao=fixture-doubao\n'
        'GLM=fixture.id\nDEEPSEEK_MODEL=deepseek-flash\n'
        'BASE_URL=https://ignored.example\nKEY=$(no_command)\n',
        encoding='utf-8-sig',
    )
    assert read_provider_file(path) == {
        'kimi': {'key': 'fixture-kimi'},
        'deepseek': {'key': 'fixture-deepseek', 'model': 'deepseek-flash'},
        'doubao': {'key': 'fixture-doubao'},
        'glm': {'key': 'fixture.id'},
    }
    path.write_text('GLM=first\nglm_api_key=second\n', encoding='utf8')
    with pytest.raises(AnalysisError, match='^invalid_config$'):
        read_provider_file(path)
    path.write_bytes(b'a' * (FILE_LIMIT + 1))
    with pytest.raises(AnalysisError, match='^invalid_config$'):
        read_provider_file(path)


def test_kimi_code_key_does_not_become_an_open_platform_provider(tmp_path):
    path = tmp_path / 'env.txt'
    path.write_text('kimi=sk-kimi-fixture-only\ndeepseek=fixture-deepseek-key\n', encoding='utf-8')
    providers = configured_providers(path)
    try:
        assert [adapter.capabilities()['provider'] for adapter in providers] == ['deepseek_api']
    finally:
        for adapter in providers:
            adapter.close()


def test_local_provider_allowlist_chooses_default_and_excludes_deferred_keys(tmp_path):
    path = tmp_path / 'env.txt'
    path.write_text('kimi=fixture-kimi-key\ndeepseek=fixture-deepseek-key\n'
                    'glm=fixture.glm\ndoubao=fixture-doubao-key\n', encoding='utf-8')
    providers = configured_providers(path, enabled='deepseek, GLM')
    try:
        assert [adapter.capabilities()['provider'] for adapter in providers] == ['deepseek_api', 'glm_api']
    finally:
        for adapter in providers:
            adapter.close()
    with pytest.raises(AnalysisError, match='^invalid_config$'):
        configured_providers(path, enabled='deepseek,unknown')


class _Alternate(FakeProvider):
    def capabilities(self):
        return {'provider': 'deepseek_api', 'model': 'deepseek-flash'}


def test_preview_binds_provider_and_replay_keeps_original_attribution(tmp_path):
    async def run():
        sources, first, alternate = Sources(), FakeProvider(), _Alternate()
        store = RuntimeStore(tmp_path)
        service = CoordinatorService(first, store, alternatives=(alternate,))
        first.release.set()
        alternate.release.set()
        try:
            assert [p['provider'] for p in service.profiles] == ['synthetic', 'deepseek_api']
            original = prepare(service, sources, kind='test')
            second = prepare(service, sources, 'deepseek-once', 'test', provider='deepseek_api')
            assert original['revision'] != second['revision']
            with pytest.raises(AnalysisError, match='preview_stale'):
                await service.submit('owner', dict(original, provider='deepseek_api'), sources.current)
            with pytest.raises(AnalysisError, match='provider_unavailable'):
                service.preview({'kind': 'test', 'provider': 'agy'}, sources.current)
            started = await service.submit('owner', second, sources.current)
            await asyncio.wait_for(service.pending.join(), 5)
            recovered = await service.status('owner', current=sources.current, nonce='deepseek-once')
            assert recovered['request_id'] == started['request_id']
            assert recovered['provider'] == alternate.capabilities()
            assert recovered['status'] == 'ready'
            assert alternate.requests[0]['evidence'] == [] and not first.requests
            with pytest.raises(RuntimeStoreError, match='nonce_conflict'):
                await service.submit('owner', dict(second, provider='synthetic'), sources.current)
        finally:
            await service.aclose()
        restarted = CoordinatorService(FakeProvider(), store, alternatives=(_Alternate(),))
        try:
            receipt = await restarted.submit('owner', second, sources.current)
            assert receipt['status'] == 'stale' and receipt['provider'] == alternate.capabilities()
            assert receipt['request_id'] == started['request_id']
        finally:
            await restarted.aclose()
    asyncio.run(run())


def test_legacy_sqlite_receipt_survives_provider_migration(tmp_path):
    store = RuntimeStore(tmp_path)
    with store._connection(write=True) as db:
        db.execute('''CREATE TABLE coordinator_requests (
            owner TEXT NOT NULL, request_id TEXT NOT NULL, revision INTEGER NOT NULL,
            status TEXT NOT NULL, epoch TEXT NOT NULL, created_at REAL NOT NULL,
            finished_at REAL, PRIMARY KEY(owner, request_id))''')
        db.execute("INSERT INTO coordinator_requests VALUES ('owner','legacy',1,'ready','old',"
                   "CAST(strftime('%s', 'now') AS INTEGER),NULL)")
    store.start_analysis_storage()
    stored = store.analysis_status('owner', 'legacy')
    assert stored['status'] == 'ready' and stored['provider'] is None and stored['model'] is None


def test_agy_bridge_requires_local_native_window_and_signed_executable(tmp_path, monkeypatch):
    installation = tmp_path / 'agy.exe'
    installation.touch()
    target = 'http://127.0.0.1:6769/workspace?native_window=trusted'
    window = SimpleNamespace(get_current_url=lambda: target)
    assistant = DesktopAssistant.__new__(DesktopAssistant)
    assistant._window, assistant._origin, assistant._closed = window, urlsplit(target), False
    monkeypatch.setattr(coordinator_agy, 'installed_cli', lambda: installation)
    monkeypatch.setattr(coordinator_agy, '_google_signed', lambda path: False)
    assert assistant.coordinator_agy_status() == {'available': True}
    assert assistant.open_coordinator_agy() == {'ok': False, 'error': 'agy_unavailable'}
    monkeypatch.setattr(coordinator_agy, '_google_signed', lambda path: path == installation)
    monkeypatch.setattr(coordinator_agy.subprocess, 'CREATE_NEW_CONSOLE', 16, raising=False)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixture-only')
    monkeypatch.setenv('SUPERMONO_COORDINATOR_GEMINI_KEY', 'fixture-only')
    captured = []
    monkeypatch.setattr(coordinator_agy.subprocess, 'Popen', lambda args, **opts: captured.append((args, opts)))
    assert assistant.open_coordinator_agy() == {'ok': True}
    assert captured[0][0] == [str(installation)]
    assert captured[0][1]['creationflags'] == 16
    env = captured[0][1]['env']
    assert 'DEEPSEEK_API_KEY' not in env and 'SUPERMONO_COORDINATOR_GEMINI_KEY' not in env
    target = target.replace('trusted', 'other-tab')
    assert assistant.coordinator_agy_status() == {'available': False}
    assert assistant.open_coordinator_agy()['ok'] is False and len(captured) == 1


def test_agy_is_advertised_only_for_locally_approved_questions(tmp_path, monkeypatch):
    class AgyFixture(FakeProvider):
        def capabilities(self):
            return {'provider': 'agy_cli', 'model': 'Fixture CLI', 'question_only': True}

    async def run():
        agy, other = AgyFixture(), _Alternate()
        agy.release.set()
        service = CoordinatorService(agy, RuntimeStore(tmp_path), alternatives=(other,))
        feed = CockpitFeed.__new__(CockpitFeed)
        params = {'provider': 'agy_cli', 'question': 'Synthetic AGY question.', 'approve': False}
        allowed = lambda: True
        try:
            assert service.profiles == [other.capabilities()]
            assert service.question_profiles == [agy.capabilities(), other.capabilities()]
            assert service.profile == other.capabilities()
            with pytest.raises(AnalysisError, match='provider_unavailable'):
                service.preview({'kind': 'question', 'provider': 'agy_cli', 'question': params['question']},
                                lambda _: [])
            preview = await feed.ask('owner', params, service, authorized=allowed, owner_current=allowed)
            assert not agy.requests and preview['provider']['provider'] == 'agy_cli'
            approved = {**params, 'approve': True, 'revision': preview['revision'], 'nonce': 'agy-once'}
            first = await feed.ask('owner', approved, service, authorized=allowed, owner_current=allowed)
            repeated = await feed.ask('owner', approved, service, authorized=allowed, owner_current=allowed)
            assert first == repeated and first['answer'] == 'Synthetic result.'
            assert len(agy.requests) == 1 and not other.requests and agy.requests[0]['evidence'] == []
        finally:
            await service.aclose()

    monkeypatch.setattr(coordinator_agy, 'AgyQuestionProvider', lambda _: AgyFixture())
    assert configured_providers(None, enabled='agy', allow_agy=True)[0].capabilities()['provider'] == 'agy_cli'
    with pytest.raises(AnalysisError, match='invalid_config'):
        configured_providers(None, enabled='agy')
    asyncio.run(run())


@pytest.mark.parametrize('mode,step_type,expected', [
    ('strict', 'agent_response', 'answer'),
    ('auto', 'agent_response', 'provider_rejected'),
    ('strict', 'tool', 'provider_rejected'),
])
def test_agy_uses_verified_scope_and_accepts_only_terminal_text(tmp_path, monkeypatch, mode, step_type, expected):
    work = tmp_path.resolve()
    calls, cancel = [], Event()

    class Transport:
        def __init__(self, argv, cwd, *, on_frame, on_exit, can_send, env):
            assert cwd == work and 'synthetic prompt' not in argv
            assert '--disable-slash-commands' in argv and '--dangerously-skip-permissions' not in argv
            assert env == {'HOME': 'private fixture'}
            self.receive, self.exit, self.can_send = on_frame, on_exit, can_send

        async def start(self):
            assert not self.can_send({})
            await self.receive({'event': 'init', 'conversation_id': 'fixture', 'init': {
                'cwd': str(work), 'permission_mode': mode}})

        async def send(self, frame, _):
            assert self.can_send({})
            calls.append(frame)
            await self.receive({'event': 'step_update', 'step_update': {
                'conversation_id': 'fixture', 'step_type': step_type, 'text_delta': 'partial'}})
            await self.receive({'event': 'result', 'result': {
                'conversation_id': 'fixture', 'status': 'SUCCESS', 'response': 'answer'}})
            return True

        async def close(self):
            await self.exit(0, None)

    monkeypatch.setattr(coordinator_agy, 'JsonLineProcess', Transport)
    def run():
        return asyncio.run(coordinator_agy._headless_answer(
            'fixture-agy.exe', work, {'HOME': 'private fixture'}, 'synthetic prompt', cancel))
    if expected == 'answer':
        assert run() == 'answer'
    else:
        with pytest.raises(AnalysisError, match=expected):
            run()
    expected_calls = [{'event': 'user', 'message': {'content': 'synthetic prompt'}}] if mode == 'strict' else []
    assert calls == expected_calls
