"""Desktop shell bridge: opens user-activated links in the local browser."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
import webbrowser

_STDLIB_WEBBROWSER_OPEN = webbrowser.open
_DISALLOWED_WIN_HANDLERS = frozenset({
    'openwith.exe', 'launchwinapp.exe', 'explorer.exe', 'cmd.exe', 'powershell.exe', 'pwsh.exe',
    'winstore.app.exe',
})


def _extract_windows_exe(command: str) -> str | None:
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        parts = shlex.split(command, posix=False)
    except ValueError:
        return None
    if not parts:
        return None
    candidate = os.path.expandvars(parts[0].strip().strip('"'))
    if not candidate:
        return None
    resolved = candidate if os.path.isabs(candidate) else (shutil.which(candidate) or '')
    if not resolved or not os.path.isfile(resolved):
        return None
    if Path(resolved).name.lower() in _DISALLOWED_WIN_HANDLERS:
        return None
    return resolved


def _windows_browser_executable(scheme: str = 'https') -> str | None:
    if sys.platform != 'win32':
        return None
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        for proto in (scheme, 'https', 'http'):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    rf'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{proto}\UserChoice',
                ) as key:
                    prog_id, _ = winreg.QueryValueEx(key, 'ProgId')
                if isinstance(prog_id, str) and prog_id.strip():
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf'{prog_id.strip()}\shell\open\command') as cmd_key:
                        command, _ = winreg.QueryValueEx(cmd_key, '')
                    exe = _extract_windows_exe(command)
                    if exe:
                        return exe
            except OSError:
                pass
        for name in ('msedge.exe', 'chrome.exe', 'firefox.exe', 'brave.exe'):
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(root, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}') as key:
                        path_val, _ = winreg.QueryValueEx(key, '')
                    exe = _extract_windows_exe(path_val)
                    if exe:
                        return exe
                except OSError:
                    pass
    for candidate in (
        Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe',
        Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Microsoft/Edge/Application/msedge.exe',
        Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.environ.get('LOCALAPPDATA', '')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Mozilla Firefox/firefox.exe',
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def open_in_browser(url: str, *, browser_module=None) -> bool:
    """Open a validated http(s) URL directly in the local browser without triggering Microsoft Store."""
    if not isinstance(url, str):
        raise ValueError('URL must be a string')
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('Only absolute http(s) URLs can be opened')
    target = parsed.geturl()
    mod = browser_module or webbrowser
    if mod.open is not _STDLIB_WEBBROWSER_OPEN:
        return bool(mod.open(target, new=2))
    if sys.platform == 'win32':
        exe = _windows_browser_executable(parsed.scheme)
        if exe:
            flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)
            try:
                subprocess.Popen(
                    [exe, target],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
                return True
            except OSError:
                pass
    return bool(mod.open(target, new=2))


class DesktopShell:
    def __init__(self, window, url):
        self._window, self._origin = window, urlsplit(url)
        window.expose(self.open_external)

    def _allowed(self):
        current = urlsplit(self._window.get_current_url() or '')
        return ((current.scheme, current.netloc) == (self._origin.scheme, self._origin.netloc)
                and current.path.rstrip('/') == '/workspace')

    def open_external(self, url):
        if not self._allowed():
            raise ValueError('External browser unavailable on this page')
        return open_in_browser(url, browser_module=webbrowser)
