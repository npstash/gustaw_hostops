"""The interfaces of the client: the host operations, blocking and with asyncio, and their streams."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterator, Sequence
from types import TracebackType

from gustaw_hostops_client.values import (ContainerAction, DockerObject, JobResult, PackageJobResult, RunOutput, RunSpec,
                                          StreamData)


class EventStream(ABC):
    """The Docker events of one container. Iterate until the daemon ends the stream, or close it.

    The iteration ends without an error when the daemon closes the connection. It raises FailedError when the
    Docker events stop. The connection opens at the first iteration or at the start of the with block.
    """

    @abstractmethod
    def __iter__(self) -> Iterator[DockerObject]:
        """Each event of the container, with the command line removed from each exec event."""

    @abstractmethod
    def close(self) -> None:
        """Close the connection. The daemon then ends the stream."""

    def __enter__(self) -> EventStream:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 trace: TracebackType | None) -> None:
        self.close()


class OutputStream(ABC):
    """The output of containers.run. Iterate over the parts of stdout and stderr, then read the exit code.

    A close before the end stops the container. The connection opens at the first iteration or at the start of
    the with block.
    """

    @abstractmethod
    def __iter__(self) -> Iterator[StreamData]:
        """Each part of stdout and stderr, in the order of the daemon."""

    @abstractmethod
    def exit_code(self) -> int:
        """The exit code of the container. Read the rest of the output first, and drop it."""

    @abstractmethod
    def close(self) -> None:
        """Close the connection."""

    def __enter__(self) -> OutputStream:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 trace: TracebackType | None) -> None:
        self.close()


class HostOps(ABC):
    """The host operations of the daemon hostops, with blocking calls. Each call raises a HostOpsError."""

    @abstractmethod
    def containers_list(self) -> list[DockerObject]:
        """The containers of the host, also the stopped ones, without Env."""

    @abstractmethod
    def images_list(self) -> list[DockerObject]:
        """The images of the host, without Env."""

    @abstractmethod
    def containers_watch(self, container: str) -> EventStream:
        """The Docker events of one container, until the stream is closed."""

    @abstractmethod
    def containers_control(self, container: str, action: ContainerAction) -> None:
        """Start, stop or restart the container with exactly this name."""

    @abstractmethod
    def containers_run(self, spec: RunSpec) -> OutputStream:
        """Create and start a container. The stream gives its output, then its exit code."""

    def containers_run_output(self, spec: RunSpec) -> RunOutput:
        """Run a container and collect its complete output."""
        stdout, stderr = bytearray(), bytearray()
        with self.containers_run(spec) as run:
            for part in run:
                (stderr if part.stream == "stderr" else stdout).extend(part.data)
            return RunOutput(run.exit_code(), bytes(stdout), bytes(stderr))

    @abstractmethod
    def containers_read_file(self, container: str, path: str) -> bytes:
        """The content of one regular file of a container, up to 1 MiB."""

    @abstractmethod
    def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult:
        """Pull the images of services of a compose project and recreate the services. No services: all."""

    @abstractmethod
    def deploy_run_script(self, folder: str) -> JobResult:
        """Run deploy.sh of a deploy folder."""

    @abstractmethod
    def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult:
        """Run apt-get update, then upgrade the packages."""

    @abstractmethod
    def packages_autoremove(self) -> PackageJobResult:
        """Run apt-get autoremove --purge."""


class AsyncEventStream(ABC):
    """The Docker events of one container, for asyncio. See EventStream."""

    @abstractmethod
    def __aiter__(self) -> AsyncIterator[DockerObject]:
        """Each event of the container, with the command line removed from each exec event."""

    @abstractmethod
    async def aclose(self) -> None:
        """Close the connection. The daemon then ends the stream."""

    async def __aenter__(self) -> AsyncEventStream:
        return self

    async def __aexit__(self, kind: type[BaseException] | None, error: BaseException | None,
                        trace: TracebackType | None) -> None:
        await self.aclose()


class AsyncOutputStream(ABC):
    """The output of containers.run, for asyncio. See OutputStream."""

    @abstractmethod
    def __aiter__(self) -> AsyncIterator[StreamData]:
        """Each part of stdout and stderr, in the order of the daemon."""

    @abstractmethod
    async def exit_code(self) -> int:
        """The exit code of the container. Read the rest of the output first, and drop it."""

    @abstractmethod
    async def aclose(self) -> None:
        """Close the connection."""

    async def __aenter__(self) -> AsyncOutputStream:
        return self

    async def __aexit__(self, kind: type[BaseException] | None, error: BaseException | None,
                        trace: TracebackType | None) -> None:
        await self.aclose()


class AsyncHostOps(ABC):
    """The host operations of the daemon hostops, for asyncio. See HostOps for each method."""

    @abstractmethod
    async def containers_list(self) -> list[DockerObject]: ...

    @abstractmethod
    async def images_list(self) -> list[DockerObject]: ...

    @abstractmethod
    def containers_watch(self, container: str) -> AsyncEventStream: ...

    @abstractmethod
    async def containers_control(self, container: str, action: ContainerAction) -> None: ...

    @abstractmethod
    def containers_run(self, spec: RunSpec) -> AsyncOutputStream: ...

    async def containers_run_output(self, spec: RunSpec) -> RunOutput:
        """Run a container and collect its complete output."""
        stdout, stderr = bytearray(), bytearray()
        async with self.containers_run(spec) as run:
            async for part in run:
                (stderr if part.stream == "stderr" else stdout).extend(part.data)
            return RunOutput(await run.exit_code(), bytes(stdout), bytes(stderr))

    @abstractmethod
    async def containers_read_file(self, container: str, path: str) -> bytes: ...

    @abstractmethod
    async def compose_update_services(self, project: str, services: Sequence[str] = ()) -> JobResult: ...

    @abstractmethod
    async def deploy_run_script(self, folder: str) -> JobResult: ...

    @abstractmethod
    async def packages_upgrade(self, packages: Sequence[str]) -> PackageJobResult: ...

    @abstractmethod
    async def packages_autoremove(self) -> PackageJobResult: ...
