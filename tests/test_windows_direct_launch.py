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


@pytest.mark.skipif(sys.platform != 'win32' or not PS, reason='Windows Startup shortcuts require PowerShell')
def test_cockpit_startup_shortcut_survives_update_and_ignores_old_launcher(tmp_path):
    root = tmp_path / "Sam's installed app"
    executable = root / 'versions/0.2.101/SuperMonoAgent/SuperMonoAgent.exe'
    executable.parent.mkdir(parents=True)
    executable.touch()
    profile = tmp_path / 'private cockpit.json'
    profile.write_text('{}', encoding='utf-8')
    (root / 'current.json').write_text(json.dumps({
        'schema': 1, 'version': '0.2.101', 'entry': 'SuperMonoAgent/SuperMonoAgent.exe',
    }), encoding='utf-8')
    (root / 'cockpit.json').write_text(json.dumps({
        'schema': 1, 'profile': str(profile),
    }), encoding='utf-8')
    startup = tmp_path / 'fixture startup'
    startup.mkdir()

    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    launcher = ROOT / 'scripts/windows-installer/Launch.ps1'
    script = f""". {literal(launcher)}
$base = {literal(root)}
$startup = {literal(startup)}
$launcher = Join-Path $base 'Launch.ps1'
$path = Join-Path $startup 'SuperMonoAgent Cockpit Background.lnk'
$shell = New-Object -ComObject WScript.Shell
'param([string]$InstallRoot, [switch]$CockpitBackground); if ($CockpitBackground) {{ $InstallRoot }}' |
    Set-Content -LiteralPath $launcher -Encoding UTF8
$enabled = Set-SmaCockpitStartup $base -Destination $startup
$link = $shell.CreateShortcut($path)
$info = New-Object Diagnostics.ProcessStartInfo($link.TargetPath, $link.Arguments)
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardOutput = $true
function Read-TestShortcut {{
    $process = [Diagnostics.Process]::Start($info)
    try {{
        $output = $process.StandardOutput.ReadToEnd().Trim()
        if (!$process.WaitForExit(10000) -or $process.ExitCode) {{ throw 'Shortcut invocation failed' }}
        return $output
    }} finally {{ $process.Dispose() }}
}}
$active = Read-TestShortcut
'param([string]$InstallRoot); throw "The old desktop entry must not run"' |
    Set-Content -LiteralPath $launcher -Encoding UTF8
$rolledBack = Read-TestShortcut
$disabled = Set-SmaCockpitStartup $base -Disable -Destination $startup
$removed = !(Test-Path -LiteralPath $path)
$foreign = $shell.CreateShortcut($path)
$foreign.TargetPath = $link.TargetPath
$foreign.Description = 'Another application'
$foreign.Save()
$rejected = $false
try {{ Set-SmaCockpitStartup $base -Destination $startup | Out-Null }} catch {{ $rejected = $true }}
Set-SmaCockpitStartup $base -Disable -Destination $startup | Out-Null
@{{enabled=$enabled.cockpit_at_logon; active=$active; rolled_back=$rolledBack; disabled=(!$disabled.cockpit_at_logon);
   removed=$removed; conflicting_link_preserved=($rejected -and (Test-Path -LiteralPath $path))}} |
    ConvertTo-Json -Compress
"""
    result = subprocess.run([PS, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        'enabled': True, 'active': str(root), 'rolled_back': '', 'disabled': True,
        'removed': True, 'conflicting_link_preserved': True,
    }


@pytest.mark.skipif(sys.platform != 'win32' or not PS, reason='Installed Windows launcher requires PowerShell')
def test_installed_cockpit_reuses_only_the_exact_version_and_profile(tmp_path):
    root = tmp_path / 'installed app'
    executable = root / 'versions/0.2.88/SuperMonoAgent/SuperMonoAgent.exe'
    executable.parent.mkdir(parents=True)
    executable.touch()
    profile = tmp_path / 'private cockpit.json'
    profile.write_text('{}')
    token = tmp_path / 'owner.key'
    token.write_text('isolated-owner')
    (root/'current.json').write_text(json.dumps(dict(schema=1, version='0.2.88', entry='SuperMonoAgent/SuperMonoAgent.exe')))
    (root/'config.json').write_text(json.dumps(dict(schema=1, relay='wss://fixture.invalid/ws', state_dir=str(tmp_path), token_file=str(token))))
    (root/'cockpit.json').write_text(json.dumps(dict(schema=1, profile=str(profile))))

    def literal(value):
        return "'"+str(value).replace("'", "''")+"'"

    script = f""". {literal(ROOT/'scripts/windows-installer/Launch.ps1')} -InstallRoot {literal(root)}
function Test-SmaDesktopRuntime {{return $true}}
function Start-SmaUpdateWorker {{return $false}}
$script:matches=$true
function Get-Process {{
  param($Name,$ErrorAction)
  $title='SuperMonoAgent Workspace' + [char]32 + [char]0x9a7e + [char]0x9a76 + [char]0x8231
  $session=[Diagnostics.Process]::GetCurrentProcess().SessionId
  [pscustomobject]@{{Id=100;Path={literal(tmp_path/'old.exe')};SessionId=$session;MainWindowHandle=1;MainWindowTitle=$title}}
  [pscustomobject]@{{Id=101;Path={literal(executable)};SessionId=$session;MainWindowHandle=1;MainWindowTitle=$title}}
  if($script:matches) {{[pscustomobject]@{{Id=102;Path={literal(executable)};SessionId=$session;MainWindowHandle=1;MainWindowTitle=$title}}}}
}}
function Get-CimInstance {{
  param($ClassName,$Filter)
  $chosen=if($Filter -eq 'ProcessId=102'){{{literal(profile)}}}else{{{literal(tmp_path/'other profile.json')}}}
  [pscustomobject]@{{CommandLine='app.exe workspace "--cockpit-profile" '+(ConvertTo-SmaArgument $chosen)}}
}}
function Show-SmaMainWindow($Plan) {{$script:activated=(Get-SmaMainProcess $Plan).Id;return $true}}
function Start-Process {{
  param($FilePath,$ArgumentList,$WorkingDirectory,$WindowStyle,[switch]$PassThru)
  $script:started=@{{path=$FilePath;args=$ArgumentList}}
  return [pscustomobject]@{{HasExited=$true;ExitCode=0;Id=999}}
}}
$first=Invoke-SmaLaunch {literal(root)}
$script:matches=$false
$second=Invoke-SmaLaunch {literal(root)}
@{{first=$first;second=$second;activated=$script:activated;started=$script:started}}|ConvertTo-Json -Depth 6 -Compress
"""
    result=subprocess.run([PS,'-NoLogo','-NoProfile','-NonInteractive','-Command',script],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr
    report=json.loads(result.stdout)
    assert report['first']['reason']=='existing-main-window' and report['activated']==102
    assert report['second']['started'] and report['started']['path']==str(executable)
    assert f'"--cockpit-profile" "{profile}"' in report['started']['args']
    assert 'isolated-owner' not in report['started']['args']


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


@pytest.mark.skipif(sys.platform != 'win32' or not PS, reason='Installed Windows launcher requires PowerShell')
def test_installed_direct_preference_overrides_legacy_and_fails_closed(tmp_path):
    root = tmp_path / 'installed application'
    version = root / 'versions/0.2.104/SuperMonoAgent'
    version.mkdir(parents=True)
    (version / 'SuperMonoAgent.exe').touch()
    (version / 'sma-direct.exe').touch()
    token_file = tmp_path / 'test-token.txt'
    token_file.write_text('fixture-private-token')
    (root / 'current.json').write_text(json.dumps({
        'schema': 1, 'version': '0.2.104', 'entry': 'SuperMonoAgent/SuperMonoAgent.exe',
    }))
    configuration = root / 'config.json'
    original = json.dumps({
        'schema': 1, 'relay': 'wss://fixture.invalid/ws', 'state_dir': str(tmp_path / 'state'),
        'token_file': str(token_file), 'direct_webrtc': True, 'direct_stun_servers': ['stun:example.invalid:3478'],
    })
    disabled_legacy = json.loads(original)
    disabled_legacy['direct_webrtc'] = False
    del disabled_legacy['direct_stun_servers']
    configuration.write_text(original)

    def literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    launcher = ROOT / 'scripts/windows-installer/Launch.ps1'
    script = f""". {literal(launcher)} -InstallRoot {literal(root)}
function Test-SmaDesktopRuntime {{return $true}}
$base = {literal(root)}
$path = Join-Path $base 'direct.json'
function Read-DirectPlan($Preference) {{
    [IO.File]::WriteAllText($path, $Preference)
    return (Get-SmaLaunchPlan $base).DirectStun
}}
$legacy = (Get-SmaLaunchPlan $base).DirectStun
$enabled = Read-DirectPlan '{{"enabled":true,"schema":1}}'
$disabled = Read-DirectPlan '{{"schema":1,"enabled":false}}'
$bad = Read-DirectPlan '{{"schema":1,"enabled":"true"}}'
$duplicate = Read-DirectPlan '{{"schema":1,"enabled":true,"enabled":true}}'
$extra = Read-DirectPlan '{{"schema":1,"enabled":true,"address":"forbidden"}}'
$oversized = Read-DirectPlan ((' ' * 257) + '{{"schema":1,"enabled":true}}')
$invalidEncoding = Read-DirectPlan ('{{"schema":1,"enabled":true}}' + [char]0x0B)
Remove-Item -LiteralPath $path -Force
New-Item -ItemType Directory -Path $path | Out-Null
$directory = (Get-SmaLaunchPlan $base).DirectStun
Remove-Item -LiteralPath $path -Force
$withPeer = Read-DirectPlan '{{"schema":1,"enabled":true}}'
[IO.File]::WriteAllText({literal(configuration)}, {literal(json.dumps(disabled_legacy))})
$managedOnly = (Get-SmaLaunchPlan $base).DirectStun
[IO.File]::WriteAllText({literal(configuration)}, {literal(original)})
Remove-Item -LiteralPath {literal(version / 'sma-direct.exe')} -Force
$withoutPeer = (Get-SmaLaunchPlan $base).DirectStun
@{{legacy=$legacy;enabled=$enabled;disabled=$disabled;bad=$bad;duplicate=$duplicate;extra=$extra;
   oversized=$oversized;invalidEncoding=$invalidEncoding;directory=$directory;withPeer=$withPeer;
   withoutPeer=$withoutPeer;managedOnly=$managedOnly}} |
    ConvertTo-Json -Compress
"""
    result = subprocess.run([PS, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    for chosen in ('legacy', 'enabled', 'withPeer'):
        assert json.loads(report[chosen]) == ['stun:example.invalid:3478']
    assert json.loads(report['managedOnly']) == []
    assert all(report[chosen] is None for chosen in (
        'disabled', 'bad', 'duplicate', 'extra', 'oversized', 'invalidEncoding', 'directory', 'withoutPeer'))
    assert configuration.read_text() == original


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
