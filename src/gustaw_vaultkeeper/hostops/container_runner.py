"""Container runner: run-container with the fixed constraints (DESIGN 6.1.3 and 7.4)."""
from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from gustaw_vaultkeeper.constants import CALLER_LABEL, RUN_CONCURRENT_MAX, RUN_CPUS_MAX, RUN_MEMORY_MAX, RUN_PIDS_MAX
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError
from gustaw_vaultkeeper.docker_state import mounts_of
from gustaw_vaultkeeper.grants import writable_mount
from gustaw_vaultkeeper.hostops.image_exporter import ImageExporter
from gustaw_vaultkeeper.hostops.run_request import RunRequest
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import Failed, JsonObject, Refused, frame
from gustaw_vaultkeeper.server import Connection

TMPFS_OPTIONS = "rw,nosuid,nodev"
NANO_CPUS = RUN_CPUS_MAX * 1_000_000_000


def create_body(request: RunRequest, identity: Identity, user: tuple[int, int],
                image_files: dict[str, Path]) -> JsonObject:
    """The body of POST /containers/create. Only hostops sets the labels. The entrypoint of the image stays."""
    mounts: list[JsonObject] = []
    for mount in request.mounts:
        image_id = mount.image_id
        source = str(image_files[image_id]) if image_id is not None else mount.source
        mounts.append({"Type": "bind", "Source": source, "Target": mount.target,
                       "ReadOnly": image_id is not None or mount.mode == "ro",
                       "BindOptions": {"NonRecursive": True}})
    host_config: JsonObject = {
        "ReadonlyRootfs": True,
        "CapDrop": ["ALL"],
        "CapAdd": [],
        "SecurityOpt": ["no-new-privileges:true"],
        "Privileged": False,
        "Devices": [],
        "DeviceRequests": [],
        "DeviceCgroupRules": [],
        "PidMode": "",
        "IpcMode": "private",
        "UTSMode": "",
        "UsernsMode": "",
        "CgroupnsMode": "private",
        "NetworkMode": request.network,
        "Mounts": mounts,
        "Binds": [],
        "VolumesFrom": [],
        "Tmpfs": {path: TMPFS_OPTIONS for path in request.tmpfs},
        "Memory": RUN_MEMORY_MAX,
        "MemorySwap": RUN_MEMORY_MAX,
        "PidsLimit": RUN_PIDS_MAX,
        "NanoCpus": NANO_CPUS,
        "LogConfig": {"Type": "none", "Config": {}},     # the output streams only through the attach
        "PortBindings": {},
        "PublishAllPorts": False,
        "Sysctls": {},
        "AutoRemove": False,
    }
    return {
        "Image": request.image,
        "Cmd": list(request.args),
        "User": f"{user[0]}:{user[1]}",
        "Env": [f"{k}={v}" for k, v in request.env.items()],
        "Labels": {CALLER_LABEL: identity.label()},
        "NetworkDisabled": request.network == "none",
        "HostConfig": host_config,
    }


STOPPED_STATES = ("exited", "dead")


def running_of(containers: list[JsonObject], label: str) -> int:
    """The count of the containers with the label gustaw.hostops.caller=`label` that did not stop.

    A container in each other state counts: created, running, paused, restarting, removing, or an unknown state.
    """
    count = 0
    for container in containers:
        labels = container.get("Labels")
        if (isinstance(labels, dict) and labels.get(CALLER_LABEL) == label
                and container.get("State") not in STOPPED_STATES):
            count += 1
    return count


