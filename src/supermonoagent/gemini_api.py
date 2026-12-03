"""Read-only structured analysis via the official Gemini generateContent API."""
from __future__ import annotations

import json
import re
from threading import Event
from urllib.request import Request

from .assistant_provider import AnalysisError
from .coordinator_http import (
    API_KEY_PATTERN,
    MAX_OUTPUT_TOKENS,
    MAX_REQUEST_BYTES,
    SYSTEM_INSTRUCTION,
    RequestCancellation,
    input_json,
    output_schema,
    parse_analysis_text,
    read_response,
    strict_json,
)


_API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
_MODEL_NAME = re.compile(r"gemini-[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


def _parse_result(raw: bytes, api_key: str) -> dict:
    try:
        candidates = strict_json(raw)["candidates"]
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise ValueError
        candidate = candidates[0]
        if (candidate["finishReason"] != "STOP" or candidate.get("groundingMetadata")
                or candidate.get("urlContextMetadata")):
            raise ValueError
        content = candidate["content"]
        parts = content["parts"]
        if content["role"] != "model" or not isinstance(parts, list) or not parts:
            raise ValueError
        fragments = []
        for part in parts:
            if (not isinstance(part, dict) or set(part) - {"text", "thought", "thoughtSignature"}
                    or not isinstance(part.get("text"), str)
                    or type(part.get("thought", False)) is not bool):
                raise ValueError
            if not part.get("thought", False):
                fragments.append(part["text"])
    except (AttributeError, KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise AnalysisError("invalid_response") from None
    return parse_analysis_text("".join(fragments), api_key)


class GeminiApiProvider:
    """Use an explicit process-local key and no account, tool, or proxy discovery.

    Cancellation is local and checked before opening and between socket reads.
    System DNS lookup and multi-address connection setup may outlive the read deadline.
    """

    def __init__(self, model: str, api_key: str, timeout: float = 30):
        if (not isinstance(model, str) or not _MODEL_NAME.fullmatch(model)
                or not isinstance(api_key, str) or not API_KEY_PATTERN.fullmatch(api_key)
                or api_key in model
                or type(timeout) not in (int, float) or not 0 < timeout <= 90):
            raise AnalysisError("invalid_config")
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._closed = Event()

    def capabilities(self) -> dict:
        return {"provider": "gemini_api", "model": self._model,
                "structured_output": True, "tools": False}

    def analyze(self, request: dict, *, cancel: Event) -> dict:
        api_key = self._api_key
        if self._closed.is_set():
            raise AnalysisError("provider_closed")
        if cancel.is_set():
            raise AnalysisError("cancelled")
        model_input = input_json(request, api_key)
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
            "contents": [{"role": "user", "parts": [{"text": model_input}]}],
            "generationConfig": {
                "candidateCount": 1,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                "responseMimeType": "application/json",
                "responseJsonSchema": output_schema(request["scope_revision"]),
            },
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_REQUEST_BYTES:
            raise AnalysisError("request_too_large")
        outbound = Request(f"{_API_ROOT}/{self._model}:generateContent", data=raw, method="POST",
                           headers={"Content-Type": "application/json", "Accept": "application/json",
                                    "X-Goog-Api-Key": api_key})
        cancelled = RequestCancellation(cancel, self._closed)
        result = _parse_result(read_response(outbound, self._timeout, cancelled), api_key)
        if cancelled.is_set():
            raise AnalysisError("cancelled")
        return result

    def close(self) -> None:
        self._closed.set()
        self._api_key = ""
