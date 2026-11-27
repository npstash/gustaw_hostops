"""Requests and responses: one JSON object on each line (DESIGN 8.2)."""
from __future__ import annotations

import json
from base64 import b64encode
from collections.abc import Mapping

JsonObject = dict[str, object]

NOT_GRANTED = "not-granted"
INVALID_REQUEST = "invalid-request"
FAILED = "failed"


class RequestError(Exception):
    """A request that gets an error response. `detail` goes only into the audit line, never to the caller."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class Refused(RequestError):
    """A refusal. Each refusal gives the same error to the caller: not-granted."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(NOT_GRANTED, detail)


class InvalidRequest(RequestError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(INVALID_REQUEST, detail)


class Failed(RequestError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(FAILED, detail)


def encode(message: Mapping[str, object]) -> bytes:
    """One line. json.dumps escapes each control character, thus the line has no other line break."""
    return json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"


def ok(result: object) -> JsonObject:
    return {"ok": True, "result": result}


def error(code: str) -> JsonObject:
    return {"ok": False, "error": code}


def frame(stream: str, data: bytes) -> JsonObject:
    return {"stream": stream, "data": b64encode(data).decode()}


def decode(line: bytes) -> JsonObject:
    """The request object of a line, or InvalidRequest."""
    try:
        value = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):    # RecursionError: too deeply nested
        raise InvalidRequest("the line is not JSON") from None
    if not isinstance(value, dict) or not isinstance(value.get("op"), str):
        raise InvalidRequest("the request is not an object with a text op")
    return {str(k): v for k, v in value.items()}


def only_fields(request: Mapping[str, object], allowed: set[str]) -> None:
    unknown = sorted(set(request) - allowed - {"op"})
    if unknown:
        raise InvalidRequest(f"unknown fields: {', '.join(unknown)}")


def text(request: Mapping[str, object], key: str) -> str:
    value = request.get(key)
    if not isinstance(value, str) or not value:
        raise InvalidRequest(f"{key} must be a text that is not empty")
    return value


def optional_text(request: Mapping[str, object], key: str) -> str | None:
    if request.get(key) is None:
        return None
    return text(request, key)


def text_list(request: Mapping[str, object], key: str, required: bool = True) -> list[str]:
    value = request.get(key)
    if value is None and not required:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise InvalidRequest(f"{key} must be a list of texts")
    return [str(v) for v in value]


def text_map(request: Mapping[str, object], key: str) -> dict[str, str]:
    value = request.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise InvalidRequest(f"{key} must be an object of texts")
    return {str(k): str(v) for k, v in value.items()}


def safe_op(request: Mapping[str, object] | None) -> str:
    """The op of a request for the audit line: a short text."""
    op = request.get("op") if request is not None else None
    return op[:64] if isinstance(op, str) else "?"
