import json
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

import pytest

from supermonoagent import coordinator_chat_api as chat, coordinator_http
from supermonoagent.assistant_provider import AnalysisError
from test_gemini_api import REQUEST, RESULT, _https_server


KEY = 'synthetic-id.secret'
ROUTES = [
    ('kimi_api', 'kimi-k2.6', 'api.moonshot.cn', '/v1/chat/completions'),
    ('kimi_coding_api', 'k3.1-pro', 'api.kimi.com', '/coding/v1/chat/completions'),
    ('glm_api', 'glm-5.3', 'open.bigmodel.cn', '/api/paas/v4/chat/completions'),
    ('doubao_api', 'doubao-seed-2-1-pro-260915', 'ark.cn-beijing.volces.com', '/api/v3/chat/completions'),
]


def _reply(*, finish_reason='stop', **message_fields):
    message = {'role': 'assistant', 'content': json.dumps(RESULT), **message_fields}
    return {'choices': [{'index': 0, 'message': message, 'finish_reason': finish_reason}]}


def _use_server(monkeypatch, server, provider='kimi_api'):
    url, received, context = server
    monkeypatch.setitem(chat._API_URLS, provider, f'https://{urlsplit(url).netloc}/chat/completions')
    monkeypatch.setattr(coordinator_http.ssl, 'create_default_context', lambda: context)
    return received


@pytest.mark.parametrize('provider,model,host,path', ROUTES)
def test_fixed_vendor_routing_ignores_untrusted_overrides(monkeypatch, provider, model, host, path):
    calls = []

    def fake_http(outbound, timeout, cancel):
        calls.append(outbound)
        return json.dumps(_reply(reasoning_content='Internal reasoning omitted.')).encode()

    monkeypatch.setattr(chat, 'read_response', fake_http)
    client = chat.CoordinatorChatApiProvider(provider, KEY)
    result = client.analyze({**REQUEST, 'model': 'unapproved', 'endpoint': 'https://example.invalid'},
                            cancel=Event())
    assert result == RESULT
    assert client.capabilities() == {'provider': provider, 'model': model,
                                    'structured_output': True, 'tools': False}
    [outbound] = calls
    target = urlsplit(outbound.full_url)
    assert (target.scheme, target.netloc, target.path, target.query) == ('https', host, path, '')
    assert outbound.get_method() == 'POST' and outbound.get_header('Authorization') == f'Bearer {KEY}'
    assert outbound.get_header('Cookie') is None
    payload = json.loads(outbound.data)
    assert payload['model'] == model and payload['stream'] is False
    assert payload['response_format'] == {'type': 'json_object'}
    assert not {'endpoint', 'tools', 'tool_choice', 'functions', 'function_call'} & payload.keys()
    assert KEY.encode() not in outbound.data
    assert payload['messages'][0]['role'] == 'system'
    schema = json.loads(payload['messages'][0]['content'].split('Required JSON schema: ', 1)[1])
    assert schema['properties']['scope_revision']['enum'] == [REQUEST['scope_revision']]
    assert set(schema['required']) == set(RESULT)
    assert payload['messages'][1]['role'] == 'user'
    sent = json.loads(payload['messages'][1]['content'])
    assert set(sent) == {'scope_revision', 'evidence', 'question', 'kind'}
    assert not {'output_reference', 'contents'} & sent['evidence'][0].keys()
    if provider in ('glm_api', 'kimi_coding_api'):
        assert 0 < payload['max_tokens'] <= 2048 and payload['reasoning_effort'] == 'low'
        assert 'thinking' not in payload
    else:
        assert 0 < payload['max_completion_tokens'] <= 2048
        assert payload['thinking'] == {'type': 'disabled'}
    if provider == 'kimi_coding_api':
        assert outbound.get_header('User-agent') == 'KimiCLI/1.0'


@pytest.mark.parametrize('provider,key,model', [
    ('invalid', KEY, None), ('glm_api', KEY, 'kimi-k2.6'),
    ('doubao_api', KEY, 'ep-unverified-private-endpoint'),
    ('glm_api', 'x\r\nInjected: header', None), ('kimi_api', '', None),
])
def test_rejects_unpinned_models_and_unsafe_keys(provider, key, model):
    with pytest.raises(AnalysisError, match='^invalid_config$'):
        chat.CoordinatorChatApiProvider(provider, key, model)


