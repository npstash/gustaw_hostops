"""The verified fake of the client for the tests of a client project. The contract tests of this project run it.

The fake holds the state of a host in memory. It checks the parameters as the daemon does, and records each call.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from gustaw_hostops_client.errors import FailedError, InvalidParamsError, NotGrantedError
from gustaw_hostops_client.interfaces import AsyncEventStream, AsyncHostOps, AsyncOutputStream, EventStream, HostOps, OutputStream
from gustaw_hostops_client.values import (ContainerAction, DockerObject, JobResult, JsonValue, PackageJobResult, RunSpec,
                                          StreamData)

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]*")
USER = re.compile(r"[0-9]+:[0-9]+")
ACTIONS = ("start", "stop", "restart")
READ_FILE_SIZE_MAX = 1048576


def _without_env(value: JsonValue) -> JsonValue:
    if isinstance(value, Mapping):
        return {k: _without_env(v) for k, v in value.items() if k != "Env"}
    if isinstance(value, (list, tuple)):
        return [_without_env(v) for v in value]
    return value


@dataclass
class FakeHost:
    """The state of the fake host. Set it up in a test, then read `calls`.

    - `containers` and `images`: the Docker objects of the lists. The fake removes Env as the daemon does.
    - `files`: the content of (container name, path).
    - `run_output` and `run_exit_code`: the output and the exit code of each containers.run.
    - `events`: the events of containers.watch for each container name.
    - `job` and `package_job`: the result of each host job and each apt job.
    - `not_granted` and `failed`: the methods that give NotGrantedError or FailedError.
    """

    containers: list[DockerObject] = field(default_factory=list)
    images: list[DockerObject] = field(default_factory=list)
    files: dict[tuple[str, str], bytes] = field(default_factory=dict)
    run_output: list[StreamData] = field(default_factory=list)
    run_exit_code: int = 0
    events: dict[str, list[DockerObject]] = field(default_factory=dict)
    job: JobResult = field(default_factory=lambda: JobResult(0, ""))
    package_job: PackageJobResult = field(default_factory=lambda: PackageJobResult(0, "", False))
    not_granted: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    calls: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    def call(self, method: str, **params: object) -> None:
        """Record a call. Raise the error that the test set for the method."""
        self.calls.append((method, dict(params)))
        if method in self.not_granted:
            raise NotGrantedError(method, "the daemon answered -32001 not granted", -32001)
        if method in self.failed:
            raise FailedError(method, "the daemon answered -32002 failed", -32002)

    def names(self) -> set[str]:
        """The names of the containers."""
        found: set[str] = set()
        for container in self.containers:
            names = container.get("Names")
            if isinstance(names, (list, tuple)):
                found.update(n.lstrip("/") for n in names if isinstance(n, str))
        return found


def _invalid(method: str, detail: str) -> InvalidParamsError:
    return InvalidParamsError(method, f"the daemon answered -32602 invalid params ({detail})", -32602)


def _check_name(method: str, name: str) -> None:
    if not NAME.fullmatch(name):
        raise _invalid(method, "a container name is not valid")


def _check_path(method: str, path: str) -> None:
    if not path.startswith("/") or posixpath.normpath(path) != path or "\0" in path:
        raise _invalid(method, "a path is not an absolute normalized path")


def _check_run(method: str, spec: RunSpec) -> None:
    if not spec.image:
        raise _invalid(method, "image is empty")
    if spec.user is not None and not USER.fullmatch(spec.user):
        raise _invalid(method, "user is not <uid>:<gid>")
    if spec.timeout_s is not None and spec.timeout_s < 1:
        raise _invalid(method, "timeout_s is not positive")
    for mount in spec.mounts:
        _check_path(method, mount.target)
        if not mount.source.startswith("image:"):
            _check_path(method, mount.source)


class _FakeHostOps(HostOps):
    """The blocking fake on a FakeHost."""

    def __init__(self, host: FakeHost) -> None:
        self.host = host

    def containers_list(self) -> list[DockerObject]:
        self.host.call("containers.list")
        return [item for item in (_without_env(c) for c in self.host.containers) if isinstance(item, Mapping)]

    def images_list(self) -> list[DockerObject]:
        self.host.call("images.list")
        return [item for item in (_without_env(i) for i in self.host.images) if isinstance(item, Mapping)]

    def containers_watch(self, container: str) -> EventStream:
        return _FakeEvents(self.host, container)

    def containers_control(self, container: str, action: ContainerAction) -> None:
        method = "containers.control"
        _check_name(method, container)
        if action not in ACTIONS:
            raise _invalid(method, "action is not start, stop or restart")
        self.host.call(method, container=container, action=action)
        if container not in self.host.names():
            raise FailedError(method, "the daemon answered -32002 failed", -32002)

    def containers_run(self, spec: RunSpec) -> OutputStream:
        return _FakeOutput(self.host, spec)

    def containers_read_file(self, container: str, path: str) -> bytes:
        method = "containers.read_file"
        _check_name(method, container)
        _check_path(method, path)
        self.host.call(method, container=container, path=path)
        data = self.host.files.get((container, path))
        if data is None or len(data) > READ_FILE_SIZE_MAX:
            raise FailedError(method, "the daemon answered -32002 failed", -32002)
        return data

    def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult:
        method = "compose.update_services"
        if not PROJECT.fullmatch(project):
            raise _invalid(method, "project is not valid")
        self.host.call(method, project=project, services=list(services))
        return self.host.job

    def deploy_run_script(self, folder: str) -> JobResult:
        method = "deploy.run_script"
        _check_path(method, folder)
        self.host.call(method, folder=folder)
        return self.host.job

    def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult:
        method = "packages.upgrade"
        if not packages or not all(PACKAGE.fullmatch(p) for p in packages):
            raise _invalid(method, "packages is not a list of package names")
        self.host.call(method, packages=list(packages))
        return self.host.package_job

    def packages_autoremove(self) -> PackageJobResult:
        self.host.call("packages.autoremove")
        return self.host.package_job


class _FakeEvents(EventStream):
    def __init__(self, host: FakeHost, container: str) -> None:
        self._host = host
        self._container = container
        self._started = False
        self._closed = False

    def _start(self) -> None:
        if not self._started:
            self._started = True
            _check_name("containers.watch", self._container)
            self._host.call("containers.watch", containers=[self._container])

    def __enter__(self) -> EventStream:
        self._start()
        return self

    def __iter__(self) -> Iterator[DockerObject]:
        self._start()
        for event in self._host.events.get(self._container, []):
            if self._closed:
                return
            yield event

    def close(self) -> None:
        self._closed = True


class _FakeOutput(OutputStream):
    def __init__(self, host: FakeHost, spec: RunSpec) -> None:
        self._host = host
        self._spec = spec
        self._parts: list[StreamData] | None = None

    def _start(self) -> list[StreamData]:
        if self._parts is None:
            method = "containers.run"
            _check_run(method, self._spec)
            self._host.call(method, spec=self._spec)
            self._parts = list(self._host.run_output)
        return self._parts

    def __enter__(self) -> OutputStream:
        self._start()
        return self

    def __iter__(self) -> Iterator[StreamData]:
        parts = self._start()
        while parts:
            yield parts.pop(0)

    def exit_code(self) -> int:
        self._start().clear()
        return self._host.run_exit_code

    def close(self) -> None:
        if self._parts is not None:
            self._parts.clear()


class _AsyncFakeHostOps(AsyncHostOps):
    """The asyncio fake on a FakeHost. It gives the results of _FakeHostOps."""

    def __init__(self, host: FakeHost) -> None:
        self.host = host
        self._sync = _FakeHostOps(host)

    async def containers_list(self) -> list[DockerObject]:
        return self._sync.containers_list()

    async def images_list(self) -> list[DockerObject]:
        return self._sync.images_list()

    def containers_watch(self, container: str) -> AsyncEventStream:
        return _AsyncFakeEvents(self._sync.containers_watch(container))

    async def containers_control(self, container: str, action: ContainerAction) -> None:
        self._sync.containers_control(container, action)

    def containers_run(self, spec: RunSpec) -> AsyncOutputStream:
        return _AsyncFakeOutput(self._sync.containers_run(spec))

    async def containers_read_file(self, container: str, path: str) -> bytes:
        return self._sync.containers_read_file(container, path)

    async def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult:
        return self._sync.compose_update_services(project, services)

    async def deploy_run_script(self, folder: str) -> JobResult:
        return self._sync.deploy_run_script(folder)

    async def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult:
        return self._sync.packages_upgrade(packages)

    async def packages_autoremove(self) -> PackageJobResult:
        return self._sync.packages_autoremove()


class _AsyncFakeEvents(AsyncEventStream):
    def __init__(self, events: EventStream) -> None:
        self._events = events

    async def __aenter__(self) -> AsyncEventStream:
        self._events.__enter__()
        return self

    async def _iterate(self) -> AsyncIterator[DockerObject]:
        for event in self._events:
            yield event

    def __aiter__(self) -> AsyncIterator[DockerObject]:
        return self._iterate()

    async def aclose(self) -> None:
        self._events.close()


class _AsyncFakeOutput(AsyncOutputStream):
    def __init__(self, output: OutputStream) -> None:
        self._output = output

    async def __aenter__(self) -> AsyncOutputStream:
        self._output.__enter__()
        return self

    async def _iterate(self) -> AsyncIterator[StreamData]:
        for part in self._output:
            yield part

    def __aiter__(self) -> AsyncIterator[StreamData]:
        return self._iterate()

    async def exit_code(self) -> int:
        return self._output.exit_code()

    async def aclose(self) -> None:
        self._output.close()


def fake_hostops(host: FakeHost) -> HostOps:
    """The blocking fake client on `host`."""
    return _FakeHostOps(host)


def async_fake_hostops(host: FakeHost) -> AsyncHostOps:
    """The asyncio fake client on `host`. It gives the results of the blocking fake."""
    return _AsyncFakeHostOps(host)
