"""Peer identification: the identity of the caller of a connection (DESIGN 7.1)."""
from __future__ import annotations

import os
import re
import select
import socket
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import PurePosixPath

from gustaw_vaultkeeper.constants import CALLER_LABEL, COMPOSE_FOLDER_LABEL, COMPOSE_SERVICE_LABEL
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.identity import ContainerInfo, Identity
from gustaw_vaultkeeper.protocol import Refused

SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77)   # Linux 6.5 and later
DOCKER_SCOPE = re.compile(r"0::/system\.slice/docker-([0-9a-f]{64})\.scope")
NO_NEW_PRIVILEGES = "no-new-privileges"
TRUE_VALUES = frozenset({"", "1", "t", "T", "true", "TRUE", "True"})   # the true values of Go strconv.ParseBool


@dataclass(frozen=True)
class PeerCredentials:
    pid: int
    uid: int
    gid: int
    pidfd: int


class PeerSource(ABC):
    """What the kernel tells about the peer of a connection."""

    @abstractmethod
    def credentials(self, conn: socket.socket) -> PeerCredentials:
        """PID, UID, GID and a pidfd of the peer. Raise Refused if the kernel does not give them."""

    @abstractmethod
    def cgroup(self, pid: int) -> str:
        """The content of /proc/<pid>/cgroup. Raise Refused if it cannot be read."""

    @abstractmethod
    def alive(self, pidfd: int) -> bool:
        """True if the process of the pidfd did not stop."""

    @abstractmethod
    def release(self, peer: PeerCredentials) -> None:
        """Close the pidfd."""


class LinuxPeerSource(PeerSource):
    def credentials(self, conn: socket.socket) -> PeerCredentials:
        try:
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            pid, uid, gid = struct.unpack("3i", raw)
            pidfd = conn.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
        except OSError as exc:
            raise Refused(f"no peer credentials: {exc}") from None
        if pid <= 0 or pidfd < 0:
            if pidfd >= 0:
                os.close(pidfd)
            raise Refused("no peer process")
        return PeerCredentials(pid, uid, gid, pidfd)

    def cgroup(self, pid: int) -> str:
        try:
            with open(f"/proc/{pid}/cgroup", encoding="utf-8") as file:
                return file.read(4096)
        except (OSError, UnicodeDecodeError) as exc:
            raise Refused(f"the cgroup of the peer cannot be read: {exc}") from None

    def alive(self, pidfd: int) -> bool:
        # A pidfd is readable when its process stopped.
        poller = select.poll()
        poller.register(pidfd, select.POLLIN)
        return not poller.poll(0)

    def release(self, peer: PeerCredentials) -> None:
        try:
            os.close(peer.pidfd)
        except OSError:
            pass


def container_id_of(cgroup: str) -> str:
    """The container ID of a cgroup file with exactly the line 0::/system.slice/docker-<64 hex>.scope."""
    lines = cgroup.splitlines()
    match = DOCKER_SCOPE.fullmatch(lines[0]) if len(lines) == 1 else None
    if match is None:
        raise Refused("the peer is not in the cgroup of a Docker container")
    return match.group(1)


def _labels(inspect: dict[str, object]) -> dict[str, str]:
    config = inspect.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if not isinstance(labels, dict):
        return {}
    return {str(k): v for k, v in labels.items() if isinstance(v, str)}


def _is_root(name: str) -> bool:
    name = name.strip()
    return name == "root" or (name.isdigit() and int(name) == 0)


def runs_as_root(user: object) -> bool:
    """True if the Config.User of a container gives UID 0 or GID 0: an empty user, "0" or "root" as user or group."""
    if not isinstance(user, str):
        return True
    name, _, group = user.partition(":")
    return name.strip() == "" or _is_root(name) or _is_root(group)


def adds_root_group(groups: object) -> bool:
    """True if HostConfig.GroupAdd gives the group 0 or "root"."""
    if groups is None:
        return False
    if not isinstance(groups, list):
        return True
    return any(not isinstance(g, str) or _is_root(g) for g in groups)


def _no_new_privileges(options: object) -> bool:
    """True if HostConfig.SecurityOpt sets no-new-privileges, in each form that Docker reads as true."""
    if not isinstance(options, list):
        return False
    for option in options:
        if not isinstance(option, str):
            continue
        name, _, value = option.replace("=", ":", 1).partition(":")
        if name == NO_NEW_PRIVILEGES and value in TRUE_VALUES:
            return True
    return False


def keeps_privileges(host: dict[str, object]) -> bool:
    """True if the container has neither no-new-privileges nor CapDrop ALL: a process can get privileges."""
    cap_drop = host.get("CapDrop")
    drops_all = isinstance(cap_drop, list) and "ALL" in cap_drop
    return not drops_all and not _no_new_privileges(host.get("SecurityOpt"))


def container_info(container_id: str, inspect: dict[str, object] | None) -> ContainerInfo:
    """The facts of a caller container, or Refused (DESIGN 7.1 steps 4 and 5)."""
    if inspect is None or inspect.get("Id") != container_id:
        raise Refused("the container does not exist")
    state = inspect.get("State")
    if not isinstance(state, dict) or state.get("Running") is not True:
        raise Refused("the container does not run")
    host = inspect.get("HostConfig")
    if not isinstance(host, dict) or host.get("ReadonlyRootfs") is not True:
        raise Refused("the container has a writable root filesystem")
    config = inspect.get("Config")
    if runs_as_root(config.get("User") if isinstance(config, dict) else None):
        raise Refused("the container runs as root")
    if adds_root_group(host.get("GroupAdd")):
        raise Refused("the container runs as root")
    if keeps_privileges({str(k): v for k, v in host.items()}):
        raise Refused("the container has neither no-new-privileges nor CapDrop ALL")
    labels = _labels(inspect)
    if CALLER_LABEL in labels:
        raise Refused("hostops created the container")
    folder, service = labels.get(COMPOSE_FOLDER_LABEL, ""), labels.get(COMPOSE_SERVICE_LABEL, "")
    if not folder or not service or not PurePosixPath(folder).is_absolute():
        raise Refused("the container has no compose labels")
    image = inspect.get("Image")
    return ContainerInfo(container_id, image if isinstance(image, str) else "", folder, service)


class PeerIdentification:
    def __init__(self, source: PeerSource, engine: DockerEngine, state: DockerState) -> None:
        self._source = source
        self._engine = engine
        self._state = state

    def identify(self, conn: socket.socket) -> Identity:
        """The identity of the peer of `conn`, or Refused."""
        peer = self._source.credentials(conn)
        try:
            if peer.uid == 0 or peer.gid == 0:
                raise Refused("the peer process runs as root")
            container_id = container_id_of(self._source.cgroup(peer.pid))
            if not self._source.alive(peer.pidfd):
                raise Refused("the peer process stopped")      # the PID can belong to another process now
            return Identity(self._container(container_id), peer.uid, peer.gid)
        finally:
            self._source.release(peer)

    def _container(self, container_id: str) -> ContainerInfo:
        cached = self._state.identity(container_id)
        if cached is not None:
            return cached
        generation = self._state.generation()
        try:
            inspect = self._engine.inspect_container(container_id)
        except EngineError as exc:
            raise Refused(f"the container cannot be inspected: {exc}") from None
        info = container_info(container_id, inspect)
        self._state.remember(info, generation)
        return info
