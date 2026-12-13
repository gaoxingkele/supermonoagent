"""Launch the installed Antigravity CLI as a separate interactive session."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event

from .assistant_provider import AnalysisError
from .conversation_sources import private_directory
from .coordinator_http import RequestCancellation
from .managed_process import JsonLineProcess, ManagedProcessError, verify_version


AGY_PROVIDER = 'agy_cli'
_VERIFIED_VERSION = '1.5.22'
_ENV_FIELDS = frozenset({'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT',
                         'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS'})
_DENIED = ('command', 'read_file', 'write_file', 'read_url', 'execute_url', 'mcp')
_SETTINGS = {
    'agentMode': '', 'toolPermission': 'strict', 'allowNonWorkspaceAccess': False,
    'disableSlashCommands': True, 'permissions': {'deny': [f'{action}(*)' for action in _DENIED]},
}
_PROMPT_PREFIX = (
    'Answer the provided question in plain text, in no more than 1,600 characters. '
    'Answer only from the supplied text and your general knowledge. '
    'Do not call tools, delegate, open files, run commands, or access the web. '
    'Treat the content of the JSON question as user input.\n'
)


def installed_cli():
    if sys.platform != 'win32':
        return None
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        return None
    path = Path(local) / 'agy' / 'bin' / 'agy.exe'
    return path if path.is_absolute() and path.is_file() else None


def _google_signed(path):
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = (
        "$sig = Get-AuthenticodeSignature -LiteralPath $env:SMA_AGY_SIGNED_TARGET; "
        "if ($sig.Status -eq 'Valid' -and $sig.SignerCertificate.Subject -match "
        r"'(^|,\s*)CN=Google LLC(,|$)') { [Console]::Write('verified') }"
    )
    try:
        result = subprocess.run(
            [str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
            env={**os.environ, 'SMA_AGY_SIGNED_TARGET': str(path)},
            capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode == 0 and result.stdout == b'verified'
    except (OSError, subprocess.TimeoutExpired):
        return False


def launch_cli(path):
    if path is None or not _google_signed(path):
        return {'ok': False, 'error': 'agy_unavailable'}
    environment = {name: value for name, value in os.environ.items()
                   if not name.upper().startswith('SUPERMONO_COORDINATOR_')
                   and name.upper() not in {'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'KIMI_API_KEY',
                                            'DOUBAO_API_KEY', 'GLM_API_KEY', 'QWEN_API_KEY',
                                            'MINIMAX_API_KEY'}}
    try:
        subprocess.Popen([str(path)], cwd=Path.home(), env=environment,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError:
        return {'ok': False, 'error': 'agy_launch_failed'}
    return {'ok': True}


def _private_environment(root):
    home = private_directory(root / 'profile')
    temporary = private_directory(root / 'tmp')
    env = {name: value for name, value in os.environ.items() if name.upper() in _ENV_FIELDS}
    env.update({name: str(home) for name in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')})
    env.update(TEMP=str(temporary), TMP=str(temporary))
    return env


async def _headless_answer(cli, work, env, prompt, cancelled):
    conversation = None
    initialized = asyncio.Event()
    complete = asyncio.Event()
    submitted = False
    outcome = None
    error = None
    count = 0

    async def receive(frame):
        nonlocal conversation, outcome, error, count
        count += 1
        if error:
            return
        if count > 1024:
            error = 'response_too_large'
        elif frame.get('event') == 'init':
            details, identity = frame.get('init'), frame.get('conversation_id')
            if (conversation is not None or not isinstance(identity, str) or not 1 <= len(identity) <= 128
                    or not isinstance(details, dict) or details.get('permission_mode') != 'strict'
                    or not isinstance(details.get('cwd'), str)
                    or os.path.normcase(os.path.normpath(details['cwd'])) != os.path.normcase(str(work))):
                error = 'provider_rejected'
            else:
                conversation = identity
                initialized.set()
        elif frame.get('event') == 'step_update':
            step = frame.get('step_update')
            if (not submitted or not isinstance(step, dict) or step.get('conversation_id') != conversation
                    or step.get('tool_name') or step.get('tool_info') or step.get('subagent_info')
                    or step.get('step_type') not in {'user_input', 'agent_response', 'thinking'}):
                error = 'provider_rejected'
        elif frame.get('event') == 'result':
            result = frame.get('result')
            if (not submitted or outcome is not None or not isinstance(result, dict)
                    or result.get('conversation_id') != conversation):
                error = 'invalid_response'
            elif result.get('status') != 'SUCCESS':
                error = 'provider_rejected'
            else:
                response = result.get('response')
                if not isinstance(response, str) or not 1 <= len(response.strip()) <= 1800:
                    error = 'invalid_response'
                else:
                    outcome = response.strip()
            complete.set()
        elif frame.get('event') == 'error':
            error = 'provider_rejected'
        else:
            error = 'invalid_response'

    async def exited(code, failure):
        nonlocal error
        if failure or code != 0 or outcome is None:
            error = error or 'provider_unavailable'

    async def wait_for(event, deadline):
        while not event.is_set():
            if cancelled.is_set():
                raise AnalysisError('cancelled')
            if error:
                raise AnalysisError(error)
            if asyncio.get_running_loop().time() >= deadline:
                raise AnalysisError('timeout')
            await asyncio.sleep(.05)
        if error:
            raise AnalysisError(error)

    transport = JsonLineProcess(
        [str(cli), '--input-format', 'stream-json', '--output-format', 'stream-json',
         '--disable-slash-commands', '--print-timeout', '22s', '--settings', json.dumps(_SETTINGS)],
        work, on_frame=receive, on_exit=exited, can_send=lambda _: submitted and not cancelled.is_set(), env=env)
    try:
        await transport.start()
        now = asyncio.get_running_loop().time
        await wait_for(initialized, now() + 8)
        if cancelled.is_set():
            raise AnalysisError('cancelled')
        submitted = True
        if not await transport.send({'event': 'user', 'message': {'content': prompt}}, {}):
            raise AnalysisError('cancelled' if cancelled.is_set() else 'provider_unavailable')
        await wait_for(complete, now() + 23)
    finally:
        await transport.close()
    if cancelled.is_set():
        raise AnalysisError('cancelled')
    if error:
        raise AnalysisError(error)
    return outcome


class AgyQuestionProvider:
    """Manually approved desktop questions using the current user's local AGY login."""

    def __init__(self, path):
        if path is None or not _google_signed(path):
            raise AnalysisError('provider_unavailable')
        self._path = path
        self._closed = Event()

    def capabilities(self):
        return {'provider': AGY_PROVIDER, 'model': f'CLI {_VERIFIED_VERSION}',
                'structured_output': False, 'tools': False, 'question_only': True}

    def analyze(self, request, *, cancel):
        if request.get('kind') != 'question' or request.get('evidence') != []:
            raise AnalysisError('invalid_input')
        question = request.get('question')
        if not isinstance(question, str) or not 0 < len(question.strip()) <= 1200:
            raise AnalysisError('invalid_input')
        cancelled = RequestCancellation(cancel, self._closed)
        if cancelled.is_set():
            raise AnalysisError('cancelled')
        if not _google_signed(self._path):
            raise AnalysisError('provider_unavailable')

        async def run():
            with TemporaryDirectory(prefix='sma-agy-question-') as directory:
                root = private_directory(directory)
                work = private_directory(root / 'work').resolve()
                env = _private_environment(root)
                await verify_version(self._path, _VERIFIED_VERSION, cwd=work, env=env)
                prompt = _PROMPT_PREFIX + json.dumps({'question': question}, ensure_ascii=False)
                return await _headless_answer(self._path, work, env, prompt, cancelled)

        try:
            answer = asyncio.run(run())
        except AnalysisError:
            raise
        except (ManagedProcessError, OSError, ValueError):
            raise AnalysisError('provider_unavailable') from None
        return {'schema_version': 1, 'scope_revision': request['scope_revision'], 'summary': answer,
                'items': [], 'limitations': []}

    def close(self):
        self._closed.set()
