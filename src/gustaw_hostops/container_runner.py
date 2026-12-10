"""Container runner: containers.run with the fixed constraints."""
from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from peercred_rpc import Caller, Failed, NotGranted, PathGuard, PathKind, Stream

from gustaw_hostops.constants import CALLER_LABEL, RUN_CONCURRENT_MAX, RUN_CPUS_MAX, RUN_MEMORY_MAX, RUN_PIDS_MAX
from gustaw_hostops.docker_engine import DockerEngine, EngineError, JsonObject
from gustaw_hostops.image_exporter import ImageExporter
from gustaw_hostops.run_request import RunRequest

TMPFS_OPTIONS = "rw,nosuid,nodev"
NANO_CPUS = RUN_CPUS_MAX * 1_000_000_000


def caller_label(caller: Caller) -> str:
    """The value of the label gustaw.hostops.caller: <service>@<deploy folder>."""
    return f"{caller.service}@{caller.deploy_folder}"


def create_body(request: RunRequest, label: str, user: tuple[int, int], image_files: dict[str, Path]) -> JsonObject:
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
        "Labels": {CALLER_LABEL: label},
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
    """Run the containers of containers.run.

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

    @staticmethod
    def _check_sources(request: RunRequest, paths: PathGuard) -> None:
        """Refuse a host source that is a link, that another user can write, or that a container can write.

        A container with a writable mount of the source or of a parent of it can put a link in place of the source
        after the check. A missing source is no refusal: the Docker Engine refuses it. The check reads the mounts
        from the Docker Engine, not from a cache: a container that hostops started a moment before counts too.
        """
        for mount in request.mounts:
            if mount.image_id is None:
                paths.check(mount.source, kind=PathKind.FILE_OR_FOLDER, missing_ok=True, fresh=True)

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

    def run(self, request: RunRequest, label: str, user: tuple[int, int], stream: Stream, paths: PathGuard) -> int:
        """Run the checked request of the caller `label`. Send stdout and stderr to `stream`. Give the exit code.

        `paths` checks the host mount sources.
        """
        finished = threading.Event()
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
                        raise NotGranted("the image of an image mount does not exist")
                    if full_id not in files:
                        files[full_id] = self._exporter.export(full_id)
                    sources[image_id] = files[full_id]
            with self._caller_lock(label), self._start_lock:
                containers = self._engine.list_containers()
                if running_of(containers, label) >= RUN_CONCURRENT_MAX:
                    raise NotGranted("the caller runs RUN_CONCURRENT_MAX containers already")
                self._check_sources(request, paths)
                container_id = self._engine.create_container(create_body(request, label, user, sources))
                output = self._engine.attach_output(container_id)
                self._engine.start_container(container_id)
            started = container_id
            cancel_timer = self._start_timer(float(request.timeout_s), lambda: self._kill(started))
            closed = threading.Thread(target=self._kill_when_gone, args=(stream, started, finished), daemon=True)
            closed.start()
            for name, data in output:
                stream.send(name, data)
            return self._engine.wait_container(container_id)
        except EngineError as exc:
            raise Failed(str(exc)) from None
        finally:
            finished.set()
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

    def _kill_when_gone(self, stream: Stream, container_id: str, finished: threading.Event) -> None:
        stream.wait_closed(None)
        if not finished.is_set():
            self._kill(container_id)


def _thread_timer(seconds: float, action: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()
    return timer.cancel
