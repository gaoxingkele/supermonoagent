import json
import ssl
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread, Timer
from urllib.parse import urlsplit

import pytest

from supermonoagent import gemini_api
from supermonoagent.assistant_provider import AnalysisError
from supermonoagent.coordinator_http import MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, MAX_RESULT_BYTES
from supermonoagent.gemini_api import GeminiApiProvider


KEY = "synthetic-fixture-key"
MODEL = "gemini-synthetic"
REQUEST = {
    "scope_revision": 2,
    "evidence": [{
        "evidence_id": "example-evidence", "session_id": "example-session",
        "window_id": "example-window", "status": "ready", "revision": 1,
        "provider": "codex", "source_type": "managed_event",
        "output_reference": "/private-fixture", "contents": "fixture terminal output",
    }],
    "question": "Summarize the status",
    "kind": "question",
    "actor": "fixture-owner",
}
RESULT = {
    "schema_version": 1, "scope_revision": 2, "summary": "A fixture session is ready.",
    "items": [{"session_id": "example-session", "evidence_status": "observed",
               "conclusion": "Ready", "evidence_refs": ["example-evidence"],
               "limitations": [], "suggestion": "Review the metadata."}],
    "limitations": ["Metadata only"],
}


def _response(*, parts=None, reason="STOP", **candidate_fields):
    return {"candidates": [{
        "finishReason": reason,
        "content": {"role": "model", "parts": [{"text": json.dumps(RESULT)}] if parts is None else parts},
        **candidate_fields,
    }]}


@contextmanager
def _https_server(body=None, *, status=200, headers=None, trickle=""):
    received = []
    payload = _response() if body is None else body
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            try:
                if trickle == "header":
                    response_headers = f"HTTP/1.1 200 OK\r\nContent-Length: {len(raw)}\r\n\r\n".encode()
                    self._trickle(response_headers)
                else:
                    self.send_response(status)
                    for name, value in (headers or {}).items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                if trickle == "body":
                    self._trickle(raw)
                else:
                    self.wfile.write(raw)
            except OSError:
                pass

        def _trickle(self, data):
            for byte in data:
                self.wfile.write(bytes((byte,)))
                self.wfile.flush()
                time.sleep(0.02)

        def log_message(self, *args):
            pass

    fixtures = Path(__file__).parent / "fixtures"
    certificate = fixtures / "tls-loopback-cert.pem"
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate, fixtures / "tls-loopback-key.pem")
    trusted_context = ssl.create_default_context(cafile=str(certificate))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_port}/v1beta/models", received, trusted_context
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _use_server(monkeypatch, server):
    url, received, context = server
    monkeypatch.setattr(gemini_api, "_API_ROOT", url)
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    return received


def test_official_endpoint_and_model_are_fixed(monkeypatch):
    requests = []

    def synthetic(request, timeout, cancel):
        requests.append(request)
        return json.dumps(_response()).encode()

    monkeypatch.setattr(gemini_api, "read_response", synthetic)
    provider = GeminiApiProvider(MODEL, KEY)
    assert provider.analyze({**REQUEST, "model": "other", "endpoint": "https://example.invalid"},
                            cancel=Event()) == RESULT
    assert provider.capabilities() == {
        "provider": "gemini_api", "model": MODEL, "structured_output": True, "tools": False,
    }
    assert len(requests) == 1
    url = urlsplit(requests[0].full_url)
    assert url.scheme == "https"
    assert url.netloc == "generativelanguage.googleapis.com"
    assert url.path == f"/v1beta/models/{MODEL}:generateContent"
    assert url.query == ""


def test_verified_https_native_payload_omits_tools_secrets_and_private_evidence(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "unrelated-environment-key")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    raw_result = json.dumps(RESULT)
    body = _response(parts=[
        {"thought": True, "text": "not part of the result"},
        {"text": raw_result[:31]}, {"text": raw_result[31:], "thoughtSignature": "opaque"},
    ])
    with _https_server(body) as server:
        received = _use_server(monkeypatch, server)
        assert GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event()) == RESULT
    [(path, headers, raw)] = received
    assert path == f"/v1beta/models/{MODEL}:generateContent"
    assert headers["X-Goog-Api-Key"] == KEY
    assert headers["Authorization"] is None and headers["Cookie"] is None
    for secret in (KEY, "unrelated-environment-key", "/private-fixture",
                   "fixture terminal output", "fixture-owner"):
        assert secret.encode() not in raw
    payload = json.loads(raw)
    assert set(payload) == {"systemInstruction", "contents", "generationConfig"}
    assert payload["generationConfig"]["responseMimeType"] == "application/json"
    schema = payload["generationConfig"]["responseJsonSchema"]
    assert set(schema["required"]) == set(RESULT)
    assert schema["additionalProperties"] is False
    assert schema["properties"]["scope_revision"]["enum"] == [REQUEST["scope_revision"]]
    message = payload["contents"][0]
    assert message["role"] == "user"
    sent = json.loads(message["parts"][0]["text"])
    assert sent == {key: value for key, value in REQUEST.items() if key != "actor"} | {
        "evidence": [{key: value for key, value in REQUEST["evidence"][0].items()
                      if key not in {"output_reference", "contents"}}],
    }


