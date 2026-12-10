"""Test doubles of hostops: the Docker Engine, the runner of systemd-run and an audit sink."""
from __future__ import annotations

import io
import queue
import tarfile
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path

from peercred_rpc import AuditSink

from gustaw_hostops.constants import COMPOSE_FOLDER_LABEL, COMPOSE_SERVICE_LABEL
from gustaw_hostops.docker_engine import DockerEngine, EngineError, EventStream, JsonObject

CALLER_ID = "c" * 64
OTHER_ID = "d" * 64


# -- Docker -----------------------------------------------------------------------------------

class FakeEventStream(EventStream):
    def __init__(self, events: list[JsonObject]) -> None:
        self._queue: queue.Queue[JsonObject | None] = queue.Queue()
        for event in events:
            self._queue.put(event)
        self.closed = threading.Event()

    def push(self, event: JsonObject) -> None:
        self._queue.put(event)

    def stop(self) -> None:
        """The Docker events stop: the iteration ends while the client is connected."""
        self._queue.put(None)

    def __iter__(self) -> Iterator[JsonObject]:
        while True:
            item = self._queue.get()
            if item is None:
                return
            yield item

    def close(self) -> None:
        self.closed.set()
        self._queue.put(None)


def compose_labels(folder: str, service: str) -> dict[str, str]:
    return {COMPOSE_FOLDER_LABEL: folder, COMPOSE_SERVICE_LABEL: service}


