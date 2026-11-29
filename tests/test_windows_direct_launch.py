"""Verify the installed launcher opt-in and its optional daemon startup."""
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from supermonoagent import daemon
from test_host_token_file import authenticate, running

ROOT = Path(__file__).resolve().parents[1]
DIRECT_STUN = 'SUPERMONO_DIRECT_STUN_SERVERS'
PS = shutil.which('powershell.exe')


@pytest.mark.skipif(sys.platform != 'win32' or not PS, reason='Installed Windows launcher requires PowerShell')
@pytest.mark.parametrize(('settings', 'expected'), [
    ({}, None),
    ({'direct_webrtc': False, 'direct_stun_servers': ['stun:example.invalid']}, None),
    ({'direct_webrtc': 'true'}, None),
    ({'direct_webrtc': True, 'direct_stun_servers': 'stun:example.invalid'}, None),
    ({'direct_webrtc': True}, []),
    ({'direct_webrtc': True, 'direct_stun_servers': ['stun:example.invalid:3478']},
     ['stun:example.invalid:3478']),
])
def test_installed_launch_passes_only_explicit_direct_settings(tmp_path, settings, expected):
    root = tmp_path / 'installed application'
    version = root / 'versions/0.2.87/SuperMonoAgent'
    version.mkdir(parents=True)
    (version / 'SuperMonoAgent.exe').touch()
    token_file = tmp_path / 'test-token.txt'
    token_file.write_text('fixture-private-token')
    (root / 'current.json').write_text(json.dumps({
        'schema': 1, 'version': '0.2.87', 'entry': 'SuperMonoAgent/SuperMonoAgent.exe',
    }))
    (root / 'config.json').write_text(json.dumps({
        'schema': 1, 'relay': 'wss://fixture.invalid/ws', 'state_dir': str(tmp_path / 'state'),
        'token_file': str(token_file), **settings,
    }))

    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    launcher = ROOT / 'scripts/windows-installer/Launch.ps1'
    script = f""". {literal(launcher)} -InstallRoot {literal(root)}
function Test-SmaMainWindow {{return $false}}
function Test-SmaDesktopRuntime {{return $false}}
function Start-SmaUpdateWorker {{return $false}}
$env:{DIRECT_STUN}='ambient fixture'
function Start-Process {{
    param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle,[switch]$PassThru)
    $script:seen=@{{args=$ArgumentList; environment=[Environment]::GetEnvironmentVariable('{DIRECT_STUN}', 'Process')}}
    return [pscustomobject]@{{HasExited=$true;ExitCode=0}}
}}
$result=Invoke-SmaLaunch {literal(root)}
@{{result=$result;seen=$script:seen;restored=$env:{DIRECT_STUN}}}|ConvertTo-Json -Depth 5 -Compress
"""
    result = subprocess.run([PS, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['result']['started']
    assert '--workspace' in report['seen']['args']
    assert '--direct-peer' not in report['seen']['args']
    assert report['restored'] == 'ambient fixture'
    transmitted = report['seen']['environment']
    assert (json.loads(transmitted) if transmitted else None) == expected


def test_frozen_host_uses_only_bundled_peer_with_explicit_opt_in(tmp_path, monkeypatch):
    executable = tmp_path / 'SuperMonoAgent.exe'
    responder = tmp_path / 'sma-direct.exe'
    responder.touch()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(executable))
    monkeypatch.delenv(DIRECT_STUN, raising=False)
    host = SimpleNamespace(direct_routes=None)
    daemon.configure_direct_routes(host, None, ())
    assert host.direct_routes is None
    monkeypatch.setenv(DIRECT_STUN, '["stun:fixture.invalid:3478"]')
    daemon.configure_direct_routes(host, None, ())
    assert host.direct_routes.executable == responder.resolve()
    assert host.direct_routes.ice_servers == ('stun:fixture.invalid:3478',)
    assert not host.direct_routes.peers


@pytest.mark.parametrize('configuration',['missing-peer','invalid-stun'])
def test_optional_direct_startup_error_keeps_authenticated_host_available(tmp_path, configuration):
    peer = tmp_path / 'web-rtc-helper.exe'
    arguments = ['--direct-peer', peer]
    if configuration == 'invalid-stun':
        peer.touch()
        arguments.extend(['--direct-stun', 'turn:private-fixture.invalid'])
    state, token = tmp_path / 'state', 'owner-fixture'
    state.mkdir()
    (state / 'token').write_text(token)

    async def exercise():
        async with running(state, tmp_path, arguments) as url:
            await authenticate(url, token)

    asyncio.run(exercise())
