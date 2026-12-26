"""Tests for local logged-in Codex CLI and Antigravity CLI decision providers."""
from __future__ import annotations

from threading import Event

import pytest

from supermonoagent import coordinator_agy, coordinator_codex
from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.coordinator_config import configured_providers
from supermonoagent.coordinator_contract import validate_result


def test_codex_and_agy_cli_providers_execute_and_validate(tmp_path, monkeypatch):
    fake_codex = tmp_path / 'codex.exe'
    fake_agy = tmp_path / 'agy.exe'
    fake_codex.touch()
    fake_agy.touch()
    monkeypatch.setattr(coordinator_codex, '_detect_version', lambda _: '0.179.0')
    monkeypatch.setattr(coordinator_agy, '_detect_version', lambda _: '1.6.2')

    seen = []

    def fake_run(argv, *, cwd, env, stdin_text, timeout, cancelled):
        seen.append((argv, stdin_text, env))
        if '-o' in argv:
            out_path = argv[argv.index('-o') + 1]
            with open(out_path, 'w', encoding='utf-8') as f:
                f.write('当前状态：已完成等待指令\n情况总结：Codex CLI 决策通过。')
            return 0, '', ''
        return 0, '当前状态：已完成等待指令\n情况总结：Antigravity CLI 决策通过。', ''

    monkeypatch.setattr(coordinator_codex, 'run_cli_process', fake_run)
    monkeypatch.setattr(coordinator_agy, 'run_cli_process', fake_run)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'secret-should-be-stripped')
    monkeypatch.setenv('SUPERMONO_COORDINATOR_ENV_FILE', 'secret-env-path')

    codex = coordinator_codex.CodexCliProvider(fake_codex)
    agy = coordinator_agy.AgyQuestionProvider(fake_agy)

    assert codex.capabilities()['provider'] == 'codex_cli'
    assert codex.capabilities().get('question_only') is None
    assert agy.capabilities()['provider'] == 'agy_cli'
    assert agy.capabilities().get('question_only') is None

    req = {'scope_revision': 42, 'kind': 'question', 'question': '请给出下一步建议', 'evidence': []}
    res_codex = validate_result(codex.analyze(req, cancel=Event()), req)
    res_agy = validate_result(agy.analyze(req, cancel=Event()), req)
    assert 'Codex CLI' in res_codex['summary']
    assert 'Antigravity CLI' in res_agy['summary']

    assert len(seen) == 2
    assert 'exec' in seen[0][0] and '--sandbox' in seen[0][0] and 'read-only' in seen[0][0]
    assert 'DEEPSEEK_API_KEY' not in seen[0][2] and 'SUPERMONO_COORDINATOR_ENV_FILE' not in seen[0][2]
    assert '-p' in seen[1][0] and '--output-format' in seen[1][0] and 'text' in seen[1][0]


def test_configured_providers_allows_codex_and_agy_with_local_cli(tmp_path, monkeypatch):
    fake_codex = tmp_path / 'codex.exe'
    fake_agy = tmp_path / 'agy.exe'
    fake_codex.touch()
    fake_agy.touch()
    monkeypatch.setattr(coordinator_codex, 'installed_cli', lambda: fake_codex)
    monkeypatch.setattr(coordinator_agy, 'installed_cli', lambda: fake_agy)
    monkeypatch.setattr(coordinator_codex, '_detect_version', lambda _: '0.179.0')
    monkeypatch.setattr(coordinator_agy, '_detect_version', lambda _: '1.6.2')

    providers = configured_providers(None, enabled='codex,agy', allow_agy=True)
    assert [p.capabilities()['provider'] for p in providers] == ['codex_cli', 'agy_cli']

    with pytest.raises(AnalysisError, match='^invalid_config$'):
        configured_providers(None, enabled='codex')
