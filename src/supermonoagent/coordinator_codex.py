"""Local Codex CLI decision adapter using the current user's already-logged-in session."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time

from .assistant_provider import AnalysisError
from .conversation_sources import private_directory
from .coordinator_http import RequestCancellation


CODEX_PROVIDER = 'codex_cli'
_PROMPT_PREFIX = (
    '你是 SuperMonoAgent 终端群聊的只读决策与总结助手。'
    '只根据提供的上下文与你的通用知识直接输出纯文本结果（不超过 1,600 字），'
    '不要调用工具、不要读写文件、不要执行命令、不要联网，也不要输出 markdown 代码块包裹。\n'
)
_STRIP_ENV_KEYS = frozenset({
    'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'KIMI_API_KEY', 'KIMI_CODING_API_KEY',
    'DOUBAO_API_KEY', 'GLM_API_KEY', 'QWEN_API_KEY', 'MINIMAX_API_KEY',
})
_FORBIDDEN_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_VERSION_RE = re.compile(r'(\d+\.\d+\.\d+)')


def installed_cli() -> Path | None:
    found = shutil.which('codex')
    if found:
        path = Path(found).resolve()
        if path.is_file():
            return path
    if sys.platform == 'win32':
        local = os.environ.get('LOCALAPPDATA')
        if local:
            candidate = Path(local) / 'Programs' / 'OpenAI' / 'Codex' / 'bin' / 'codex.exe'
            if candidate.is_file():
                return candidate
    return None


def _detect_version(path: Path) -> str:
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        res = subprocess.run(
            [str(path), '--version'],
            capture_output=True, text=True, timeout=6, encoding='utf-8', errors='replace',
            creationflags=flags,
        )
        match = _VERSION_RE.search((res.stdout or '') + ' ' + (res.stderr or ''))
        return match.group(1) if match else ''
    except (OSError, subprocess.SubprocessError):
        return ''


def _cli_environment() -> dict[str, str]:
    env = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith('SUPERMONO_COORDINATOR_')
        and name.upper() not in _STRIP_ENV_KEYS
    }
    return env


def format_request_prompt(request: dict) -> str:
    kind = request.get('kind')
    question = (request.get('question') or '').strip()
    evidence = request.get('evidence') or []
    if kind == 'question' and not evidence and question:
        return _PROMPT_PREFIX + question
    payload = {'kind': kind, 'question': question, 'evidence': evidence}
    return _PROMPT_PREFIX + json.dumps(payload, ensure_ascii=False)


def sanitize_cli_answer(text: str) -> str:
    cleaned = _FORBIDDEN_CTRL.sub('', (text or '')).strip()
    if len(cleaned) > 1800:
        cleaned = cleaned[:1797].rstrip() + '...'
    if not cleaned:
        raise AnalysisError('invalid_response')
    return cleaned


def run_cli_process(argv: list[str], *, cwd: Path, env: dict[str, str],
                    stdin_text: str | None, timeout: float,
                    cancelled: RequestCancellation) -> tuple[int, str, str]:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    stdin_mode = subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), env=env, stdin=stdin_mode,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=flags,
        )
    except OSError:
        raise AnalysisError('provider_unavailable') from None

    payload = stdin_text.encode('utf-8') if stdin_text is not None else None
    deadline = time.monotonic() + timeout
    try:
        if payload is not None and proc.stdin is not None:
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except OSError:
                pass
        while proc.poll() is None:
            if cancelled.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise AnalysisError('cancelled')
            if time.monotonic() >= deadline:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise AnalysisError('timeout')
            time.sleep(0.05)
        out_bytes = proc.stdout.read() if proc.stdout is not None else b''
        err_bytes = proc.stderr.read() if proc.stderr is not None else b''
        return proc.returncode or 0, out_bytes.decode('utf-8', errors='replace'), err_bytes.decode('utf-8', errors='replace')
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


class CodexCliProvider:
    """Decision and summary adapter powered by the local logged-in Codex CLI."""

    def __init__(self, path: Path | None, *, timeout: float = 55.0):
        if path is None or not Path(path).is_file():
            raise AnalysisError('provider_unavailable')
        self._path = Path(path)
        self._timeout = timeout
        self._version = _detect_version(self._path)
        self._closed = Event()

    def capabilities(self) -> dict:
        model = f'CLI {self._version}' if self._version else 'CLI'
        return {
            'provider': CODEX_PROVIDER,
            'model': model,
            'structured_output': False,
            'tools': False,
        }

    def analyze(self, request: dict, *, cancel: Event) -> dict:
        if self._closed.is_set():
            raise AnalysisError('provider_closed')
        cancelled = RequestCancellation(cancel, self._closed)
        if cancelled.is_set():
            raise AnalysisError('cancelled')
        prompt = format_request_prompt(request)
        env = _cli_environment()
        with TemporaryDirectory(prefix='sma-codex-decision-') as directory:
            root = private_directory(directory)
            work = private_directory(root / 'work').resolve()
            out_file = root / 'last-message.txt'
            argv = [
                str(self._path), 'exec',
                '--ephemeral',
                '--skip-git-repo-check',
                '--sandbox', 'read-only',
                '-c', 'model_reasoning_effort=low',
                '--color', 'never',
                '-o', str(out_file),
                '-C', str(work),
                '-',
            ]
            rc, stdout, _stderr = run_cli_process(
                argv, cwd=work, env=env, stdin_text=prompt,
                timeout=self._timeout, cancelled=cancelled,
            )
            if cancelled.is_set():
                raise AnalysisError('cancelled')
            if rc != 0:
                raise AnalysisError('provider_unavailable')
            text = out_file.read_text(encoding='utf-8', errors='replace') if out_file.is_file() else stdout
            answer = sanitize_cli_answer(text)
        return {
            'schema_version': 1,
            'scope_revision': request['scope_revision'],
            'summary': answer,
            'items': [],
            'limitations': [],
        }

    def close(self) -> None:
        self._closed.set()