def test_untrusted_tls_never_sends_credentials(monkeypatch):
    with _https_server() as server:
        url, received, _ = server
        monkeypatch.setattr(gemini_api, "_API_ROOT", url)
        monkeypatch.setattr(ssl, "create_default_context",
                            lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        with pytest.raises(AnalysisError, match="^provider_unavailable$"):
            GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert received == []


@pytest.mark.parametrize("status", [302, 307, 308])
def test_redirect_does_not_forward_credential_or_evidence(monkeypatch, status):
    with _https_server() as target, _https_server(
        b"fixture-secret", status=status, headers={"Location": target[0]},
    ) as source:
        received = _use_server(monkeypatch, source)
        with pytest.raises(AnalysisError, match="^provider_rejected$"):
            GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert len(received) == 1
        assert target[1] == []


@pytest.mark.parametrize(("status", "code"), [
    (400, "provider_rejected"), (401, "unauthorized"), (403, "unauthorized"),
    (408, "timeout"), (429, "rate_limited"), (500, "provider_unavailable"), (504, "timeout"),
])
def test_http_error_is_sanitized_and_never_retried(monkeypatch, status, code):
    with _https_server(f"private server data {KEY}".encode(), status=status) as server:
        received = _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError) as caught:
            GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
        assert str(caught.value) == caught.value.code == code
        assert caught.value.__suppress_context__
        assert len(received) == 1


@pytest.mark.parametrize("trickle", ["header", "body"])
def test_slow_response_cannot_extend_deadline(monkeypatch, trickle):
    with _https_server(trickle=trickle) as server:
        received = _use_server(monkeypatch, server)
        start = time.monotonic()
        with pytest.raises(AnalysisError, match="^timeout$"):
            GeminiApiProvider(MODEL, KEY, timeout=0.16).analyze(REQUEST, cancel=Event())
        assert received
        assert 0.09 <= time.monotonic() - start < 0.8


def test_cancel_during_body_stops_local_wait(monkeypatch):
    with _https_server(trickle="body") as server:
        received = _use_server(monkeypatch, server)
        cancelled = Event()
        timer = Timer(0.12, cancelled.set)
        timer.start()
        start = time.monotonic()
        try:
            with pytest.raises(AnalysisError, match="^cancelled$"):
                GeminiApiProvider(MODEL, KEY, timeout=2).analyze(REQUEST, cancel=cancelled)
        finally:
            timer.cancel()
            timer.join()
        assert received
        assert time.monotonic() - start < 0.8


def test_cancellation_close_and_invalid_inputs_send_nothing(monkeypatch):
    with _https_server() as server:
        received = _use_server(monkeypatch, server)
        cancelled = Event()
        cancelled.set()
        provider = GeminiApiProvider(MODEL, KEY)
        with pytest.raises(AnalysisError, match="^cancelled$"):
            provider.analyze(REQUEST, cancel=cancelled)
        with pytest.raises(AnalysisError, match="^invalid_input$"):
            provider.analyze({**REQUEST, "question": KEY}, cancel=Event())
        with pytest.raises(AnalysisError, match="^invalid_input$"):
            provider.analyze({**REQUEST, "evidence": ["invalid"]}, cancel=Event())
        with pytest.raises(AnalysisError, match="^request_too_large$"):
            provider.analyze({**REQUEST, "question": "x" * MAX_REQUEST_BYTES}, cancel=Event())
        provider.close()
        provider.close()
        with pytest.raises(AnalysisError, match="^provider_closed$"):
            provider.analyze(REQUEST, cancel=Event())
        assert received == []


@pytest.mark.parametrize(("model", "key", "timeout"), [
    ("gemini-a/evil", KEY, 30), ("gemini-", KEY, 30), ("gemini-a%2Fevil", KEY, 30),
    (MODEL, "", 30), (MODEL, "invalid\r\nkey", 30), (MODEL, KEY, 0),
    (MODEL, KEY, True), (MODEL, KEY, float("inf")), (MODEL, KEY, float("nan")),
])
def test_invalid_configuration_is_rejected(model, key, timeout):
    with pytest.raises(AnalysisError, match="^invalid_config$"):
        GeminiApiProvider(model, key, timeout)


@pytest.mark.parametrize("body", [
    b"not json", {"candidates": []}, b'{"candidates":[],"candidates":[]}',
    _response(reason="MAX_TOKENS"), _response(reason="UNEXPECTED_TOOL_CALL"),
    _response(parts=[{"text": "{}", "functionCall": {"name": "shell"}}]),
    _response(parts=[{"text": "{}", "executableCode": {"code": "do something"}}]),
    _response(parts=[{"text": "{}"}], groundingMetadata={"webSearchQueries": ["extra access"]}),
    _response(parts=[{"text": "[]"}]), _response(parts=[{"text": '{"x":NaN}'}]),
    _response(parts=[{"text": '{"a":0,"a":1}'}]),
    _response(parts=[{"text": json.dumps({"summary": KEY})}]),
    _response(parts=[{"text": '{"summary":"\\u0073ynthetic-fixture-key"}'}]),
])
def test_rejects_invalid_or_tool_enabled_response(monkeypatch, body):
    with _https_server(body) as server:
        _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError, match="^invalid_response$"):
            GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())


@pytest.mark.parametrize("body", [
    b"x" * (MAX_RESPONSE_BYTES + 1),
    _response(parts=[{"text": "x" * (MAX_RESULT_BYTES + 1)}]),
], ids=["http-body", "structured-result"])
def test_response_and_result_bytes_are_bounded(monkeypatch, body):
    with _https_server(body) as server:
        _use_server(monkeypatch, server)
        with pytest.raises(AnalysisError, match="^response_too_large$"):
            GeminiApiProvider(MODEL, KEY).analyze(REQUEST, cancel=Event())
