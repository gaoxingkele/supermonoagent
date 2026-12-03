"""Read-only cockpit analysis via the official DeepSeek Responses API."""
from __future__ import annotations

import json
from threading import Event
from urllib.request import Request

from .assistant_provider import AnalysisError
from .coordinator_contract import validate_result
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


DEEPSEEK_MODELS = frozenset({"deepseek-flash", "deepseek-v4-pro"})
_API_URL = "https://api.deepseek.com/responses"


def _parse_response(raw: bytes, model: str, api_key: str) -> dict:
    try:
        response = strict_json(raw)
        if (response["object"] != "response" or response["status"] != "completed"
                or response["model"] != model or response.get("error") is not None
                or response.get("incomplete_details") is not None or response.get("tools")
                or (response.get("usage") or {}).get("server_tool_use")):
            raise ValueError
        output = response["output"]
        if not isinstance(output, list) or len(output) != 1:
            raise ValueError
        message = output[0]
        if (message["type"] != "message" or message["role"] != "assistant"
                or message.get("status", "completed") != "completed"
                or message.get("phase") not in (None, "final_answer")):
            raise ValueError
        parts = message["content"]
        if not isinstance(parts, list) or not parts:
            raise ValueError
        fragments = []
        for part in parts:
            if (not isinstance(part, dict) or set(part) - {"type", "text", "annotations", "logprobs"}
                    or part["type"] != "output_text" or not isinstance(part["text"], str)
                    or part.get("annotations")):
                raise ValueError
            fragments.append(part["text"])
    except (AttributeError, KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise AnalysisError("invalid_response") from None
    return parse_analysis_text("".join(fragments), api_key)


class DeepSeekApiProvider:
    """Use an explicit process-local key for a fixed, tool-free HTTPS API.

    Cancellation stops local work at network read boundaries. A request already
    sent to DeepSeek can still be processed remotely.
    """

    def __init__(self, model: str, api_key: str, timeout: float = 30):
        if (not isinstance(model, str) or model not in DEEPSEEK_MODELS
                or not isinstance(api_key, str) or not API_KEY_PATTERN.fullmatch(api_key)
                or api_key in model or type(timeout) not in (int, float)
                or not 0 < timeout <= 90):
            raise AnalysisError("invalid_config")
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._closed = Event()

    def capabilities(self) -> dict:
        return {"provider": "deepseek_api", "model": self._model,
                "structured_output": True, "tools": False}

    def analyze(self, request: dict, *, cancel: Event) -> dict:
        api_key = self._api_key
        if self._closed.is_set():
            raise AnalysisError("provider_closed")
        if cancel.is_set():
            raise AnalysisError("cancelled")
        model_input = input_json(request, api_key)
        instructions = SYSTEM_INSTRUCTION
        if request["kind"] == "question" and not request["evidence"]:
            instructions += (
                ' Answer in "summary" using the question and its quoted excerpts. '
                'Keep "items" and "limitations" empty and do not invent session IDs.'
            )
        payload = {
            "model": self._model,
            "instructions": instructions,
            "input": model_input,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "reasoning": {"effort": "none"},
            "stream": False,
            "tools": [],
            "tool_choice": "none",
            "text": {"format": {
                "type": "json_schema",
                "name": "coordinator_analysis",
                "schema": output_schema(request["scope_revision"]),
                "strict": True,
            }},
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_REQUEST_BYTES:
            raise AnalysisError("request_too_large")
        outbound = Request(_API_URL, data=raw, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Authorization": "Bearer " + api_key,
        })
        cancelled = RequestCancellation(cancel, self._closed)
        result = _parse_response(read_response(outbound, self._timeout, cancelled),
                                 self._model, api_key)
        if cancelled.is_set():
            raise AnalysisError("cancelled")
        return validate_result(result, json.loads(model_input))

    def close(self) -> None:
        self._closed.set()
        self._api_key = ""
