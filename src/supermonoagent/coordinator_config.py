"""Load analysis credentials from a file selected by the local launcher."""
import re
from pathlib import Path

from .assistant_provider import AnalysisError


FILE_LIMIT = 16 * 1024
_ASSIGNMENT = re.compile(r'\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*')
_PROVIDERS = ('deepseek', 'kimi', 'kimi_coding', 'doubao', 'glm', 'qwen', 'minimax', 'gemini')
_FIELDS = {alias: identity for vendor in _PROVIDERS for alias, identity in (
    (vendor, (vendor, 'key')), (f'{vendor}_api_key', (vendor, 'key')),
    (f'{vendor}_model', (vendor, 'model')),
)}
_FIELDS['glm_coding_plan_api_key'] = ('glm_coding_plan', 'key')


def read_provider_file(path):
    if not path:
        return {}
    try:
        file = Path(path).resolve(strict=True)
        if not file.is_file():
            raise ValueError
        with file.open('rb') as stream:
            raw = stream.read(FILE_LIMIT + 1)
        if len(raw) > FILE_LIMIT:
            raise ValueError
        text = raw.decode('utf-8-sig')
    except (OSError, ValueError):
        raise AnalysisError('invalid_config') from None
    values = {}
    for line in text.splitlines():
        match = _ASSIGNMENT.fullmatch(line)
        field = _FIELDS.get(match[1].casefold()) if match else None
        if field is None:
            continue
        value = match[2]
        if len(value) >= 2 and value[0] in ('"', "'") and value[0] == value[-1]:
            value = value[1:-1]
        vendor, kind = field
        profile = values.setdefault(vendor, {})
        if kind in profile and profile[kind] != value:
            raise AnalysisError('invalid_config')
        profile[kind] = value
    return values


def configured_providers(path, *, enabled=None, gemini_key=None, gemini_model=None, allow_agy=False):
    vendors = _PROVIDERS
    if enabled is not None:
        vendors = tuple(dict.fromkeys(name.strip().casefold() for name in enabled.split(',')))
        options = (*_PROVIDERS, 'codex', 'agy') if allow_agy else _PROVIDERS
        if any(name not in options for name in vendors):
            raise AnalysisError('invalid_config')
    values = read_provider_file(path)
    if gemini_key:
        values['gemini'] = {'key': gemini_key, 'model': gemini_model}
    providers = []
    for vendor in vendors:
        if vendor == 'codex':
            from .coordinator_codex import CodexCliProvider, installed_cli as installed_codex_cli
            try:
                providers.append(CodexCliProvider(installed_codex_cli()))
            except AnalysisError:
                continue
            continue
        if vendor == 'agy':
            from .coordinator_agy import AgyQuestionProvider, installed_cli
            try:
                providers.append(AgyQuestionProvider(installed_cli()))
            except AnalysisError:
                continue
            continue
        config = values.get(vendor)
        if not config or not config.get('key'):
            continue
        try:
            if vendor == 'gemini':
                from .gemini_api import GeminiApiProvider
                adapter = GeminiApiProvider(model=config.get('model'), api_key=config['key'])
            elif vendor == 'deepseek':
                from .deepseek_api import DeepSeekApiProvider
                adapter = DeepSeekApiProvider(model=config.get('model', 'deepseek-flash'), api_key=config['key'])
            else:
                from .coordinator_chat_api import CoordinatorChatApiProvider
                adapter = CoordinatorChatApiProvider(f'{vendor}_api', config['key'], model=config.get('model'))
        except AnalysisError:
            if len(values) == 1:
                raise
            continue
        providers.append(adapter)
    if not providers:
        raise AnalysisError('invalid_config')
    return providers
