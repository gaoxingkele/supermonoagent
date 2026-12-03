import json
import ssl
import time
from threading import Event, Timer
from urllib.parse import urlsplit

import pytest

from supermonoagent import deepseek_api
from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.coordinator_http import MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, MAX_RESULT_BYTES
from supermonoagent.deepseek_api import DEEPSEEK_MODELS, DeepSeekApiProvider

from test_gemini_api import _https_server


KEY = "synthetic-deepseek-key"
MODEL = "deepseek-flash"
REQUEST = {
    "scope_revision": 264854719712108,
    "kind": "question",
    "question": "Summarize the fixture status",
    "evidence": [{
        "evidence_id": "test-source", "session_id": "test-session",
        "window_id": "test-window", "source_type": "managed_event",
        "status": "ready", "provider": "codex", "revision": 1,
        "output_reference": "/private-fixture", "contents": "fixture terminal output",
    }],
    "actor": "fixture-owner",
}
RESULT = {
    "schema_version": 1,
    "scope_revision": REQUEST["scope_revision"],
    "summary": "The fixture is ready.",
    "items": [{
        "session_id": "test-session", "evidence_status": "observed",
        "conclusion": "Ready", "evidence_refs": ["test-source"],
        "limitations": [], "suggestion": "Review the metadata.",
    }],
    "limitations": ["This used metadata only."],
}


def _response(*, result=RESULT, parts=None, message_fields=None, **fields):
    if parts is None:
        parts = [{"type": "output_text", "text": json.dumps(result),
                  "annotations": [], "logprobs": []}]
    return {
        "object": "response", "status": "completed", "model": MODEL,
        "error": None, "incomplete_details": None, "tools": [], "tool_choice": "none",
        "output": [{
            "type": "message", "role": "assistant", "status": "completed",
            "phase": "final_answer", "content": parts, **(message_fields or {}),
        }],
        "usage": {"input_tokens": 412, "output_tokens": 95},
        **fields,
    }


def _use_server(monkeypatch, server, *, trusted=True):
    origin, received, trust = server
    address = urlsplit(origin)
    url = f"{address.scheme}://{address.netloc}/responses"
    context = trust if trusted else ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    monkeypatch.setattr(deepseek_api, "_API_URL", url)
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    return received


def test_fixed_official_url_and_models(monkeypatch):
    outbound_requests = []

    def synthetic(request, timeout, cancel):
        outbound_requests.append(request)
        body = _response(model=json.loads(request.data)["model"])
        return json.dumps(body).encode("utf-8")

    monkeypatch.setattr(deepseek_api, "read_response", synthetic)
    assert DEEPSEEK_MODELS == {"deepseek-flash", "deepseek-v4-pro"}
    for model in sorted(DEEPSEEK_MODELS):
        provider = DeepSeekApiProvider(model, KEY)
        result = provider.analyze({**REQUEST, "endpoint": "https://fixture.invalid",
                                   "model": "unknown"}, cancel=Event())
        assert result == RESULT
        assert provider.capabilities() == {
            "provider": "deepseek_api", "model": model, "structured_output": True, "tools": False,
        }
    assert len(outbound_requests) == 2
    for request in outbound_requests:
        assert request.full_url == "https://api.deepseek.com/responses"
        assert request.get_method() == "POST"


def test_tls_strict_schema_no_tools_and_private_metadata_stays_local(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unrelated-environment-key")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    text = json.dumps(RESULT)
    body = _response(parts=[{"type": "output_text", "text": fragment}
                            for fragment in (text[:11], text[11:])])
    with _https_server(body) as server:
        received = _use_server(monkeypatch, server)
        assert DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event()) == RESULT
    [(path, headers, raw)] = received
    assert path == "/responses"
    assert headers["Authorization"] == "Bearer " + KEY
    assert headers["Cookie"] is None
    for secret in (KEY, "unrelated-environment-key", "/private-fixture",
                   "fixture terminal output", "fixture-owner"):
        assert secret.encode() not in raw
    payload = json.loads(raw)
    assert payload["model"] == MODEL
    assert payload["tools"] == [] and payload["tool_choice"] == "none"
    assert payload["reasoning"] == {"effort": "none"}
    assert payload["stream"] is False
    assert set(payload) == {"model", "instructions", "input", "max_output_tokens", "reasoning",
                            "stream", "tools", "tool_choice", "text"}
    output_format = payload["text"]["format"]
    assert output_format["type"] == "json_schema"
    assert output_format["strict"] is True
    schema = output_format["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(RESULT)
    assert schema["properties"]["scope_revision"]["enum"] == [REQUEST["scope_revision"]]
    model_input = json.loads(payload["input"])
    assert model_input == {key: value for key, value in REQUEST.items() if key != "actor"} | {
        "evidence": [{key: value for key, value in REQUEST["evidence"][0].items()
                      if key not in {"output_reference", "contents"}}],
    }


def test_untrusted_certificate_cannot_receive_the_bearer_key(monkeypatch):
    with _https_server(_response()) as server:
        received = _use_server(monkeypatch, server, trusted=False)
        with pytest.raises(AnalysisError, match="^provider_unavailable$"):
            DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert received == []


def test_redirect_never_forwards_bearer_token_or_metadata(monkeypatch):
    with _https_server(_response()) as target, _https_server(
        b"private provider data", status=307, headers={"Location": target[0]},
    ) as source:
        received = _use_server(monkeypatch, source)
        with pytest.raises(AnalysisError, match="^provider_rejected$"):
            DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert len(received) == 1
        assert target[1] == []


@pytest.mark.parametrize(("status", "code"), [
    (401, "unauthorized"), (402, "provider_rejected"), (429, "rate_limited"),
    (500, "provider_unavailable"), (504, "timeout"),
])
def test_provider_errors_are_redacted_and_are_never_retried(monkeypatch, status, code):
    with _https_server(f"private provider data {KEY}".encode(), status=status) as server:
        received = _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError) as caught:
            DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert str(caught.value) == caught.value.code == code
        assert caught.value.__suppress_context__
        assert len(received) == 1


