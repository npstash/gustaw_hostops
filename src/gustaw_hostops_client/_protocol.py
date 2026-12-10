"""The messages of the protocol: the request lines, the lines of the daemon, and the results of each method."""
from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from gustaw_hostops_client.errors import ProtocolError, rpc_error
from gustaw_hostops_client.values import (DockerObject, JobResult, JsonValue, PackageJobResult, RunSpec, StreamData,
                                          StreamName)

LINE_MAX = 64 * 1024 * 1024     # bytes: the largest line of the daemon, e.g. containers.list of a large host
STREAM_DATA = "stream.data"
STREAMS: tuple[StreamName, ...] = ("stdout", "stderr", "event")
REQUEST_ID = 1                  # each call has its own connection: one request on each connection
RUN_TIMEOUT_DEFAULT = 900       # s: the timeout of containers.run in the daemon when the request gives none


@dataclass(frozen=True)
class Response:
    """The result of a response without error."""

    result: JsonValue


Message = StreamData | Response


def request_line(method: str, params: Mapping[str, JsonValue]) -> bytes:
    request = {"jsonrpc": "2.0", "id": REQUEST_ID, "method": method, "params": dict(params)}
    return json.dumps(request, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"


def _stream_data(method: str, params: object) -> StreamData:
    if not isinstance(params, dict):
        raise ProtocolError(method, "a notification stream.data has no params object")
    stream, data = params.get("stream"), params.get("data")
    name = next((s for s in STREAMS if s == stream), None)
    if name is None or not isinstance(data, str):
        raise ProtocolError(method, "a notification stream.data has no valid stream and data")
    try:
        return StreamData(name, base64.b64decode(data, validate=True))
    except binascii.Error:
        raise ProtocolError(method, "the data of a notification stream.data is not base64") from None


def decode_line(line: bytes, method: str) -> Message:
    """The message of one complete line. Raise the RpcError of an error response, or ProtocolError."""
    if not line.endswith(b"\n"):
        raise ProtocolError(method, "the line of the daemon is not complete")
    try:
        value: object = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        raise ProtocolError(method, "the line of the daemon is not JSON") from None
    if not isinstance(value, dict) or value.get("jsonrpc") != "2.0":
        raise ProtocolError(method, "the line of the daemon is not a JSON-RPC 2.0 object")
    if "id" not in value:
        if value.get("method") != STREAM_DATA:
            raise ProtocolError(method, "the daemon sent an unknown notification")
        return _stream_data(method, value.get("params"))
    error = value.get("error")
    if error is not None:
        if not isinstance(error, dict) or not isinstance(error.get("code"), int):
            raise ProtocolError(method, "the error of the daemon has no code")
        message = error.get("message")
        raise rpc_error(method, int(error["code"]), message if isinstance(message, str) else "")
    if value.get("id") != REQUEST_ID or "result" not in value:
        raise ProtocolError(method, "the response of the daemon has another id or no result")
    return Response(json_value(value["result"]))


def json_value(value: object) -> JsonValue:
    """A JSON value of the result of json.loads."""
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_value(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError(f"{type(value).__name__} is not a JSON value")


# -- parameters -------------------------------------------------------------------------------------

def run_params(spec: RunSpec) -> dict[str, JsonValue]:
    params: dict[str, JsonValue] = {"image": spec.image}
    if spec.user is not None:
        params["user"] = spec.user
    if spec.network is not None:
        params["network"] = spec.network
    if spec.env:
        params["env"] = dict(spec.env)
    if spec.tmpfs:
        params["tmpfs"] = list(spec.tmpfs)
    if spec.mounts:
        params["mounts"] = [{"source": m.source, "target": m.target, "mode": m.mode} for m in spec.mounts]
    if spec.args:
        params["args"] = list(spec.args)
    if spec.timeout_s is not None:
        params["timeout_s"] = spec.timeout_s
    return params


def compose_params(project: str, services: Sequence[str]) -> dict[str, JsonValue]:
    params: dict[str, JsonValue] = {"project": project}
    if services:
        params["services"] = list(services)
    return params


# -- results ----------------------------------------------------------------------------------------

def objects(method: str, result: JsonValue) -> list[DockerObject]:
    if not isinstance(result, list) or not all(isinstance(item, Mapping) for item in result):
        raise ProtocolError(method, "the result is not a list of objects")
    return [item for item in result if isinstance(item, Mapping)]


def empty(method: str, result: JsonValue) -> None:
    if not isinstance(result, Mapping):
        raise ProtocolError(method, "the result is not an object")


def file_data(method: str, result: JsonValue) -> bytes:
    data = result.get("data") if isinstance(result, Mapping) else None
    if not isinstance(data, str):
        raise ProtocolError(method, "the result has no data")
    try:
        return base64.b64decode(data, validate=True)
    except binascii.Error:
        raise ProtocolError(method, "the data of the result is not base64") from None


def exit_code(method: str, result: JsonValue) -> int:
    code = result.get("exit_code") if isinstance(result, Mapping) else None
    if not isinstance(code, int) or isinstance(code, bool):
        raise ProtocolError(method, "the result has no exit_code")
    return code


def job(method: str, result: JsonValue) -> JobResult:
    output = result.get("output") if isinstance(result, Mapping) else None
    if not isinstance(output, str):
        raise ProtocolError(method, "the result has no output")
    return JobResult(exit_code(method, result), output)


def package_job(method: str, result: JsonValue) -> PackageJobResult:
    base = job(method, result)
    reboot = result.get("reboot_required") if isinstance(result, Mapping) else None
    if not isinstance(reboot, bool):
        raise ProtocolError(method, "the result has no reboot_required")
    return PackageJobResult(base.exit_code, base.output, reboot)


def event(method: str, part: StreamData) -> DockerObject | None:
    """The Docker event of a notification, or None for a notification that is not an event."""
    if part.stream != "event":
        return None
    try:
        value = json_value(json.loads(part.data))
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        raise ProtocolError(method, "an event is not JSON") from None
    if not isinstance(value, Mapping):
        raise ProtocolError(method, "an event is not an object")
    return value
