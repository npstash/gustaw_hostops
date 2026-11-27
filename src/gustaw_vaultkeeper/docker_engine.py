"""The Docker Engine API that both daemons use: an interface and its implementation with the Docker SDK."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from pathlib import Path

from gustaw_vaultkeeper.constants import DOCKER_TIMEOUT_S, DOCKER_URL, STREAM_TIMEOUT_S
from gustaw_vaultkeeper.protocol import JsonObject


class EngineError(Exception):
    """A call of the Docker Engine API failed."""


class EventStream(ABC):
    """The Docker events of containers. close() stops the iteration from another thread."""

    @abstractmethod
    def __iter__(self) -> Iterator[JsonObject]: ...

    @abstractmethod
    def close(self) -> None: ...


class DockerEngine(ABC):
    """The calls of the Docker Engine API. Each failure is an EngineError."""

    @abstractmethod
    def inspect_container(self, ref: str) -> JsonObject | None:
        """The inspect result of a container by ID or name, or None if it does not exist."""

    @abstractmethod
    def list_containers(self) -> list[JsonObject]:
        """Each container of the host, also the stopped ones."""

    @abstractmethod
    def list_images(self) -> list[JsonObject]: ...

    @abstractmethod
    def inspect_image(self, ref: str) -> JsonObject | None: ...

    @abstractmethod
    def pull_image(self, reference: str) -> None: ...

    @abstractmethod
    def export_image(self, image_id: str, target: Path) -> None:
        """Write the image as a tar file (docker save) into `target`."""

    @abstractmethod
    def create_container(self, body: JsonObject) -> str:
        """Create a container from a body of the Engine API (POST /containers/create). Give its ID."""

    @abstractmethod
    def start_container(self, container_id: str) -> None: ...

    @abstractmethod
    def stop_container(self, container_id: str, timeout_s: int) -> None: ...

    @abstractmethod
    def restart_container(self, container_id: str, timeout_s: int) -> None: ...

    @abstractmethod
    def kill_container(self, container_id: str) -> None: ...

    @abstractmethod
    def remove_container(self, container_id: str) -> None:
        """Remove the container, also if it runs, and its anonymous volumes."""

    @abstractmethod
    def attach_output(self, container_id: str) -> Iterator[tuple[str, bytes]]:
        """("stdout" or "stderr", data) of the container until it stops. Attach before the start."""

    @abstractmethod
    def wait_container(self, container_id: str) -> int:
        """The exit code of the container, after it stops."""

    @abstractmethod
    def get_archive(self, container_id: str, path: str) -> tuple[JsonObject, Iterator[bytes]]:
        """The stat of `path` in the container and a tar stream of it."""

    @abstractmethod
    def container_events(self) -> EventStream:
        """The events of type container from now on."""


def _object(value: object, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise EngineError(f"the Docker Engine gave no object for {what}")
    return {str(k): v for k, v in value.items()}


def _objects(value: object, what: str) -> list[JsonObject]:
    if not isinstance(value, list):
        raise EngineError(f"the Docker Engine gave no list for {what}")
    return [_object(v, what) for v in value]


class _SdkEventStream(EventStream):
    def __init__(self, stream: object) -> None:
        self._stream = stream

    def __iter__(self) -> Iterator[JsonObject]:
        import docker.errors
        import requests.exceptions
        if not isinstance(self._stream, Iterator):
            raise EngineError("the Docker events stream is not iterable")
        try:
            for event in self._stream:
                if isinstance(event, dict):
                    yield _object(event, "an event")
        except (docker.errors.DockerException, requests.exceptions.RequestException, OSError) as exc:
            raise EngineError(f"the Docker events stream stopped: {exc}") from exc

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if callable(close):
            close()


class SdkDockerEngine(DockerEngine):
    """The Docker Engine on its Unix socket, through the low-level API client of the Docker SDK."""

    def __init__(self, base_url: str = DOCKER_URL) -> None:
        import docker
        self._api = docker.APIClient(base_url=base_url, version="auto", timeout=DOCKER_TIMEOUT_S)
        # Streams (attach, wait, events, export) have a long read timeout: a container can be silent for a long time.
        self._stream_api = docker.APIClient(base_url=base_url, version="auto", timeout=STREAM_TIMEOUT_S)

    @staticmethod
    def _errors() -> tuple[type[BaseException], ...]:
        import docker.errors
        import requests.exceptions
        return docker.errors.DockerException, requests.exceptions.RequestException, OSError

    def _not_found(self, exc: BaseException) -> bool:
        import docker.errors
        return isinstance(exc, docker.errors.NotFound)

    def inspect_container(self, ref: str) -> JsonObject | None:
        try:
            return _object(self._api.inspect_container(ref), "a container")
        except self._errors() as exc:
            if self._not_found(exc):
                return None
            raise EngineError(f"inspect of a container failed: {exc}") from exc

    def list_containers(self) -> list[JsonObject]:
        try:
            return _objects(self._api.containers(all=True), "the containers")
        except self._errors() as exc:
            raise EngineError(f"the list of the containers failed: {exc}") from exc

    def list_images(self) -> list[JsonObject]:
        try:
            return _objects(self._api.images(), "the images")
        except self._errors() as exc:
            raise EngineError(f"the list of the images failed: {exc}") from exc

    def inspect_image(self, ref: str) -> JsonObject | None:
        inspect: Callable[[str], object] = self._api.inspect_image   # untyped in the stubs
        try:
            return _object(inspect(ref), "an image")
        except self._errors() as exc:
            if self._not_found(exc):
                return None
            raise EngineError(f"inspect of an image failed: {exc}") from exc

    def pull_image(self, reference: str) -> None:
        try:
            self._stream_api.pull(reference)
        except self._errors() as exc:
            raise EngineError(f"the pull of an image failed: {exc}") from exc

    def export_image(self, image_id: str, target: Path) -> None:
        try:
            with target.open("xb") as out:
                for chunk in self._stream_api.get_image(image_id):
                    if isinstance(chunk, bytes):
                        out.write(chunk)
        except self._errors() as exc:
            raise EngineError(f"the export of an image failed: {exc}") from exc

    def create_container(self, body: JsonObject) -> str:
        host_config = body.get("HostConfig")
        labels = body.get("Labels")
        raw_command, raw_env = body.get("Cmd"), body.get("Env")
        command = [str(a) for a in raw_command] if isinstance(raw_command, list) else None
        environment = [str(e) for e in raw_env] if isinstance(raw_env, list) else None
        try:
            created = self._api.create_container(
                image=str(body["Image"]), command=command, user=str(body.get("User", "")),
                environment=environment, labels=labels if isinstance(labels, dict) else None,
                host_config=host_config if isinstance(host_config, dict) else None,
                network_disabled=bool(body.get("NetworkDisabled", False)), detach=True,
                stdin_open=False, tty=False, use_config_proxy=False)   # no proxy variables of root in the container
        except self._errors() as exc:
            raise EngineError(f"the creation of a container failed: {exc}") from exc
        found = _object(created, "a created container").get("Id")
        if not isinstance(found, str):
            raise EngineError("the Docker Engine gave no container ID")
        return found

    def start_container(self, container_id: str) -> None:
        try:
            self._api.start(container_id)
        except self._errors() as exc:
            raise EngineError(f"the start of a container failed: {exc}") from exc

    def stop_container(self, container_id: str, timeout_s: int) -> None:
        try:
            self._stream_api.stop(container_id, timeout=timeout_s)
        except self._errors() as exc:
            raise EngineError(f"the stop of a container failed: {exc}") from exc

    def restart_container(self, container_id: str, timeout_s: int) -> None:
        try:
            self._stream_api.restart(container_id, timeout=timeout_s)
        except self._errors() as exc:
            raise EngineError(f"the restart of a container failed: {exc}") from exc

    def kill_container(self, container_id: str) -> None:
        try:
            self._api.kill(container_id)
        except self._errors() as exc:
            raise EngineError(f"the kill of a container failed: {exc}") from exc

    def remove_container(self, container_id: str) -> None:
        try:
            self._api.remove_container(container_id, force=True, v=True)
        except self._errors() as exc:
            if not self._not_found(exc):
                raise EngineError(f"the removal of a container failed: {exc}") from exc

    def attach_output(self, container_id: str) -> Iterator[tuple[str, bytes]]:
        # The attach call runs now, before the caller starts the container. Only the reads are lazy.
        # logs=False: the log driver "none" of run-container keeps no log, and the attach before the start
        # gets the complete output.
        try:
            stream = self._stream_api.attach(container_id, stdout=True, stderr=True, stream=True, logs=False,
                                             demux=True)
        except self._errors() as exc:
            raise EngineError(f"the attach to a container failed: {exc}") from exc
        if not isinstance(stream, Iterator):
            raise EngineError("the Docker Engine gave no output stream")
        return self._demux(stream)

    def _demux(self, stream: Iterator[object]) -> Iterator[tuple[str, bytes]]:
        try:
            for item in stream:
                if not isinstance(item, tuple) or len(item) != 2:
                    continue
                out, err = item
                if isinstance(out, bytes) and out:
                    yield "stdout", out
                if isinstance(err, bytes) and err:
                    yield "stderr", err
        except self._errors() as exc:
            raise EngineError(f"the output of a container failed: {exc}") from exc

    def wait_container(self, container_id: str) -> int:
        try:
            result = _object(self._stream_api.wait(container_id), "the wait result")
        except self._errors() as exc:
            raise EngineError(f"the wait for a container failed: {exc}") from exc
        code = result.get("StatusCode")
        if not isinstance(code, int):
            raise EngineError("the Docker Engine gave no exit code")
        return code

    def get_archive(self, container_id: str, path: str) -> tuple[JsonObject, Iterator[bytes]]:
        try:
            stream, stat = self._stream_api.get_archive(container_id, path)
        except self._errors() as exc:
            raise EngineError(f"the read of a container file failed: {exc}") from exc
        if not isinstance(stream, Iterator):
            raise EngineError("the Docker Engine gave no archive stream")
        return _object(stat, "the file stat"), self._chunks(stream)

    def _chunks(self, stream: Iterator[object]) -> Iterator[bytes]:
        try:
            for chunk in stream:
                if isinstance(chunk, bytes):
                    yield chunk
        except self._errors() as exc:
            raise EngineError(f"the read of a container file failed: {exc}") from exc

    def container_events(self) -> EventStream:
        try:
            return _SdkEventStream(self._stream_api.events(decode=True, filters={"type": "container"}))
        except self._errors() as exc:
            raise EngineError(f"the Docker events stream failed: {exc}") from exc
