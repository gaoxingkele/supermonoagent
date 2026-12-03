[CmdletBinding(DefaultParameterSetName = 'Desktop')]
param(
    [string]$InstallRoot,
    [Parameter(Mandatory, ParameterSetName = 'Background')][switch]$CockpitBackground,
    [Parameter(Mandatory, ParameterSetName = 'Enable')][switch]$EnableCockpitStartup,
    [Parameter(Mandatory, ParameterSetName = 'Disable')][switch]$DisableCockpitStartup
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
if (!$InstallRoot) { $InstallRoot = [IO.Path]::GetDirectoryName($PSCommandPath) }

function Read-SmaLaunchJson([string]$Path) {
    if ((Get-Item -LiteralPath $Path).Length -gt 32768) { throw 'Installed configuration is too large.' }
    try { return ([IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop) }
    catch { throw 'Installed configuration is invalid.' }
}
function Get-SmaLaunchChild([string]$Root, [string]$Relative) {
    if (!$Relative -or [IO.Path]::IsPathRooted($Relative) -or $Relative.Contains('\') -or $Relative.Contains(':')) { throw 'Invalid installed entry point.' }
    foreach ($part in $Relative.Split('/')) { if (!$part -or $part -in @('.', '..') -or $part.EndsWith('.') -or $part.EndsWith(' ')) { throw 'Invalid installed entry point.' } }
    $base = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $target = [IO.Path]::GetFullPath((Join-Path $base $Relative.Replace('/', '\')))
    if (!$target.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Installed entry escapes the version directory.' }
    $current = $target
    while ($current -and $current.Length -ge $base.Length) {
        if ((Test-Path -LiteralPath $current) -and ((Get-Item -LiteralPath $current -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Installed application contains a link.' }
        $current = [IO.Path]::GetDirectoryName($current)
    }
    return $target
}
function Get-SmaMainProcess($Plan = $null) {
    foreach ($process in @(Get-Process -Name SuperMonoAgent -ErrorAction SilentlyContinue)) {
        try {
            if ($process.SessionId -ne [Diagnostics.Process]::GetCurrentProcess().SessionId -or $process.MainWindowHandle -eq 0 -or $process.MainWindowTitle -notmatch '^SuperMono(?:Agent)?\b' -or $process.MainWindowTitle -match '(?i:logs|\u65e5\u5fd7)') { continue }
            if ($null -ne $Plan -and $Plan.ContainsKey('CockpitProfile')) {
                if ($process.Path -ne $Plan.Executable -or $process.MainWindowTitle -notmatch '\u9a7e\u9a76\u8231$') { continue }
                $command = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + [int]$process.Id)).CommandLine
                $argument = [regex]::Escape((ConvertTo-SmaArgument $Plan.CockpitProfile))
                if ($command -notmatch ('(?:^|\s)(?:"--cockpit-profile"|--cockpit-profile)\s+' + $argument + '(?:\s|$)')) { continue }
            }
            return $process
        } catch { }
    }
    return $null
}
function Test-SmaMainWindow($Plan = $null) { return $null -ne (Get-SmaMainProcess $Plan) }
function Show-SmaMainWindow($Plan = $null) {
    $main = Get-SmaMainProcess $Plan
    if ($null -eq $main) { return $false }
    try {
        if (-not ('SuperMonoAgent.InstallerWindow' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace SuperMonoAgent {
    public static class InstallerWindow {
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr handle);
        [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr handle, int command);
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr handle);
    }
}
'@
        }
        $handle = [IntPtr]$main.MainWindowHandle
        if ($handle -eq [IntPtr]::Zero) { return $false }
        if ([SuperMonoAgent.InstallerWindow]::IsIconic($handle)) { [void][SuperMonoAgent.InstallerWindow]::ShowWindowAsync($handle, 9) }
        return [SuperMonoAgent.InstallerWindow]::SetForegroundWindow($handle)
    } catch { return $false }
}
function Test-SmaDesktopRuntime {
    $release = 0
    try { $release = [int](Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -Name Release -ErrorAction Stop).Release } catch { }
    if ($release -lt 394802) { return $false }
    # Microsoft Learn: microsoft-edge/webview2/concepts/distribution.
    $client = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($key in @(('HKCU:\SOFTWARE\' + $client), ('HKLM:\SOFTWARE\WOW6432Node\' + $client), ('HKLM:\SOFTWARE\' + $client))) {
        try {
            $value = (Get-ItemProperty $key -Name pv -ErrorAction Stop).pv
            if ($value -and [version]$value -gt [version]'0.0.0.0') { return $true }
        } catch { }
    }
    return $false
}
function ConvertTo-SmaArgument([string]$Value) {
    $result = New-Object Text.StringBuilder
    [void]$result.Append('"');$slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq '\') { $slashes++;continue }
        if ($character -eq '"') { [void]$result.Append(('\' * ($slashes * 2 + 1)));[void]$result.Append('"') }
        else { [void]$result.Append(('\' * $slashes));[void]$result.Append($character) }
        $slashes = 0
    }
    [void]$result.Append(('\' * ($slashes * 2)));[void]$result.Append('"')
    return $result.ToString()
}
function Get-SmaCockpitProfile([string]$Root) {
    $settings = Join-Path $Root 'cockpit.json'
    if (!(Test-Path -LiteralPath $settings)) { return $null }
    [void](Get-SmaLaunchChild $Root 'cockpit.json')
    $value = Read-SmaLaunchJson $settings
    if ($null -eq $value -or @($value.PSObject.Properties.Name).Count -ne 2 -or
            !$value.PSObject.Properties['schema'] -or !$value.PSObject.Properties['profile'] -or
            $value.schema -ne 1 -or $value.profile -isnot [string] -or $value.profile -notmatch '^[A-Za-z]:[\\/]') {
        throw 'Installed cockpit profile selection is invalid.'
    }
    $profile = [IO.Path]::GetFullPath($value.profile)
    if (!(Test-Path -LiteralPath $profile -PathType Leaf)) { throw 'The installed cockpit profile is unavailable.' }
    for ($path = $profile; $path; $path = [IO.Path]::GetDirectoryName($path)) {
        if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The installed cockpit profile contains a link.'
        }
    }
    return $profile
}
function Get-SmaInstalledEntry([string]$Root) {
    $pointer = Read-SmaLaunchJson (Get-SmaLaunchChild $Root 'current.json')
    if ($pointer.schema -ne 1 -or $pointer.version -cnotmatch '^\d{1,6}\.\d{1,6}\.\d{1,6}$') { throw 'Unsupported installed configuration.' }
    $versionPath = Get-SmaLaunchChild $Root ('versions/' + $pointer.version)
    $executable = Get-SmaLaunchChild $versionPath $pointer.entry
    if (!(Test-Path -LiteralPath $executable -PathType Leaf) -or !$executable.EndsWith('.exe', [StringComparison]::OrdinalIgnoreCase)) { throw 'Installed executable is unavailable.' }
    return @{ Executable = $executable; WorkingDirectory = $versionPath }
}
function Get-SmaDirectEnabled([string]$Root, [string]$Executable, $Configuration) {
    $path = Join-Path $Root 'direct.json'
    try { $file = Get-Item -LiteralPath $path -Force -ErrorAction Stop }
    catch [System.Management.Automation.ItemNotFoundException] {
        $legacy = $Configuration.PSObject.Properties['direct_webrtc']
        return $null -ne $legacy -and $legacy.Value -is [bool] -and $legacy.Value
    } catch { return $false }
    try {
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        [void](Get-SmaLaunchChild $Root 'direct.json')
        $stream = [IO.File]::Open($path, [IO.FileMode]::Open, [IO.FileAccess]::Read, ([IO.FileShare]::Read -bor [IO.FileShare]::Delete))
        try {
            if ($stream.Length -gt 256) { return $false }
            $reader = New-Object IO.StreamReader($stream, (New-Object Text.UTF8Encoding($false, $true)), $false)
            try { $text = $reader.ReadToEnd().TrimStart([char]0xFEFF) } finally { $reader.Dispose() }
        } finally { $stream.Dispose() }
        # Two exact scalar fields. Reject duplicates, unknown keys and coerced booleans.
        $schema = '"schema"[ \t\r\n]*:[ \t\r\n]*1'
        $enabled = '"enabled"[ \t\r\n]*:[ \t\r\n]*(?<enabled>true|false)'
        $pattern = '\A[ \t\r\n]*\{[ \t\r\n]*(?:' + $schema + '[ \t\r\n]*,[ \t\r\n]*' + $enabled +
            '|' + $enabled + '[ \t\r\n]*,[ \t\r\n]*' + $schema + ')[ \t\r\n]*\}[ \t\r\n]*\z'
        if ($text -cnotmatch $pattern -or $Matches['enabled'] -cne 'true') { return $false }
        $peer = Get-SmaLaunchChild ([IO.Path]::GetDirectoryName($Executable)) 'sma-direct.exe'
        return Test-Path -LiteralPath $peer -PathType Leaf
    } catch { return $false }
}
function Get-SmaLaunchPlan([string]$Root) {
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $plan = Get-SmaInstalledEntry $rootPath
    $configuration = Read-SmaLaunchJson (Join-Path $rootPath 'config.json')
    if ($configuration.schema -ne 1) { throw 'Unsupported installed configuration.' }
    $uri = $null
    if (![Uri]::TryCreate($configuration.relay, [UriKind]::Absolute, [ref]$uri) -or $uri.Scheme -ne 'wss' -or $uri.UserInfo -or $uri.Query -or $uri.Fragment) { throw 'Installed relay configuration is invalid.' }
    $state = [IO.Path]::GetFullPath($configuration.state_dir)
    $tokenFile = [IO.Path]::GetFullPath($configuration.token_file)
    if (!(Test-Path -LiteralPath $tokenFile -PathType Leaf)) { throw 'The existing private Token file is unavailable; it was not replaced.' }
    $desktop = Test-SmaDesktopRuntime
    $profile = Get-SmaCockpitProfile $rootPath
    if ($profile -and !$desktop) { throw 'The installed cockpit requires the native desktop runtime.' }
    $arguments = @('workspace')
    if (!$desktop) { $arguments = @('browser', '--workspace') }
    $arguments += @('--relay', $configuration.relay, '--token-file', $tokenFile, '--state-dir', $state)
    if ($profile) { $arguments += @('--cockpit-profile', $profile, '--renderer', 'dom') }
    $directStun = $null
    if (Get-SmaDirectEnabled $rootPath $plan.Executable $configuration) {
        $stun = $configuration.PSObject.Properties['direct_stun_servers']
        if ($null -eq $stun) { $directStun = '[]' }
        elseif ($stun.Value -is [array] -and $stun.Value.Count -le 4 -and
                @($stun.Value | Where-Object { $_ -isnot [string] -or $_.Length -gt 256 }).Count -eq 0) {
            $directStun = ConvertTo-Json -InputObject $stun.Value -Compress
        }
    }
    $plan.Arguments = $arguments
    $plan.StateDir = $state
    $plan.DirectStun = $directStun
    $plan.Mode = if ($desktop) { 'workspace' } else { 'browser' }
    if ($profile) { $plan.CockpitProfile = $profile }
    return $plan
}
function Get-SmaCockpitStartupLink([string]$Root) {
    $launcher = Get-SmaLaunchChild $Root 'Launch.ps1'
    $escapedLauncher = "'" + $launcher.Replace("'", "''") + "'"
    $escapedRoot = "'" + $Root.Replace("'", "''") + "'"
    # older rollback launchers do not implement CockpitBackground
    $command = '$p={0};$c=Get-Command -Name $p -ErrorAction SilentlyContinue;if ($c -and $c.Parameters.ContainsKey(''CockpitBackground'')) {{ & $p -InstallRoot {1} -CockpitBackground }}' -f $escapedLauncher, $escapedRoot
    return @{
        Target = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        Arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -Command ' + (ConvertTo-SmaArgument $command)
        Description = 'SuperMonoAgent cockpit background'
    }
}
function Set-SmaCockpitStartup([string]$Root, [switch]$Disable, [string]$Destination = [Environment]::GetFolderPath('Startup')) {
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    if (!$Destination -or !(Test-Path -LiteralPath $Destination -PathType Container)) { throw 'The current user Startup folder is unavailable.' }
    $path = Get-SmaLaunchChild $Destination 'SuperMonoAgent Cockpit Background.lnk'
    $existing = Test-Path -LiteralPath $path
    if ($Disable -and !$existing) { return @{ cockpit_at_logon = $false } }
    $spec = Get-SmaCockpitStartupLink $rootPath
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($path)
    if ($existing -and ($link.Description -ne $spec.Description -or $link.TargetPath -ne $spec.Target -or $link.Arguments -cne $spec.Arguments)) {
        if ($Disable) { return @{ cockpit_at_logon = $false } }
        throw 'An unrelated Startup shortcut was preserved.'
    }
    if ($Disable) { Remove-Item -LiteralPath $path -Force; return @{ cockpit_at_logon = $false } }
    if (!(Get-SmaCockpitProfile $rootPath)) { throw 'Select a private cockpit profile before enabling logon startup.' }
    [void](Get-SmaInstalledEntry $rootPath)
    if (!$existing) {
        $link.TargetPath = $spec.Target
        $link.Arguments = $spec.Arguments
        $link.Description = $spec.Description
        $link.WorkingDirectory = $rootPath
        $link.Save()
    }
    return @{ cockpit_at_logon = $true }
}
function Start-SmaCockpitProcess([Diagnostics.ProcessStartInfo]$Info) { return [Diagnostics.Process]::Start($Info) }
function Invoke-SmaCockpitBackground([string]$Root) {
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    if (Test-Path -LiteralPath (Join-Path $rootPath '.updates-disabled')) { throw 'The installation is being removed.' }
    $profile = Get-SmaCockpitProfile $rootPath
    if (!$profile) { throw 'The installed cockpit profile is unavailable.' }
    $entry = Get-SmaInstalledEntry $rootPath
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $entry.Executable
    $info.WorkingDirectory = $entry.WorkingDirectory
    $info.Arguments = (@('workspace', '--cockpit-profile', $profile, '--cockpit-background') | ForEach-Object { ConvertTo-SmaArgument $_ }) -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
    $process = Start-SmaCockpitProcess $info
    try {
        if (!$process.WaitForExit(300000) -or $process.ExitCode -ne 0) { throw 'The installed cockpit background process did not become ready.' }
    } finally { $process.Dispose() }
    return @{ started = $true; mode = 'cockpit-background' }
}
function Get-SmaUpdateMutexName([string]$Root) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $value = ([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes([IO.Path]::GetFullPath($Root).ToLowerInvariant())))).Replace('-', '') }
    finally { $hash.Dispose() }
    return 'Local\SuperMonoAgent.ProgramUpdate.' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + '.' + $value
}
function Start-SmaUpdateProcess([Diagnostics.ProcessStartInfo]$Info) { return [Diagnostics.Process]::Start($Info) }
function Start-SmaUpdateWorker([string]$Root, [int]$OwnerPid = 0, [switch]$OneShot, [switch]$NewClient) {
    if ((Test-Path -LiteralPath (Join-Path $Root '.updates-disabled')) -or !(Test-Path -LiteralPath (Join-Path $Root 'Update.ps1')) -or !(Test-Path -LiteralPath (Join-Path $Root 'Install.ps1')) -or !(Test-Path -LiteralPath (Join-Path $Root 'current.json'))) { return $false }
    if (!$NewClient) { try {
        $existing = [Threading.Mutex]::OpenExisting((Get-SmaUpdateMutexName $Root))
        $existing.Dispose();return $true
    } catch [Threading.WaitHandleCannotBeOpenedException] { }
    catch [UnauthorizedAccessException] { return $true }
    }
    $owner = $null
    if (!$OneShot) {
        if ($OwnerPid -gt 0) { $owner = Get-Process -Id $OwnerPid -ErrorAction SilentlyContinue }
        if ($null -eq $owner) { $owner = Get-SmaMainProcess }
    }
    $arguments = @('-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Root 'Update.ps1'), '-InstallRoot', $Root)
    if ($NewClient) { $arguments += '-WaitForPrevious' }
    try {
        if ($OneShot) { $arguments += '-CheckOnce' }
        elseif ($null -ne $owner) { $arguments += @('-OwnerPid', [string]$owner.Id, '-OwnerStartTicks', [string]$owner.StartTime.ToUniversalTime().Ticks) }
        else { $arguments += @('-CheckOnce', '-NoPrompt') }
        $info = New-Object Diagnostics.ProcessStartInfo
        $info.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $info.Arguments = ($arguments | ForEach-Object { ConvertTo-SmaArgument $_ }) -join ' '
        $info.WorkingDirectory = [IO.Path]::GetFullPath($Root)
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
        $process = Start-SmaUpdateProcess $info
        if ($process -is [Diagnostics.Process]) { $process.Dispose() }
        return $true
    } catch { return $false }
}
function Invoke-SmaLaunch([string]$Root) {
    $plan = if (Test-Path -LiteralPath (Join-Path $Root 'cockpit.json')) { Get-SmaLaunchPlan $Root } else { $null }
    if (Test-SmaMainWindow $plan) { $activated = Show-SmaMainWindow $plan;[void](Start-SmaUpdateWorker $Root);return @{ started = $false; reason = 'existing-main-window'; activated = $activated } }
    $name = 'Local\SuperMonoAgent.InstalledMainLaunch.' + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $mutex = New-Object Threading.Mutex($false, $name)
    $owned = $false
    try {
        try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
        if (!$owned) { return @{ started = $false; reason = 'main-window-starting' } }
        if (Test-SmaMainWindow $plan) { $activated = Show-SmaMainWindow $plan;[void](Start-SmaUpdateWorker $Root);return @{ started = $false; reason = 'existing-main-window'; activated = $activated } }
        if ($null -eq $plan) { $plan = Get-SmaLaunchPlan $Root }
        $oldState = [Environment]::GetEnvironmentVariable('SUPERMONO_STATE_DIR', 'Process')
        $oldDirectStun = [Environment]::GetEnvironmentVariable('SUPERMONO_DIRECT_STUN_SERVERS', 'Process')
        try {
            [Environment]::SetEnvironmentVariable('SUPERMONO_STATE_DIR', $plan.StateDir, 'Process')
            $directStun = if ($plan.ContainsKey('DirectStun')) { $plan.DirectStun } else { $null }
            [Environment]::SetEnvironmentVariable('SUPERMONO_DIRECT_STUN_SERVERS', $directStun, 'Process')
            $arguments = ($plan.Arguments | ForEach-Object { ConvertTo-SmaArgument $_ }) -join ' '
            $process = Start-Process -FilePath $plan.Executable -ArgumentList $arguments -WorkingDirectory $plan.WorkingDirectory -WindowStyle Hidden -PassThru
        } finally {
            [Environment]::SetEnvironmentVariable('SUPERMONO_STATE_DIR', $oldState, 'Process')
            [Environment]::SetEnvironmentVariable('SUPERMONO_DIRECT_STUN_SERVERS', $oldDirectStun, 'Process')
        }
        if ($plan.Mode -eq 'workspace') {
            $deadline = [DateTime]::UtcNow.AddSeconds(20)
            while (!$process.HasExited -and !(Test-SmaMainWindow $plan) -and [DateTime]::UtcNow -lt $deadline) { Start-Sleep -Milliseconds 100 }
        }
        if ($process.HasExited -and $process.ExitCode -ne 0) { throw 'The installed application exited unsuccessfully; existing background terminals were not stopped.' }
        $starting = $plan.Mode -eq 'workspace' -and !$process.HasExited -and !(Test-SmaMainWindow $plan)
        $ownerId = 0
        try { $ownerId = [int]$process.Id } catch { }
        [void](Start-SmaUpdateWorker $Root -OwnerPid $ownerId -OneShot:($plan.Mode -eq 'browser') -NewClient)
        return @{ started = (!$starting); starting = $starting; mode = $plan.Mode }
    } finally {
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}
if ($MyInvocation.InvocationName -ne '.') {
    try {
        $result = switch ($PSCmdlet.ParameterSetName) {
            'Background' { Invoke-SmaCockpitBackground $InstallRoot }
            'Enable' { Set-SmaCockpitStartup $InstallRoot }
            'Disable' { Set-SmaCockpitStartup $InstallRoot -Disable }
            default { Invoke-SmaLaunch $InstallRoot }
        }
        $result | ConvertTo-Json -Compress
    }
    catch { Write-Error ('SuperMonoAgent launch failed: ' + $_.Exception.Message); exit 1 }
}
