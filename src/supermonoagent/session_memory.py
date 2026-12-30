"""Persist active terminal working directories and tool commands under D:/aicoding or C:/aicoding."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import socket
import tempfile
import time
from urllib.parse import unquote

_ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]')
_OSC7_RE = re.compile(r'\x1b\]7;file://[^/\x07\x1b]*(/[^\x07\x1b]+)(?:\x07|\x1b\\)')
_PS_PROMPT_RE = re.compile(r'(?:^|\n)PS\s+([A-Za-z]:\\[^\r\n>]{0,240})>')
_CMD_PROMPT_RE = re.compile(r'(?:^|\n)([A-Za-z]:\\[^\r\n>]{0,240})>')
_CD_RE = re.compile(r'^(?:cd|chdir|sl|set-location|pushd)\s+(?:/d\s+)?(.+)$', re.IGNORECASE)
_TRIVIAL_COMMANDS = frozenset({
    'ls', 'dir', 'pwd', 'cls', 'clear', 'exit', 'quit', 'whoami', 'hostname', 'date',
    'cd', 'cd..', 'cd ..', 'cd /', 'cd \\',
})
_SECRET_PATTERNS = (
    (re.compile(r'(--(?:token|api[-_]?key|password|secret)\s+)(\S+)', re.IGNORECASE), r'\1<REDACTED>'),
    (re.compile(r'(\b[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)\s*=\s*)(\S+)', re.IGNORECASE), r'\1<REDACTED>'),
    (re.compile(r'\b(sk-[A-Za-z0-9_.-]{12,})\b'), '<REDACTED>'),
)
_GENERIC_SHELLS = frozenset({'powershell', 'pwsh', 'cmd', 'bash', 'sh', 'zsh'})


def sanitize_command(text: str) -> str:
    cleaned = ' '.join((text or '').strip().split())
    if not cleaned:
        return ''
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned[:400]


def resolve_memory_dir(override: str | Path | None = None) -> Path:
    explicit = override or os.environ.get('SUPERMONO_TERMINAL_MEMORY_DIR', '').strip()
    if explicit:
        target = Path(explicit)
        target.mkdir(parents=True, exist_ok=True)
        return target
    for base in (Path('D:/aicoding'), Path('C:/aicoding')):
        if base.is_dir():
            target = base / 'terminal-memory'
            target.mkdir(parents=True, exist_ok=True)
            return target
    fallback_base = Path('D:/aicoding') if Path('D:/').exists() else Path('C:/aicoding')
    target = fallback_base / 'terminal-memory'
    target.mkdir(parents=True, exist_ok=True)
    return target


def extract_cwd_from_output(data: bytes) -> str | None:
    if not data:
        return None
    text = data.decode('utf-8', errors='ignore')
    osc_matches = _OSC7_RE.findall(text)
    if osc_matches:
        raw_path = unquote(osc_matches[-1])
        if re.match(r'^/[A-Za-z]:/', raw_path):
            raw_path = raw_path[1:].replace('/', '\\')
        if len(raw_path) <= 260:
            return raw_path
    clean = _ANSI_RE.sub('', text)
    for pattern in (_PS_PROMPT_RE, _CMD_PROMPT_RE):
        matches = pattern.findall(clean)
        if matches:
            candidate = matches[-1].strip()
            if candidate and not any(ch in candidate for ch in ('*', '?', '"', '<', '|')):
                return candidate
    return None


def resolve_cd_target(current_cwd: str, command_line: str) -> str | None:
    match = _CD_RE.match((command_line or '').strip())
    if not match:
        return None
    arg = match.group(1).strip()
    if not arg or arg in ('-', '~'):
        return None
    if len(arg) >= 2 and arg[0] in ('"', "'") and arg[0] == arg[-1]:
        arg = arg[1:-1].strip()
    if not arg or any(token in arg for token in (';', '&&', '||', '|', '$', '%')):
        return None
    try:
        base = Path(current_cwd) if current_cwd else Path.home()
        resolved = (base / arg).resolve(strict=False)
        return str(resolved)
    except (OSError, ValueError):
        return None


class InputCommandTracker:
    """Lightweight line buffer for tracking the latest submitted command per session."""

    def __init__(self) -> None:
        self._buf: list[str] = []
        self._escape_mode = ""

    def feed(self, data: bytes) -> list[str]:
        if not data:
            return []
        text = data.decode('utf-8', errors='ignore')
        submitted: list[str] = []
        for ch in text:
            if self._escape_mode:
                mode = self._escape_mode
                if mode == "esc":
                    if ch == "[":
                        self._escape_mode = "csi"
                    elif ch == "]":
                        self._escape_mode = "osc"
                    elif ch == "O":
                        self._escape_mode = "ss3"
                    else:
                        self._escape_mode = ""
                elif mode == "csi":
                    if "@" <= ch <= "~":
                        self._escape_mode = ""
                elif mode == "osc":
                    if ch == "\x07":
                        self._escape_mode = ""
                    elif ch == "\x1b":
                        self._escape_mode = "osc_esc"
                elif mode == "osc_esc":
                    self._escape_mode = ""
                else:
                    self._escape_mode = ""
                continue
            if ch == '\x1b':
                self._escape_mode = "esc"
                continue
            if ch in ('\r', '\n'):
                line = ''.join(self._buf).strip()
                self._buf.clear()
                if line:
                    submitted.append(line)
            elif ch in ('\x08', '\x7f'):
                if self._buf:
                    self._buf.pop()
            elif ch in ('\x03', '\x15'):
                self._buf.clear()
            elif ord(ch) >= 32 and len(self._buf) < 512:
                self._buf.append(ch)
        return submitted


def classify_submitted_command(current_cwd: str, line: str) -> tuple[str | None, str | None]:
    """Return (new_cwd, tool_command) inferred from a submitted command line."""
    stripped = (line or '').strip()
    if not stripped:
        return None, None
    new_cwd = resolve_cd_target(current_cwd, stripped)
    if new_cwd is not None:
        return new_cwd, None
    if stripped.lower() in _TRIVIAL_COMMANDS or stripped.startswith('#'):
        return None, None
    return None, sanitize_command(stripped)


def _safe_machine_slug(machine: str) -> str:
    raw = (machine or socket.gethostname() or 'local').strip()
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', raw).strip('._-')
    return slug[:64] or 'local'


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def build_snapshot(machine: str, entries: list[dict]) -> dict:
    return {
        'schema': 1,
        'machine': machine,
        'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'count': len(entries),
        'terminals': entries,
    }


def render_markdown(snapshot: dict) -> str:
    lines = [
        f"# {snapshot['machine']} 终端会话记忆",
        '',
        f"- 更新时间：`{snapshot['updated_at']}`",
        f"- 记录终端数：`{snapshot['count']}`",
        '',
        '| 窗口名 | 工作路径 (cwd) | 工具 / 命令行 | Shell |',
        '| --- | --- | --- | --- |',
    ]
    for item in snapshot['terminals']:
        title = str(item.get('window_title') or '').replace('|', '\\|')
        cwd = str(item.get('cwd') or '').replace('|', '\\|')
        cmd = str(item.get('command') or item.get('tool') or item.get('shell') or '').replace('|', '\\|')
        shell = str(item.get('shell') or '').replace('|', '\\|')
        lines.append(f'| {title} | `{cwd}` | `{cmd}` | `{shell}` |')
    lines.append('')
    lines.append('## 快速恢复命令（PowerShell）')
    lines.append('')
    for item in snapshot['terminals']:
        title = item.get('window_title') or item.get('session_id') or '终端'
        cwd = item.get('cwd') or ''
        cmd = item.get('command') or ''
        lines.append(f"### {title}")
        lines.append('```powershell')
        if cwd:
            lines.append(f'Set-Location -LiteralPath "{cwd}"')
        if cmd and cmd.lower() not in _GENERIC_SHELLS:
            lines.append(cmd)
        lines.append('```')
        lines.append('')
    return '\n'.join(lines)


class TerminalMemoryStore:
    """Writes non-empty terminal snapshots atomically to D:/aicoding or C:/aicoding."""

    def __init__(self, machine: str = '', memory_dir: str | Path | None = None) -> None:
        self.machine = (machine or socket.gethostname() or 'local').strip()
        self._override_dir = memory_dir
        self._last_digest: str | None = None

    def save(self, entries: list[dict], *, force: bool = False) -> Path | None:
        # Never overwrite the saved snapshot with an empty list (e.g. during OS shutdown).
        if not entries:
            return None
        normalized = []
        for item in entries:
            cwd = str(item.get('cwd') or '').strip()
            shell = str(item.get('shell') or '').strip()
            tool = str(item.get('tool') or '').strip()
            command = sanitize_command(str(item.get('command') or ''))
            if not command and tool and tool.lower() not in _GENERIC_SHELLS:
                command = tool
            elif not command and shell and shell.lower() not in _GENERIC_SHELLS:
                command = shell
            normalized.append({
                'window_id': str(item.get('window_id') or ''),
                'window_title': str(item.get('window_title') or ''),
                'session_id': str(item.get('session_id') or ''),
                'shell': shell,
                'cwd': cwd,
                'tool': tool,
                'command': command,
            })
        digest = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        if not force and digest == self._last_digest:
            return None
        directory = resolve_memory_dir(self._override_dir)
        slug = _safe_machine_slug(self.machine)
        snapshot = build_snapshot(self.machine, normalized)
        json_path = directory / f'{slug}-terminals.json'
        md_path = directory / f'{slug}-terminals.md'
        _atomic_write_text(json_path, json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n')
        _atomic_write_text(md_path, render_markdown(snapshot))
        self._last_digest = digest
        return json_path
