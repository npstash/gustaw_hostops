"""The blocking client on the Unix socket of the daemon. Each call has its own connection."""
from __future__ import annotations

import socket
import time
from collections.abc import Iterator, Mapping, Sequence
from typing import BinaryIO

from gustaw_hostops_client import _protocol as protocol
from gustaw_hostops_client.errors import ProtocolError, TransportError
from gustaw_hostops_client.interfaces import EventStream, HostOps, OutputStream
from gustaw_hostops_client.values import (ContainerAction, DockerObject, JobResult, JsonValue, PackageJobResult,
                                          RunSpec, StreamData, Timeouts)


class _Connection:
    """One connection with one request. read() gives the next message, or None at the end of the connection."""

    def __init__(self, path: str, method: str, params: Mapping[str, JsonValue], timeouts: Timeouts,
                 line_max: int) -> None:
        self.method = method
        self._line_max = line_max
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._sock.settimeout(timeouts.connect_s)
            self._sock.connect(path)
            self._sock.sendall(protocol.request_line(method, params))
        except OSError as exc:
            self._sock.close()
            raise TransportError(method, f"the daemon at {path} is not reachable: {exc}") from None
        self._lines: BinaryIO = self._sock.makefile("rb")

    def read(self, timeout_s: float | None) -> protocol.Message | None:
        try:
            self._sock.settimeout(timeout_s)
            line = self._lines.readline(self._line_max + 1)
        except TimeoutError:
            raise TransportError(self.method, "no answer of the daemon in the time limit") from None
        except OSError as exc:
            raise TransportError(self.method, f"the connection failed: {exc}") from None
        if not line:
            return None
        if len(line) > self._line_max:
            raise ProtocolError(self.method, "the line of the daemon is too long")
        return protocol.decode_line(line, self.method)

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._lines.close()
        self._sock.close()


class _Deadline:
    def __init__(self, timeout_s: float | None) -> None:
        self._end = None if timeout_s is None else time.monotonic() + timeout_s

    def remaining(self, method: str) -> float | None:
        if self._end is None:
            return None
        left = self._end - time.monotonic()
        if left <= 0:
            raise TransportError(method, "no end of the stream in the time limit")
        return left


class _Stream:
    """The messages of a stream method: the notifications, then the response or the end of the connection."""

    def __init__(self, open_connection: _Opener, timeout_s: float | None) -> None:
        self._open = open_connection
        self._timeout_s = timeout_s
        self._conn: _Connection | None = None
        self._deadline = _Deadline(timeout_s)
        self.response: protocol.Response | None = None
        self.ended = False

    def connect(self) -> _Connection:
        if self._conn is None:
            self._conn = self._open()
            self._deadline = _Deadline(self._timeout_s)
        return self._conn

    def parts(self) -> Iterator[StreamData]:
        conn = self.connect()
        while not self.ended:
            message = conn.read(self._deadline.remaining(conn.method))
            if message is None or isinstance(message, protocol.Response):
                self.response = message
                self.ended = True
                return
            yield message

    def close(self) -> None:
        self.ended = True
        if self._conn is not None:
            self._conn.close()


class _Opener:
    def __init__(self, path: str, method: str, params: Mapping[str, JsonValue], timeouts: Timeouts,
                 line_max: int) -> None:
        self._args = (path, method, params, timeouts, line_max)

    def __call__(self) -> _Connection:
        return _Connection(*self._args)


class _EventStream(EventStream):
    def __init__(self, stream: _Stream, method: str) -> None:
        self._stream = stream
        self._method = method

    def __enter__(self) -> EventStream:
        self._stream.connect()
        return self

    def __iter__(self) -> Iterator[DockerObject]:
        for part in self._stream.parts():
            found = protocol.event(self._method, part)
            if found is not None:
                yield found

    def close(self) -> None:
        self._stream.close()


class _OutputStream(OutputStream):
    def __init__(self, stream: _Stream, method: str) -> None:
        self._stream = stream
        self._method = method

    def __enter__(self) -> OutputStream:
        self._stream.connect()
        return self

    def __iter__(self) -> Iterator[StreamData]:
        for part in self._stream.parts():
            if part.stream != "event":
                yield part

    def exit_code(self) -> int:
        for _ in self._stream.parts():
            pass
        if self._stream.response is None:
            raise TransportError(self._method, "the daemon closed the connection before the result")
        return protocol.exit_code(self._method, self._stream.response.result)

    def close(self) -> None:
        self._stream.close()


class SocketHostOps(HostOps):
    def __init__(self, socket_path: str, timeouts: Timeouts, line_max: int = protocol.LINE_MAX) -> None:
        self._path = socket_path
        self._timeouts = timeouts
        self._line_max = line_max

    def _opener(self, method: str, params: Mapping[str, JsonValue]) -> _Opener:
        return _Opener(self._path, method, params, self._timeouts, self._line_max)

    def _call(self, method: str, params: Mapping[str, JsonValue], timeout_s: float) -> JsonValue:
        conn = self._opener(method, params)()
        try:
            message = conn.read(timeout_s)
        finally:
            conn.close()
        if message is None:
            raise TransportError(method, "the daemon closed the connection before the result")
        if not isinstance(message, protocol.Response):
            raise ProtocolError(method, "the daemon sent a notification to a request method")
        return message.result

    def containers_list(self) -> list[DockerObject]:
        method = "containers.list"
        return protocol.objects(method, self._call(method, {}, self._timeouts.request_s))

    def images_list(self) -> list[DockerObject]:
        method = "images.list"
        return protocol.objects(method, self._call(method, {}, self._timeouts.request_s))

    def containers_watch(self, container: str) -> EventStream:
        method = "containers.watch"
        return _EventStream(_Stream(self._opener(method, {"containers": [container]}), None), method)

    def containers_control(self, container: str, action: ContainerAction) -> None:
        method = "containers.control"
        protocol.empty(method, self._call(method, {"container": container, "action": action},
                                          self._timeouts.request_s))

    def containers_run(self, spec: RunSpec) -> OutputStream:
        method = "containers.run"
        timeout_s = (spec.timeout_s or protocol.RUN_TIMEOUT_DEFAULT) + self._timeouts.run_margin_s
        return _OutputStream(_Stream(self._opener(method, protocol.run_params(spec)), timeout_s), method)

    def containers_read_file(self, container: str, path: str) -> bytes:
        method = "containers.read_file"
        return protocol.file_data(method, self._call(method, {"container": container, "path": path},
                                                     self._timeouts.request_s))

    def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult:
        method = "compose.update_services"
        return protocol.job(method, self._call(method, protocol.compose_params(project, services),
                                               self._timeouts.job_s))

    def deploy_run_script(self, folder: str) -> JobResult:
        method = "deploy.run_script"
        return protocol.job(method, self._call(method, {"folder": folder}, self._timeouts.job_s))

    def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult:
        method = "packages.upgrade"
        return protocol.package_job(method, self._call(method, {"packages": list(packages)}, self._timeouts.job_s))

    def packages_autoremove(self) -> PackageJobResult:
        method = "packages.autoremove"
        return protocol.package_job(method, self._call(method, {}, self._timeouts.job_s))