class ContainerRunner:
    """Run the containers of run-container.

    The Docker Engine counts the running containers of a caller (RUN_CONCURRENT_MAX). The lock of each caller
    keeps two requests of one caller from both passing the count before the start. The start lock keeps
    the check of the writable mounts and the start together: no other container of hostops can start between them.
    """

    def __init__(self, engine: DockerEngine, exporter: ImageExporter,
                 start_timer: Callable[[float, Callable[[], None]], Callable[[], None]] | None = None) -> None:
        self._engine = engine
        self._exporter = exporter
        self._locks: dict[str, threading.Lock] = {}
        self._locks_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._start_timer = start_timer or _thread_timer

    def _caller_lock(self, label: str) -> threading.Lock:
        with self._locks_lock:
            return self._locks.setdefault(label, threading.Lock())

    def _check_sources(self, request: RunRequest, containers: list[JsonObject]) -> None:
        """Refuse a host source that a container can write, or a parent of it (DESIGN 6.1.3).

        A container with such a mount can put a link in place of the source after the check.
        """
        mounts = mounts_of(containers)
        for mount in request.mounts:
            if mount.image_id is None and writable_mount(mounts, [mount.source]) is not None:
                raise Refused("a container has a writable mount of a mount source or of a parent of it")

    def remove_leftovers(self) -> int:
        """Remove each container of a former run of hostops (label gustaw.hostops.caller)."""
        count = 0
        for container in self._engine.list_containers():
            labels = container.get("Labels")
            cid = container.get("Id")
            if isinstance(labels, dict) and CALLER_LABEL in labels and isinstance(cid, str):
                self._engine.remove_container(cid)
                count += 1
        return count

    def run(self, request: RunRequest, identity: Identity, user: tuple[int, int], conn: Connection) -> int:
        """Run the checked request. Send stdout and stderr frames. Give the exit code; the caller sends the last line."""
        label = identity.label()
        files: dict[str, Path] = {}       # the full image ID -> its tar file: one export for each image
        sources: dict[str, Path] = {}     # the image ID of a mount source (it can be a prefix) -> the tar file
        container_id: str | None = None
        cancel_timer: Callable[[], None] | None = None
        try:
            self._ensure_image(request.image)
            for mount in request.mounts:
                image_id = mount.image_id
                if image_id is not None and image_id not in sources:
                    found = self._engine.inspect_image(image_id)
                    full_id = found.get("Id") if found is not None else None
                    if not isinstance(full_id, str) or not full_id:
                        raise Refused("the image of an image mount does not exist")
                    if full_id not in files:
                        files[full_id] = self._exporter.export(full_id)
                    sources[image_id] = files[full_id]
            with self._caller_lock(label), self._start_lock:
                containers = self._engine.list_containers()
                if running_of(containers, label) >= RUN_CONCURRENT_MAX:
                    raise Refused("the caller runs RUN_CONCURRENT_MAX containers already")
                self._check_sources(request, containers)
                container_id = self._engine.create_container(create_body(request, identity, user, sources))
                output = self._engine.attach_output(container_id)
                self._engine.start_container(container_id)
            started = container_id
            cancel_timer = self._start_timer(float(request.timeout_s), lambda: self._kill(started))
            conn.watch_close()
            closed = threading.Thread(target=self._kill_when_gone, args=(conn, started), daemon=True)
            closed.start()
            for stream, data in output:
                conn.send(frame(stream, data))
            return self._engine.wait_container(container_id)
        except EngineError as exc:
            raise Failed(str(exc)) from None
        finally:
            if cancel_timer is not None:
                cancel_timer()
            if container_id is not None:
                try:
                    self._engine.remove_container(container_id)
                except EngineError:
                    pass
            for path in files.values():
                self._exporter.delete(path)

    def _ensure_image(self, image: str) -> None:
        """Pull an image of the granted repository that is not on the host."""
        if self._engine.inspect_image(image) is None:
            self._engine.pull_image(image)
            if self._engine.inspect_image(image) is None:
                raise Failed("the image is not available after the pull")

    def _kill(self, container_id: str) -> None:
        try:
            self._engine.kill_container(container_id)
        except EngineError:
            pass

    def _kill_when_gone(self, conn: Connection, container_id: str) -> None:
        conn.wait_gone(None)
        self._kill(container_id)


def _thread_timer(seconds: float, action: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()
    return timer.cancel
