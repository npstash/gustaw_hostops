"""The asyncio client on the Unix socket of the daemon. Each call has its own connection."""
from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Mapping, Sequence

from gustaw_hostops_client import _protocol as protocol
from gustaw_hostops_client.errors import ProtocolError, TransportError
from gustaw_hostops_client.interfaces import AsyncEventStream, AsyncHostOps, AsyncOutputStream
from gustaw_hostops_client.values import (ContainerAction, DockerObject, JobResult, JsonValue, PackageJobResult,
                                          RunSpec, StreamData, Timeouts)


class _Request:
    """The address and the request of one call."""

    def __init__(self, path: str, method: str, params: Mapping[str, JsonValue], timeouts: Timeouts,
                 line_max: int) -> None:
        self.path = path
        self.method = method
        self.params = params
        self.timeouts = timeouts
        self.line_max = line_max


class _Connection:
    """One connection with one request. read() gives the next message, or None at the end of the connection."""

    def __init__(self, request: _Request, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.method = request.method
        self._reader = reader
        self._writer = writer

    @classmethod
    async def open(cls, request: _Request) -> _Connection:
        method = request.method
        try:
            async with asyncio.timeout(request.timeouts.connect_s):
                reader, writer = await asyncio.open_unix_connection(request.path, limit=request.line_max + 1)
                writer.write(protocol.request_line(method, request.params))
                await writer.drain()
        except TimeoutError:
            raise TransportError(method, f"no connection to the daemon at {request.path} in the time limit") from None
        except OSError as exc:
            raise TransportError(method, f"the daemon at {request.path} is not reachable: {exc}") from None
        return cls(request, reader, writer)

    async def read(self, timeout_s: float | None) -> protocol.Message | None:
        try:
            async with asyncio.timeout(timeout_s):
                line = await self._reader.readline()
        except TimeoutError:
            raise TransportError(self.method, "no answer of the daemon in the time limit") from None
        except ValueError:          # the line is longer than the limit of the reader
            raise ProtocolError(self.method, "the line of the daemon is too long") from None
        except OSError as exc:
            raise TransportError(self.method, f"the connection failed: {exc}") from None
        if not line:
            return None
        return protocol.decode_line(line, self.method)

    async def close(self) -> None:
        self._writer.close()
        try:
            await self._writer.wait_closed()
        except OSError:
            pass


class _Stream:
    """The messages of a stream method: the notifications, then the response or the end of the connection."""

    def __init__(self, request: _Request, timeout_s: float | None) -> None:
        self._request = request
        self._timeout_s = timeout_s
        self._conn: _Connection | None = None
        self._end: float | None = None
        self.response: protocol.Response | None = None
        self.ended = False

    async def connect(self) -> _Connection:
        if self._conn is None:
            self._conn = await _Connection.open(self._request)
            self._end = None if self._timeout_s is None else time.monotonic() + self._timeout_s
        return self._conn

    def _remaining(self) -> float | None:
        if self._end is None:
            return None
        left = self._end - time.monotonic()
        if left <= 0:
            raise TransportError(self._request.method, "no end of the stream in the time limit")
        return left

    async def parts(self) -> AsyncIterator[StreamData]:
        conn = await self.connect()
        while not self.ended:
            message = await conn.read(self._remaining())
            if message is None or isinstance(message, protocol.Response):
                self.response = message
                self.ended = True
                return
            yield message

    async def close(self) -> None:
        self.ended = True
        if self._conn is not None:
            await self._conn.close()


class _EventStream(AsyncEventStream):
    def __init__(self, stream: _Stream, method: str) -> None:
        self._stream = stream
        self._method = method

    async def __aenter__(self) -> AsyncEventStream:
        await self._stream.connect()
        return self

    async def _events(self) -> AsyncIterator[DockerObject]:
        async for part in self._stream.parts():
            found = protocol.event(self._method, part)
            if found is not None:
                yield found

    def __aiter__(self) -> AsyncIterator[DockerObject]:
        return self._events()

    async def aclose(self) -> None:
        await self._stream.close()


class _OutputStream(AsyncOutputStream):
    def __init__(self, stream: _Stream, method: str) -> None:
        self._stream = stream
        self._method = method

    async def __aenter__(self) -> AsyncOutputStream:
        await self._stream.connect()
        return self

    async def _output(self) -> AsyncIterator[StreamData]:
        async for part in self._stream.parts():
            if part.stream != "event":
                yield part

    def __aiter__(self) -> AsyncIterator[StreamData]:
        return self._output()

    async def exit_code(self) -> int:
        async for _ in self._stream.parts():
            pass
        if self._stream.response is None:
            raise TransportError(self._method, "the daemon closed the connection before the result")
        return protocol.exit_code(self._method, self._stream.response.result)

    async def aclose(self) -> None:
        await self._stream.close()


class AsyncSocketHostOps(AsyncHostOps):
    def __init__(self, socket_path: str, timeouts: Timeouts, line_max: int = protocol.LINE_MAX) -> None:
        self._path = socket_path
        self._timeouts = timeouts
        self._line_max = line_max

    def _request(self, method: str, params: Mapping[str, JsonValue]) -> _Request:
        return _Request(self._path, method, params, self._timeouts, self._line_max)

    async def _call(self, method: str, params: Mapping[str, JsonValue], timeout_s: float) -> JsonValue:
        conn = await _Connection.open(self._request(method, params))
        try:
            message = await conn.read(timeout_s)
        finally:
            await conn.close()
        if message is None:
            raise TransportError(method, "the daemon closed the connection before the result")
        if not isinstance(message, protocol.Response):
            raise ProtocolError(method, "the daemon sent a notification to a request method")
        return message.result

    async def containers_list(self) -> list[DockerObject]:
        method = "containers.list"
        return protocol.objects(method, await self._call(method, {}, self._timeouts.request_s))

    async def images_list(self) -> list[DockerObject]:
        method = "images.list"
        return protocol.objects(method, await self._call(method, {}, self._timeouts.request_s))

    def containers_watch(self, container: str) -> AsyncEventStream:
        method = "containers.watch"
        return _EventStream(_Stream(self._request(method, {"containers": [container]}), None), method)

    async def containers_control(self, container: str, action: ContainerAction) -> None:
        method = "containers.control"
        protocol.empty(method, await self._call(method, {"container": container, "action": action},
                                                self._timeouts.request_s))

    def containers_run(self, spec: RunSpec) -> AsyncOutputStream:
        method = "containers.run"
        timeout_s = (spec.timeout_s or protocol.RUN_TIMEOUT_DEFAULT) + self._timeouts.run_margin_s
        return _OutputStream(_Stream(self._request(method, protocol.run_params(spec)), timeout_s), method)

    async def containers_read_file(self, container: str, path: str) -> bytes:
        method = "containers.read_file"
        return protocol.file_data(method, await self._call(method, {"container": container, "path": path},
                                                           self._timeouts.request_s))

    async def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult:
        method = "compose.update_services"
        return protocol.job(method, await self._call(method, protocol.compose_params(project, services),
                                                     self._timeouts.job_s))

    async def deploy_run_script(self, folder: str) -> JobResult:
        method = "deploy.run_script"
        return protocol.job(method, await self._call(method, {"folder": folder}, self._timeouts.job_s))

    async def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult:
        method = "packages.upgrade"
        return protocol.package_job(method, await self._call(method, {"packages": list(packages)},
                                                             self._timeouts.job_s))

    async def packages_autoremove(self) -> PackageJobResult:
        method = "packages.autoremove"
        return protocol.package_job(method, await self._call(method, {}, self._timeouts.job_s))
