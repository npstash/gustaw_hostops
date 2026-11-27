"""Test doubles: Docker Engine, peer credentials and /proc, the systemd job runner, and the credstore fake.

The credstore fake is the verified fake of maya-agent-kit (tools/auth/src/credstore_fake.py, rule tests-and-ci).
"""
from __future__ import annotations

import importlib
import io
import os
import queue
import socket
import sys
import tarfile
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, cast

from gustaw_vaultkeeper.audit import AuditLog
from gustaw_vaultkeeper.constants import COMPOSE_FOLDER_LABEL, COMPOSE_SERVICE_LABEL
from gustaw_vaultkeeper.dependencies import DependencyError, find
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError, EventStream
from gustaw_vaultkeeper.identity import ContainerInfo, Identity
from gustaw_vaultkeeper.peer import PeerCredentials, PeerSource
from gustaw_vaultkeeper.protocol import JsonObject, Refused
from gustaw_vaultkeeper.vaultkeeper.vault_reader import VaultStore

PROJECT = Path(__file__).resolve().parent.parent
CALLER_ID = "c" * 64
OTHER_ID = "d" * 64


# -- credstore ---------------------------------------------------------------------------------

class FakeStoreApi(Protocol):
    """The part of credstore_fake.Store that the tests use."""

    def set_system(self, system: str, url: str | None = None, authority_info: list[str] | None = None,
                   secrets: dict[str, str] | None = None) -> object: ...

    def open(self) -> None: ...

    def get_credential(self, system: str) -> object: ...

    def entry_id(self, system: str) -> str: ...


class FakeCredstoreModule(Protocol):
    def Store(self, vault_home: Path, *, recipient: str | None = None, access_log: bool = True) -> FakeStoreApi: ...  # noqa: N802


def credstore_fake() -> FakeCredstoreModule:
    """credstore_fake of maya-agent-kit. A missing maya-agent-kit fails the test (rule tests-and-ci)."""
    try:
        src = find("maya-agent-kit", start=PROJECT) / "tools" / "auth" / "src"
    except DependencyError as exc:
        raise AssertionError(f"maya-agent-kit is not found: run setup.sh of the workspace. {exc}") from None
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    return cast(FakeCredstoreModule, importlib.import_module("credstore_fake"))


@dataclass
class CountingFactory:
    """A StoreFactory with the credstore fake. It counts the Store objects that it makes."""

    module: FakeCredstoreModule
    calls: list[tuple[Path, str]] = field(default_factory=list)

    def __call__(self, home: Path, recipient: str) -> VaultStore:
        self.calls.append((home, recipient))
        return cast(VaultStore, self.module.Store(home, recipient=recipient, access_log=False))


def make_vault(home: Path, systems: Mapping[str, Mapping[str, str]]) -> FakeStoreApi:
    """A test vault: a vault.json file for the modification time, and the systems in the credstore fake."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "vault.json").write_text('{"format": 2, "entries": {}}\n')
    store = credstore_fake().Store(home)
    for name, secrets in systems.items():
        store.set_system(name, url=f"https://{name.lower().replace(' ', '-')}.example", secrets=dict(secrets))
    return store


def touch_vault(home: Path) -> None:
    """A change of vault.json, as after a git pull: other content and a later modification time."""
    path = home / "vault.json"
    path.write_text(path.read_text() + " ")
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


# -- Docker -----------------------------------------------------------------------------------

class FakeEventStream(EventStream):
    def __init__(self, events: list[JsonObject]) -> None:
        self._queue: queue.Queue[JsonObject | None] = queue.Queue()
        for event in events:
            self._queue.put(event)
        self.closed = threading.Event()

    def push(self, event: JsonObject) -> None:
        self._queue.put(event)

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

    def add_caller(self, folder: str, service: str = "svc", cid: str = CALLER_ID) -> None:
        self.add_container(cid, service, compose_labels(folder, service))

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


# -- peers ------------------------------------------------------------------------------------

def docker_cgroup(cid: str) -> str:
    return f"0::/system.slice/docker-{cid}.scope\n"


class FakePeerSource(PeerSource):
    """The kernel for each connection: the same peer, with a cgroup file and a pidfd state."""

    def __init__(self, pid: int = 4242, uid: int = 1000, gid: int = 1000, cgroup: str = docker_cgroup(CALLER_ID),
                 alive: bool = True, has_credentials: bool = True) -> None:
        self.pid, self.uid, self.gid = pid, uid, gid
        self.cgroup_text = cgroup
        self.is_alive = alive
        self.has_credentials = has_credentials
        self.released: list[int] = []

    def credentials(self, conn: socket.socket) -> PeerCredentials:
        if not self.has_credentials:
            raise Refused("no peer credentials")
        return PeerCredentials(self.pid, self.uid, self.gid, 99)

    def cgroup(self, pid: int) -> str:
        return self.cgroup_text

    def alive(self, pidfd: int) -> bool:
        return self.is_alive

    def release(self, peer: PeerCredentials) -> None:
        self.released.append(peer.pidfd)


def identity(folder: str, service: str = "svc", uid: int = 1000, gid: int = 1000) -> Identity:
    return Identity(ContainerInfo(CALLER_ID, "sha256:" + "1" * 64, folder, service), uid, gid)


# -- other ------------------------------------------------------------------------------------

class AuditLines:
    """An audit log that keeps its lines."""

    def __init__(self, daemon: str) -> None:
        self.lines: list[str] = []
        self.log = AuditLog(daemon, self.lines.append)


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