def test_glm_questions_without_structured_evidence_request_summary_only(monkeypatch):
    calls = []
    question = {**REQUEST, 'kind': 'question', 'evidence': [],
                'question': 'Compare the two final replies explicitly quoted below.'}
    summary = {**RESULT, 'items': []}

    def fake_http(outbound, *_):
        calls.append(json.loads(outbound.data))
        return json.dumps(_reply(content=json.dumps(summary))).encode()

    monkeypatch.setattr(chat, 'read_response', fake_http)
    provider = chat.CoordinatorChatApiProvider('glm_api', KEY)
    assert provider.analyze(question, cancel=Event()) == summary
    [sent] = calls
    system = sent['messages'][0]['content']
    instruction, schema = system.split('\nRequired JSON schema: ')
    assert 'Keep "items" empty' in instruction
    assert json.loads(schema)['properties']['items'] == {'type': 'array', 'items': False, 'maxItems': 0}
    assert json.loads(sent['messages'][1]['content'])['question'] == question['question']


def test_synthetic_tls_and_preflight_secret_guard(monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:1')
    monkeypatch.setenv('NO_PROXY', '')
    with _https_server(_reply()) as server:
        received = _use_server(monkeypatch, server)
        client = chat.CoordinatorChatApiProvider('kimi_api', KEY)
        with pytest.raises(AnalysisError, match='^invalid_input$'):
            client.analyze({**REQUEST, 'question': f'Do not send {KEY}'}, cancel=Event())
        assert not received
        assert client.analyze(REQUEST, cancel=Event()) == RESULT
    [(path, headers, raw)] = received
    assert path == '/chat/completions' and headers['Authorization'] == f'Bearer {KEY}'
    assert KEY.encode() not in raw and b'fixture terminal output' not in raw


@pytest.mark.parametrize('status,code', [(401, 'unauthorized'), (403, 'unauthorized'),
    (429, 'rate_limited'), (500, 'provider_unavailable'), (400, 'provider_rejected')])
def test_http_errors_are_redacted(monkeypatch, status, code):
    with _https_server({'error': f'upstream details {KEY}'}, status=status) as server:
        _use_server(monkeypatch, server, 'glm_api')
        with pytest.raises(AnalysisError, match=f'^{code}$'):
            chat.CoordinatorChatApiProvider('glm_api', KEY).analyze(REQUEST, cancel=Event())


def test_https_rejects_redirects_and_never_forwards_bearer_key(monkeypatch):
    with _https_server(_reply()) as target, _https_server(
            _reply(), status=307, headers={'Location': target[0]}) as source:
        received = _use_server(monkeypatch, source, 'doubao_api')
        with pytest.raises(AnalysisError, match='^provider_rejected$'):
            chat.CoordinatorChatApiProvider('doubao_api', KEY).analyze(REQUEST, cancel=Event())
        assert len(received) == 1 and not target[1]


@pytest.mark.parametrize('trickle', ['header', 'body'])
def test_trickled_https_exceeds_total_deadline(monkeypatch, trickle):
    with _https_server(_reply(), trickle=trickle) as server:
        _use_server(monkeypatch, server)
        client = chat.CoordinatorChatApiProvider('kimi_api', KEY, timeout=.3)
        start = monotonic()
        with pytest.raises(AnalysisError, match='^timeout$'):
            client.analyze(REQUEST, cancel=Event())
        assert monotonic() - start < 2


@pytest.mark.parametrize('body', [
    [], b'{"choices":[],"choices":[]}', b'{"choices": NaN}',
    _reply(content='plain text'), _reply(content='{"summary":1,"summary":2}'),
    _reply(finish_reason='length'), _reply(finish_reason='tool_calls'),
    _reply(tool_calls=[{'type': 'function'}]), _reply(function_call={'name': 'tool'}),
    _reply(content=json.dumps({**RESULT, 'summary': KEY})),
])
def test_rejects_bad_tool_or_credential_response(monkeypatch, body):
    def reply(*args):
        return body if isinstance(body, bytes) else json.dumps(body).encode()

    monkeypatch.setattr(chat, 'read_response', reply)
    with pytest.raises(AnalysisError, match='^invalid_response$'):
        chat.CoordinatorChatApiProvider('doubao_api', KEY).analyze(REQUEST, cancel=Event())


def test_closure_and_cancellation_ignore_late_response(monkeypatch):
    client = chat.CoordinatorChatApiProvider('glm_api', KEY)
    cancel = Event()

    def fake_http(outbound, timeout, cancelled):
        assert not cancelled.is_set()
        cancel.set()
        return json.dumps(_reply()).encode()

    monkeypatch.setattr(chat, 'read_response', fake_http)
    with pytest.raises(AnalysisError, match='^cancelled$'):
        client.analyze(REQUEST, cancel=cancel)
    with pytest.raises(AnalysisError, match='^cancelled$'):
        client.analyze(REQUEST, cancel=cancel)
    client.close()
    with pytest.raises(AnalysisError, match='^provider_closed$'):
        client.analyze(REQUEST, cancel=Event())
