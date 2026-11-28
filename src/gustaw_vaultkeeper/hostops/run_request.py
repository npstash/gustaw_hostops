"""The request of run-container and its check against one grant entry (DESIGN 6.1.3 and 7.4)."""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from gustaw_vaultkeeper.constants import CONTAINERD_SOCKET, DOCKER_SOCKET, RUN_TIMEOUT_DEFAULT
from gustaw_vaultkeeper.grants import RunGrant, is_clean_absolute
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import InvalidRequest, Refused, text, text_list, text_map

FIELDS = {"image", "user", "network", "env", "tmpfs", "mounts", "args", "timeout_s", "labels"}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REPOSITORY = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,254}")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
IMAGE_ID = re.compile(r"(sha256:)?[0-9a-f]{12,64}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
IMAGE_SOURCE = "image:"

RUN = "/run"
SOCKETS = (DOCKER_SOCKET, CONTAINERD_SOCKET)
FORBIDDEN_NETWORKS = ("host",)


@dataclass(frozen=True)
class MountRequest:
    source: str          # a host path, or image:<id>
    target: str
    mode: str            # "ro" or "rw"

    @property
    def image_id(self) -> str | None:
        return self.source[len(IMAGE_SOURCE):] if self.source.startswith(IMAGE_SOURCE) else None


@dataclass(frozen=True)
class RunRequest:
    image: str                           # the reference of the request: <repository>[:<tag>][@<digest>]
    repository: str
    user: tuple[int, int | None] | None
    network: str
    env: Mapping[str, str]
    tmpfs: tuple[str, ...]
    mounts: tuple[MountRequest, ...]
    args: tuple[str, ...]
    timeout_s: int

    def power(self) -> dict[str, object]:
        """The power arguments, for the audit line. Never the env values."""
        return {"image": self.image, "user": _user_text(self.user), "network": self.network,
                "mounts": [{"source": m.source, "mode": m.mode} for m in self.mounts], "timeout_s": self.timeout_s}


def _user_text(user: tuple[int, int | None] | None) -> str | None:
    if user is None:
        return None
    return f"{user[0]}:{user[1]}" if user[1] is not None else str(user[0])


def repository_of(image: str) -> str:
    """The repository of an image reference. InvalidRequest if the reference is not valid."""
    name, _, digest = image.partition("@")
    if digest and not DIGEST.fullmatch(digest):
        raise InvalidRequest("the digest of image is not valid")
    head, _, last = name.rpartition("/")
    repository = name
    if ":" in last:
        last, _, tag = last.partition(":")
        if not TAG.fullmatch(tag):
            raise InvalidRequest("the tag of image is not valid")
        repository = f"{head}/{last}" if head else last
    if not REPOSITORY.fullmatch(repository) or "//" in repository or repository.endswith("/"):
        raise InvalidRequest("the repository of image is not valid")
    return repository


def _parse_user(value: object) -> tuple[int, int | None] | None:
    if value is None:
        return None
    text_value = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    uid, sep, gid = text_value.partition(":")
    if not uid.isdigit() or (sep and not gid.isdigit()):
        raise InvalidRequest("user must be <uid>[:<gid>]")
    return int(uid), int(gid) if sep else None


def _target(value: str, what: str) -> str:
    if not is_clean_absolute(value) or value == "/":
        raise InvalidRequest(f"{what} must be an absolute normalized path that is not /")
    return value


def parse_run_request(request: Mapping[str, object]) -> RunRequest:
    """The run-container request. Labels are ignored. Each other unknown field is an error."""
    unknown = sorted(set(request) - FIELDS - {"op"})
    if unknown:
        raise InvalidRequest(f"unknown fields: {', '.join(unknown)}")
    image = text(request, "image")
    repository = repository_of(image)
    network = request.get("network", "none")
    if not isinstance(network, str) or not network:
        raise InvalidRequest("network must be a text")
    env = text_map(request, "env")
    if not all(ENV_NAME.fullmatch(k) for k in env):
        raise InvalidRequest("an env name is not valid")
    tmpfs = tuple(_target(p, "a tmpfs path") for p in text_list(request, "tmpfs", required=False))
    raw_mounts = request.get("mounts", [])
    if not isinstance(raw_mounts, list):
        raise InvalidRequest("mounts must be a list")
    mounts: list[MountRequest] = []
    for item in raw_mounts:
        if not isinstance(item, dict) or not set(item) <= {"source", "target", "mode"}:
            raise InvalidRequest("a mount has the fields source, target and mode")
        source, target, mode = item.get("source"), item.get("target"), item.get("mode", "ro")
        if not isinstance(source, str) or not isinstance(target, str) or mode not in ("ro", "rw"):
            raise InvalidRequest("a mount needs a source, a target and the mode ro or rw")
        if source.startswith(IMAGE_SOURCE):
            if not IMAGE_ID.fullmatch(source[len(IMAGE_SOURCE):]):
                raise InvalidRequest("an image mount source must be image:<image ID>")
        elif not is_clean_absolute(source):
            raise InvalidRequest("a mount source must be an absolute normalized path")
        mounts.append(MountRequest(source, _target(target, "a mount target"), str(mode)))
    targets = [m.target for m in mounts] + list(tmpfs)
    if len(set(targets)) != len(targets):
        raise InvalidRequest("two mounts have the same target")
    raw_args = request.get("args", [])
    if not isinstance(raw_args, list) or not all(isinstance(a, str) and "\0" not in a for a in raw_args):
        raise InvalidRequest("args must be a list of texts")
    args = tuple(str(a) for a in raw_args)
    timeout = request.get("timeout_s", RUN_TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise InvalidRequest("timeout_s must be a positive integer")
    return RunRequest(image, repository, _parse_user(request.get("user")), network, env, tmpfs, tuple(mounts),
                      args, timeout)


class SourceCheck:
    """The check of the host mount sources of run-container against /run (DESIGN 6.1.3)."""

    def __init__(self, root_bind_unsafe: bool, realpath: Callable[[str], str] = os.path.realpath) -> None:
        self.root_bind_unsafe = root_bind_unsafe
        self._realpath = realpath

    @classmethod
    def at_start(cls, stat: Callable[[str], os.stat_result] = os.stat, realpath: Callable[[str], str] = os.path.realpath,
                 sockets: tuple[str, ...] = SOCKETS) -> SourceCheck:
        """Find out once if a bind of / can show /run or a socket. Then refuse the source /."""
        unsafe = False
        if stat("/").st_dev == stat(RUN).st_dev:
            print("hostops: warning: /run is not a separate mount: the mount source / is refused", file=sys.stderr)
            unsafe = True
        for socket_path in sockets:
            if not _under_run(realpath(socket_path)):
                print(f"hostops: warning: {socket_path} is not under /run: the mount source / is refused", file=sys.stderr)
                unsafe = True
        return cls(unsafe, realpath)

    def check(self, request: RunRequest) -> None:
        """Refuse a host mount source in /run, and / if root_bind_unsafe. Do it after the grant check."""
        for mount in request.mounts:
            if mount.image_id is not None:
                continue
            real = self._realpath(mount.source)
            if _under_run(real):
                raise Refused(f"the mount source {mount.source} is in /run")
            if real == "/" and self.root_bind_unsafe:
                raise Refused("the mount source / is refused: /run is not a separate mount, or a socket is not under /run")


def _under_run(path: str) -> bool:
    return path == RUN or path.startswith(RUN + "/")


def check_fixed(request: RunRequest) -> None:
    """The fixed constraints that no grant changes (DESIGN 6.1.3). Refused."""
    if request.network in FORBIDDEN_NETWORKS or request.network.startswith("container:"):
        raise Refused("the network namespace of the host or of another container is never allowed")
    if request.user is not None and (request.user[0] == 0 or request.user[1] == 0):
        raise Refused("a container never runs as root")


def _user(request: RunRequest, entry: RunGrant, identity: Identity) -> tuple[int, int] | None:
    """The user of the container if `entry` allows the user of the request, else None. Never root."""
    caller = (identity.uid, identity.gid)
    if request.user is None:
        resolved: tuple[int, int] | None = caller
    elif request.user[0] == caller[0] and request.user[1] in (None, caller[1]):
        resolved = caller
    elif entry.user is not None and request.user[0] == entry.user[0] and request.user[1] == entry.user[1]:
        resolved = (entry.user[0], entry.user[1] if entry.user[1] is not None else caller[1])
    else:
        resolved = None
    if resolved is None or resolved[0] == 0 or resolved[1] == 0:
        return None
    return resolved


def _mount_allowed(mount: MountRequest, entry: RunGrant) -> bool:
    wanted = "image:*" if mount.image_id is not None else mount.source
    if mount.image_id is not None and mount.mode != "ro":
        return False
    return any(g.source == wanted and (g.mode == mount.mode or (g.mode == "rw" and mount.mode == "ro"))
               for g in entry.mounts)


def covering_entry(request: RunRequest, entries: list[RunGrant], identity: Identity) -> tuple[RunGrant, tuple[int, int]]:
    """The first single entry that covers each power argument, and the user. Entries never combine."""
    check_fixed(request)
    for entry in entries:
        user = _user(request, entry, identity)
        if (user is not None and entry.image == request.repository and request.network in entry.networks
                and all(_mount_allowed(m, entry) for m in request.mounts)
                and request.timeout_s <= entry.max_timeout_s):
            return entry, user
    raise Refused("no single grant entry covers the request")