@pytest.mark.parametrize("trickle", ["header", "body"])
def test_slow_response_obeys_deadline(monkeypatch, trickle):
    with _https_server(_response(), trickle=trickle) as server:
        received = _use_server(monkeypatch, server)
        start = time.monotonic()
        with pytest.raises(AnalysisError, match="^timeout$"):
            DeepSeekApiProvider(MODEL, KEY, timeout=0.16).analyze(REQUEST, cancel=Event())
        assert received
        assert 0.09 <= time.monotonic() - start < 0.8


def test_close_cancels_in_flight_local_wait(monkeypatch):
    with _https_server(_response(), trickle="body") as server:
        received = _use_server(monkeypatch, server)
        provider = DeepSeekApiProvider(MODEL, KEY, timeout=2)
        timer = Timer(0.12, provider.close)
        timer.start()
        start = time.monotonic()
        try:
            with pytest.raises(AnalysisError, match="^cancelled$"):
                provider.analyze(REQUEST, cancel=Event())
        finally:
            timer.cancel()
            timer.join()
        assert received
        assert time.monotonic() - start < 0.8
        with pytest.raises(AnalysisError, match="^provider_closed$"):
            provider.analyze(REQUEST, cancel=Event())
        assert len(received) == 1


@pytest.mark.parametrize(("model", "key", "timeout"), [
    ("deepseek-chat", KEY, 30), ("deepseek-v4-flash", KEY, 30),
    ("deepseek-v4-pro/invalid", KEY, 30), (MODEL, "bad\r\nkey", 30),
    (MODEL, "", 30), (MODEL, KEY, float("inf")), (MODEL, KEY, True),
])
def test_invalid_configuration(model, key, timeout):
    with pytest.raises(AnalysisError, match="^invalid_config$"):
        DeepSeekApiProvider(model, key, timeout)


def test_cancel_invalid_and_oversized_request_send_nothing(monkeypatch):
    with _https_server(_response()) as server:
        received = _use_server(monkeypatch, server)
        cancelled = Event()
        cancelled.set()
        provider = DeepSeekApiProvider(MODEL, KEY)
        with pytest.raises(AnalysisError, match="^cancelled$"):
            provider.analyze(REQUEST, cancel=cancelled)
        with pytest.raises(AnalysisError, match="^invalid_input$"):
            provider.analyze({**REQUEST, "question": KEY}, cancel=Event())
        with pytest.raises(AnalysisError, match="^request_too_large$"):
            provider.analyze({**REQUEST, "question": "x" * MAX_REQUEST_BYTES},
                             cancel=Event())
        assert received == []


@pytest.mark.parametrize("body", [
    pytest.param(b"not json", id="invalid-json"),
    pytest.param(b'{"output":[],"output":[]}', id="duplicate-envelope-key"),
    pytest.param(_response(status="incomplete"), id="incomplete-response"),
    pytest.param(_response(model="deepseek-v4-pro"), id="different-model"),
    pytest.param(_response(message_fields={"status": "incomplete"}), id="incomplete-message"),
    pytest.param(_response(message_fields={"phase": "commentary"}), id="non-final-message"),
    pytest.param(_response(output=[{"type": "function_call", "name": "run"}]), id="function"),
    pytest.param(_response(output=[{"type": "web_search_call"}]), id="web-tool"),
    pytest.param(_response(usage={"server_tool_use": {"tool_fetch": 1}}), id="server-tool-usage"),
    pytest.param(_response(parts=[{"type": "refusal", "refusal": "test"}]), id="refusal"),
    pytest.param(_response(parts=[{"type": "output_text", "text": json.dumps(RESULT),
                                  "annotations": [{"type": "url_citation"}]}]), id="citation"),
    pytest.param(_response(parts=[{"type": "output_text", "text": '{"x":NaN}'}]), id="nan"),
    pytest.param(_response(parts=[{"type": "output_text", "text": '{"x":1,"x":2}'}]), id="duplicate-result-key"),
    pytest.param(_response(result={**RESULT, "summary": KEY}), id="credential-echo"),
    pytest.param(_response(parts=[{"type": "output_text",
                                  "text": '{"summary":"\\u0073ynthetic-deepseek-key"}'}]), id="escaped-key"),
    pytest.param(_response(result={**RESULT, "scope_revision": 17}), id="wrong-scope"),
    pytest.param(_response(result={
        **RESULT, "items": [{**RESULT["items"][0], "evidence_refs": ["private-fixture"]}],
    }), id="unbacked-citation"),
])
def test_rejects_malformed_unsafe_or_out_of_scope_response(monkeypatch, body):
    with _https_server(body) as server:
        _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError, match="^invalid_response$"):
            DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())


@pytest.mark.parametrize("body", [
    pytest.param(b"x" * (MAX_RESPONSE_BYTES + 1), id="transport-cap"),
    pytest.param(_response(parts=[{"type": "output_text",
                                  "text": "x" * (MAX_RESULT_BYTES + 1)}]), id="result-cap"),
])
def test_response_and_structured_text_size_are_bounded(monkeypatch, body):
    with _https_server(body) as server:
        _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError, match="^response_too_large$"):
            DeepSeekApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