class FakeDockerEngine(DockerEngine):
    """The Docker Engine in memory. It records each call that changes something."""

    def __init__(self) -> None:
        self.containers: dict[str, JsonObject] = {}       # ID -> inspect result
        self.images: dict[str, JsonObject] = {}           # reference or ID -> inspect result
        self.pullable: set[str] = set()
        self.created: list[JsonObject] = []
        self.calls: list[tuple[str, str]] = []
        self.output: list[tuple[str, bytes]] = []
        self.exit_code = 0
        self.files: dict[tuple[str, str], bytes] = {}
        self.events: list[JsonObject] = []
        self.streams: list[FakeEventStream] = []
        self.list_calls = 0
        self.block_output: threading.Event | None = None
        self.block_create: threading.Event | None = None

    # test data
    def add_container(self, cid: str, name: str, labels: Mapping[str, str], running: bool = True,
                      readonly: bool = True, mounts: list[JsonObject] | None = None,
                      env: list[str] | None = None, user: str = "1000:1000",
                      security_opt: list[str] | None = None, cap_drop: list[str] | None = None,
                      group_add: list[str] | None = None) -> None:
        """A container. By default it runs as 1000:1000 with no-new-privileges, as a migrated client."""
        self.containers[cid] = {
            "Id": cid, "Name": f"/{name}", "Image": "sha256:" + "1" * 64,
            "State": {"Running": running},
            "HostConfig": {"ReadonlyRootfs": readonly,
                           "SecurityOpt": ["no-new-privileges:true"] if security_opt is None else security_opt,
                           "CapDrop": cap_drop or [], "GroupAdd": group_add},
            "Config": {"Labels": dict(labels), "Env": env or [], "User": user}, "Mounts": mounts or [],
        }

    # DockerEngine
    def inspect_container(self, ref: str) -> JsonObject | None:
        if ref in self.containers:
            return self.containers[ref]
        for container in self.containers.values():
            if container["Name"] == f"/{ref}":
                return container
        matches = [c for cid, c in self.containers.items() if cid.startswith(ref)]
        return matches[0] if len(matches) == 1 else None

    def list_containers(self) -> list[JsonObject]:
        self.list_calls += 1
        found: list[JsonObject] = []
        for cid, container in self.containers.items():
            config, state = container["Config"], container["State"]
            labels = config.get("Labels") if isinstance(config, dict) else {}
            running = isinstance(state, dict) and state.get("Running") is True
            found.append({"Id": cid, "Names": [container["Name"]], "Labels": labels, "Mounts": container["Mounts"],
                          "State": "running" if running else "exited", "Config": {"Env": ["SECRET=x"]}})
        return found

    def list_images(self) -> list[JsonObject]:
        return [{"Id": "sha256:" + "2" * 64, "RepoTags": ["alpine:3"], "Config": {"Env": ["PATH=/bin"]}}]

    def inspect_image(self, ref: str) -> JsonObject | None:
        return self.images.get(ref)

    def pull_image(self, reference: str) -> None:
        self.calls.append(("pull", reference))
        if reference not in self.pullable:
            raise EngineError("pull access denied")
        self.images[reference] = {"Id": "sha256:" + "3" * 64}

    def export_image(self, image_id: str, target: Path) -> None:
        self.calls.append(("export", image_id))
        target.write_bytes(b"tar of " + image_id.encode())

    def create_container(self, body: JsonObject) -> str:
        """Record the body and add the container, with its labels and bind mounts, to the containers."""
        self.created.append(body)
        if self.block_create is not None:
            self.block_create.wait(10)
        cid = f"run{len(self.created)}"
        host, labels = body.get("HostConfig"), body.get("Labels")
        binds = host.get("Mounts") if isinstance(host, dict) else None
        mounts: list[JsonObject] = [{"Type": "bind", "Source": m.get("Source"), "RW": not m.get("ReadOnly")}
                                    for m in (binds if isinstance(binds, list) else []) if isinstance(m, dict)]
        self.containers[cid] = {"Id": cid, "Name": f"/{cid}", "Image": body.get("Image"), "State": {"Running": False},
                                "HostConfig": host, "Config": {"Labels": labels, "Env": [], "User": body.get("User")},
                                "Mounts": mounts}
        return cid

    def _set_running(self, container_id: str, running: bool) -> None:
        container = self.containers.get(container_id)
        if container is not None:
            container["State"] = {"Running": running}

    def start_container(self, container_id: str) -> None:
        self.calls.append(("start", container_id))
        self._set_running(container_id, True)

    def stop_container(self, container_id: str, timeout_s: int) -> None:
        self.calls.append(("stop", container_id))

    def restart_container(self, container_id: str, timeout_s: int) -> None:
        self.calls.append(("restart", container_id))

    def kill_container(self, container_id: str) -> None:
        self.calls.append(("kill", container_id))
        self._set_running(container_id, False)
        if self.block_output is not None:
            self.block_output.set()

    def remove_container(self, container_id: str) -> None:
        self.calls.append(("remove", container_id))
        self.containers.pop(container_id, None)

    def attach_output(self, container_id: str) -> Iterator[tuple[str, bytes]]:
        self.calls.append(("attach", container_id))
        output, block = list(self.output), self.block_output

        def stream() -> Iterator[tuple[str, bytes]]:
            yield from output
            if block is not None:
                block.wait(10)
        return stream()

    def wait_container(self, container_id: str) -> int:
        return self.exit_code

    def get_archive(self, container_id: str, path: str) -> tuple[JsonObject, Iterator[bytes]]:
        data = self.files.get((container_id, path))
        if data is None:
            raise EngineError("no such file")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            member = tarfile.TarInfo(path.rsplit("/", 1)[-1])
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        return {"name": member.name, "size": len(data), "mode": 0o644}, iter([buffer.getvalue()])

    def container_events(self) -> EventStream:
        stream = FakeEventStream(list(self.events))
        self.streams.append(stream)
        return stream


# -- other ------------------------------------------------------------------------------------

class AuditLines(AuditSink):
    """An audit sink that keeps its lines."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, line: str) -> None:
        self.lines.append(line)


class FakeJobs:
    """The runner of systemd-run: it records each command and gives an exit code."""

    def __init__(self, exit_code: int = 0) -> None:
        self.commands: list[list[str]] = []
        self.exit_code = exit_code

    def __call__(self, argv: list[str]) -> tuple[int, bytes]:
        self.commands.append(argv)
        return self.exit_code, b"done\n"


def write_grants(folder: Path, daemon: str, base: str, override: str | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o755)
    path = folder / f"{daemon}-grants.yaml"
    path.write_text(base)
    path.chmod(0o644)
    if override is not None:
        other = folder / f"{daemon}-grants.override.yaml"
        other.write_text(override)
        other.chmod(0o644)
