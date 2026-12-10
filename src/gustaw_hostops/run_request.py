"""The request of containers.run, its grant entries and the check of a request against one grant entry."""
from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from peercred_rpc import Caller, GrantEntry, InvalidGrant, InvalidParams, NotGranted, Params, is_clean_absolute

from gustaw_hostops.constants import CONTAINERD_SOCKET, DOCKER_SOCKET, RUN_TIMEOUT_DEFAULT

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REPOSITORY = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,254}")
TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
IMAGE_ID = re.compile(r"(sha256:)?[0-9a-f]{12,64}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
USER = r"[0-9]+:[0-9]+"
IMAGE_SOURCE = "image:"
IMAGE_GRANT = "image:*"
MODES = ("ro", "rw")

RUN = "/run"
SOCKETS = (DOCKER_SOCKET, CONTAINERD_SOCKET)
FORBIDDEN_NETWORKS = ("host",)


# -- grant entries ------------------------------------------------------------------------------

@dataclass(frozen=True)
class MountGrant:
    source: str
    mode: str                     # "ro" or "rw"


@dataclass(frozen=True)
class RunGrant:
    """One grant entry of containers.run."""

    image: str
    user: tuple[int, int | None] | None
    networks: tuple[str, ...]
    mounts: tuple[MountGrant, ...]
    max_timeout_s: int


def parse_grant_user(value: object) -> tuple[int, int | None]:
    """A user "<uid>[:<gid>]" of a grant entry. Root (UID 0 or GID 0) is never valid."""
    text = str(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    uid_text, _, gid_text = text.partition(":")
    if not uid_text.isdigit() or (gid_text and not gid_text.isdigit()) or (":" in text and not gid_text):
        raise InvalidGrant("user must be <uid>[:<gid>]")
    uid, gid = int(uid_text), int(gid_text) if gid_text else None
    if uid == 0 or gid == 0:
        raise InvalidGrant("user must not be root")
    return uid, gid


def parse_run_grant(value: GrantEntry) -> RunGrant:
    """A grant entry of containers.run. Raise InvalidGrant."""
    if not set(value) <= {"image", "user", "networks", "mounts", "max_timeout_s"}:
        raise InvalidGrant("a containers.run entry has unknown fields")
    image = value.get("image")
    if not isinstance(image, str) or not image or "@" in image or ":" in image.rpartition("/")[2]:
        raise InvalidGrant("image must be a repository without tag and digest")
    user = parse_grant_user(value["user"]) if value.get("user") is not None else None
    networks = value.get("networks")
    if not isinstance(networks, list) or not all(isinstance(n, str) and n for n in networks):
        raise InvalidGrant("networks must be a list of texts")
    mounts: list[MountGrant] = []
    raw_mounts = value.get("mounts", [])
    if not isinstance(raw_mounts, list):
        raise InvalidGrant("mounts must be a list")
    for mount in raw_mounts:
        if not isinstance(mount, dict) or set(mount) != {"source", "mode"}:
            raise InvalidGrant("a mount must have exactly the fields source and mode")
        source, mode = mount["source"], mount["mode"]
        if mode not in MODES or not isinstance(source, str):
            raise InvalidGrant("a mount needs a source and the mode ro or rw")
        if source != IMAGE_GRANT and not is_clean_absolute(source):
            raise InvalidGrant("a mount source must be an absolute normalized path or image:*")
        mounts.append(MountGrant(source, str(mode)))
    timeout = value.get("max_timeout_s")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise InvalidGrant("max_timeout_s must be a positive integer")
    return RunGrant(image, user, tuple(str(n) for n in networks), tuple(mounts), timeout)


# -- the request --------------------------------------------------------------------------------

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
    user: tuple[int, int] | None
    network: str
    env: Mapping[str, str]
    tmpfs: tuple[str, ...]
    mounts: tuple[MountRequest, ...]
    args: tuple[str, ...]
    timeout_s: int

    def power(self) -> dict[str, object]:
        """The power arguments, for the audit line. Never the env values."""
        return {"image": self.image, "user": f"{self.user[0]}:{self.user[1]}" if self.user is not None else None,
                "network": self.network, "mounts": [{"source": m.source, "mode": m.mode} for m in self.mounts],
                "timeout_s": self.timeout_s}


def repository_of(image: str) -> str:
    """The repository of an image reference. InvalidParams if the reference is not valid."""
    name, _, digest = image.partition("@")
    if digest and not DIGEST.fullmatch(digest):
        raise InvalidParams("the digest of image is not valid")
    head, _, last = name.rpartition("/")
    repository = name
    if ":" in last:
        last, _, tag = last.partition(":")
        if not TAG.fullmatch(tag):
            raise InvalidParams("the tag of image is not valid")
        repository = f"{head}/{last}" if head else last
    if not REPOSITORY.fullmatch(repository) or "//" in repository or repository.endswith("/"):
        raise InvalidParams("the repository of image is not valid")
    return repository


def _target(value: str, what: str) -> str:
    if not is_clean_absolute(value) or value == "/":
        raise InvalidParams(f"{what} must be an absolute normalized path that is not /")
    return value


def _mounts(value: object) -> tuple[MountRequest, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise InvalidParams("mounts must be a list")
    mounts: list[MountRequest] = []
    for item in value:
        if not isinstance(item, dict) or not set(item) <= {"source", "target", "mode"}:
            raise InvalidParams("a mount has the fields source, target and mode")
        source, target, mode = item.get("source"), item.get("target"), item.get("mode", "ro")
        if not isinstance(source, str) or not isinstance(target, str) or mode not in MODES:
            raise InvalidParams("a mount needs a source, a target and the mode ro or rw")
        if source.startswith(IMAGE_SOURCE):
            if not IMAGE_ID.fullmatch(source[len(IMAGE_SOURCE):]):
                raise InvalidParams("an image mount source must be image:<image ID>")
        elif not is_clean_absolute(source):
            raise InvalidParams("a mount source must be an absolute normalized path")
        mounts.append(MountRequest(source, _target(target, "a mount target"), str(mode)))
    return tuple(mounts)


def _args(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(a, str) and "\0" not in a for a in value):
        raise InvalidParams("args must be a list of texts")
    return tuple(str(a) for a in value)


def parse_run_request(params: Params) -> RunRequest:
    """The parameters of containers.run. Each unknown parameter is an error of the server."""
    image = params.text("image")
    repository = repository_of(image)
    user_text = params.optional_text("user", pattern=USER)
    user = (int(user_text.partition(":")[0]), int(user_text.partition(":")[2])) if user_text is not None else None
    network = params.optional_text("network") or "none"
    env = params.text_map("env")
    if not all(ENV_NAME.fullmatch(k) for k in env):
        raise InvalidParams("an env name is not valid")
    tmpfs = tuple(_target(p, "a tmpfs path") for p in params.text_list("tmpfs", required=False))
    mounts = _mounts(params.value("mounts"))
    targets = [m.target for m in mounts] + list(tmpfs)
    if len(set(targets)) != len(targets):
        raise InvalidParams("two mounts have the same target")
    args = _args(params.value("args"))
    timeout = params.optional_integer("timeout_s", minimum=1)
    return RunRequest(image, repository, user, network, env, tmpfs, mounts, args,
                      RUN_TIMEOUT_DEFAULT if timeout is None else timeout)


# -- checks -------------------------------------------------------------------------------------

class SourceCheck:
    """The check of the host mount sources of containers.run against /run."""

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
                raise NotGranted(f"the mount source {mount.source} is in /run")
            if real == "/" and self.root_bind_unsafe:
                raise NotGranted("the mount source / is refused: /run is not a separate mount, or a socket is not under /run")


def _under_run(path: str) -> bool:
    return path == RUN or path.startswith(RUN + "/")


def check_fixed(request: RunRequest) -> None:
    """The fixed constraints that no grant changes. NotGranted."""
    if request.network in FORBIDDEN_NETWORKS or request.network.startswith("container:"):
        raise NotGranted("the network namespace of the host or of another container is never allowed")
    if request.user is not None and (request.user[0] == 0 or request.user[1] == 0):
        raise NotGranted("a container never runs as root")


def _user(request: RunRequest, entry: RunGrant, caller: Caller) -> tuple[int, int] | None:
    """The user of the container if `entry` allows the user of the request, else None. Never root."""
    own = (caller.uid, caller.gid)
    if request.user is None or request.user == own:
        resolved: tuple[int, int] | None = own
    elif entry.user is not None and request.user[0] == entry.user[0] and request.user[1] == (
            entry.user[1] if entry.user[1] is not None else own[1]):
        resolved = request.user
    else:
        resolved = None
    if resolved is None or resolved[0] == 0 or resolved[1] == 0:
        return None
    return resolved


def _mount_allowed(mount: MountRequest, entry: RunGrant) -> bool:
    wanted = IMAGE_GRANT if mount.image_id is not None else mount.source
    if mount.image_id is not None and mount.mode != "ro":
        return False
    return any(g.source == wanted and (g.mode == mount.mode or (g.mode == "rw" and mount.mode == "ro"))
               for g in entry.mounts)


def covering_entry(request: RunRequest, entries: Sequence[RunGrant], caller: Caller) -> tuple[RunGrant, tuple[int, int]]:
    """The first single entry that covers each power argument, and the user. Entries never combine."""
    check_fixed(request)
    for entry in entries:
        user = _user(request, entry, caller)
        if (user is not None and entry.image == request.repository and request.network in entry.networks
                and all(_mount_allowed(m, entry) for m in request.mounts)
                and request.timeout_s <= entry.max_timeout_s):
            return entry, user
    raise NotGranted("no single grant entry covers the request")
