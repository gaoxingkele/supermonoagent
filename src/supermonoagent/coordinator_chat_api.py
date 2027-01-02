"""Read-only coordinator adapters for three official Chat Completions APIs."""
from __future__ import annotations

import json
import re
from threading import Event
from urllib.request import Request

from .assistant_provider import AnalysisError
from .coordinator_http import (
    MAX_OUTPUT_TOKENS, MAX_REQUEST_BYTES, SYSTEM_INSTRUCTION, RequestCancellation,
    input_json, output_schema, parse_analysis_text, read_response, strict_json,
)


_API_URLS = {
    'kimi_api': 'https://api.moonshot.cn/v1/chat/completions',
    'kimi_coding_api': 'https://api.kimi.com/coding/v1/chat/completions',
    'glm_api': 'https://open.bigmodel.cn/api/paas/v4/chat/completions',
    'doubao_api': 'https://ark.cn-beijing.volces.com/api/v3/chat/completions',
    'qwen_api': 'https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions',
    'minimax_api': 'https://api.minimaxi.com/v1/chat/completions',
}
DEFAULT_MODELS = {
    'kimi_api': 'kimi-k2.6',
    'kimi_coding_api': 'k3.1-pro',
    'glm_api': 'glm-5.3',
    'doubao_api': 'doubao-seed-2-1-pro-260915',
    'qwen_api': 'qwen4-max',
    'minimax_api': 'MiniMax-M4',
}
ALLOWED_MODELS = {
    'kimi_api': frozenset({'kimi-k2.6', 'kimi-k3', 'kimi-k3.1-pro', 'kimi-k3.1-pro-highspeed'}),
    'kimi_coding_api': frozenset({
        'k3.2-flash', 'k3.1-pro', 'k3.1-pro-highspeed',
        'k3', 'k3-256k', 'kimi-for-coding', 'kimi-for-coding-highspeed',
    }),
    'glm_api': frozenset({'glm-5.3-flash', 'glm-5.3-flashx', 'glm-5.3', 'glm-5.4'}),
    'doubao_api': frozenset({'doubao-seed-2-1-pro-260915'}),
    'qwen_api': frozenset({'qwen4-max'}),
    'minimax_api': frozenset({'MiniMax-M4'}),
}
# Standard GLM bearer keys can contain a dot separating the key ID and secret.
_BEARER_KEY = re.compile(r'[A-Za-z0-9_.-]{1,8192}')


def _parse_reply(raw: bytes, api_key: str) -> dict:
    try:
        envelope = strict_json(raw)
        choices = envelope['choices']
        if envelope.get('error') or not isinstance(choices, list) or len(choices) != 1:
            raise ValueError
        choice = choices[0]
        message = choice['message']
        if (choice['finish_reason'] != 'stop' or message['role'] != 'assistant'
                or any(message.get(field) for field in ('tool_calls', 'function_call', 'refusal',
                                                         'audio', 'annotations'))):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise AnalysisError('invalid_response') from None
    return parse_analysis_text(message.get('content'), api_key)


class CoordinatorChatApiProvider:
    """Use a configured standard API key only with its own vendor and selected model."""

    def __init__(self, provider: str, api_key: str, model: str | None = None, timeout: float = 30):
        if not isinstance(provider, str) or provider not in _API_URLS:
            raise AnalysisError('invalid_config')
        model = DEFAULT_MODELS[provider] if model is None else model
        if (not isinstance(model, str) or model not in ALLOWED_MODELS[provider]
                or not isinstance(api_key, str) or not _BEARER_KEY.fullmatch(api_key)
                or (provider == 'kimi_api' and api_key.startswith('sk-kimi-'))
                or api_key in model or type(timeout) not in (int, float) or not 0 < timeout <= 90):
            raise AnalysisError('invalid_config')
        self._provider = provider
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._closed = Event()

    def capabilities(self) -> dict:
        return {'provider': self._provider, 'model': self._model,
                'structured_output': True, 'tools': False}

    def analyze(self, request: dict, *, cancel: Event) -> dict:
        key = self._api_key
        if self._closed.is_set():
            raise AnalysisError('provider_closed')
        if cancel.is_set():
            raise AnalysisError('cancelled')
        projected = input_json(request, key)
        response_schema = output_schema(request['scope_revision'])
        instruction = SYSTEM_INSTRUCTION
        if request['kind'] == 'question' and not request['evidence']:
            # The quoted excerpts are in the question. There are no structured
            # session records to report, and JSON object mode does not enforce their schema.
            response_schema['properties']['items'] = {'type': 'array', 'items': False, 'maxItems': 0}
            instruction += (' Answer in "summary" using the question and its quoted excerpts. '
                            'Keep "items" empty and do not invent session IDs.')
        schema = json.dumps(response_schema, separators=(',', ':'))
        messages = [
            {'role': 'system', 'content': f'{instruction}\nRequired JSON schema: {schema}'},
            {'role': 'user', 'content': projected},
        ]
        payload = {'model': self._model, 'messages': messages, 'stream': False,
                   'response_format': {'type': 'json_object'}}
        if self._provider in ('glm_api', 'kimi_coding_api'):
            payload.update(max_tokens=MAX_OUTPUT_TOKENS, reasoning_effort='low')
        elif self._provider in ('qwen_api', 'minimax_api'):
            payload['max_tokens'] = MAX_OUTPUT_TOKENS
        else:
            payload['max_completion_tokens'] = MAX_OUTPUT_TOKENS
            if self._provider == 'doubao_api' or self._model == 'kimi-k2.6':
                payload['thinking'] = {'type': 'disabled'}
            else:
                payload['reasoning_effort'] = 'low'
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(raw) > MAX_REQUEST_BYTES:
            raise AnalysisError('request_too_large')
        user_agent = 'KimiCLI/1.0' if self._provider == 'kimi_coding_api' else 'SuperMonoAgent/0.3'
        outbound = Request(_API_URLS[self._provider], data=raw, method='POST', headers={
            'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
            'Accept': 'application/json', 'User-Agent': user_agent,
        })
        cancelled = RequestCancellation(cancel, self._closed)
        result = _parse_reply(read_response(outbound, self._timeout, cancelled), key)
        if cancelled.is_set():
            raise AnalysisError('cancelled')
        return result

    def close(self) -> None:
        self._closed.set()
        self._api_key = ''
