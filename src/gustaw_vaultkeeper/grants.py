"""Grants loader: find, check and read the grants files of a caller (DESIGN 7.2 and 8.1)."""
from __future__ import annotations

import grp
import os
import posixpath
import pwd
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import yaml

from gustaw_vaultkeeper.constants import GRANTS_FILE_SIZE_MAX
from gustaw_vaultkeeper.docker_engine import EngineError
from gustaw_vaultkeeper.docker_state import DockerState, Mount
from gustaw_vaultkeeper.protocol import Refused


def group_has_other_users(gid: int, owner: int) -> bool:
    """True if a user other than `owner` is in the group `gid`: as a member or with it as primary group.

    An unknown group or owner counts as a group with other users.
    """
    try:
        group = grp.getgrgid(gid)
        name = pwd.getpwuid(owner).pw_name
    except KeyError:
        return True
    if any(member != name for member in group.gr_mem):
        return True
    return any(user.pw_gid == gid and user.pw_uid != owner for user in pwd.getpwall())


def writable_by_others(info: os.stat_result) -> bool:
    """True if a user other than the owner of the file can write it: write for others, or for a shared group."""
    if info.st_mode & stat.S_IWOTH:
        return True
    return bool(info.st_mode & stat.S_IWGRP) and group_has_other_users(info.st_gid, info.st_uid)


@dataclass(frozen=True)
class MountGrant:
    source: str
    mode: str                     # "ro" or "rw"


@dataclass(frozen=True)
class RunGrant:
    """One run-container entry."""

    image: str
    user: tuple[int, int | None] | None
    networks: tuple[str, ...]
    mounts: tuple[MountGrant, ...]
    max_timeout_s: int


Entry = dict[str, str]
EntryParser = Callable[[object], Entry | RunGrant]


@dataclass
class Grants:
    """The grants of one caller for one daemon: the base file and the override file together."""

    flags: set[str] = field(default_factory=set)                    # operations without power arguments
    entries: dict[str, list[Entry]] = field(default_factory=dict)   # operations with text entries
    runs: list[RunGrant] = field(default_factory=list)              # run-container

    def allows(self, op: str) -> bool:
        return op in self.flags

    def of(self, op: str) -> list[Entry]:
        return self.entries.get(op, [])


class GrantsError(Exception):
    """A grants file is not valid."""


# -- entry formats --------------------------------------------------------------------------

def text_entry(*keys: str, absolute: tuple[str, ...] = ()) -> EntryParser:
    """An entry with exactly these text fields. The fields in `absolute` are absolute normalized paths."""
    def parse(value: object) -> Entry:
        if not isinstance(value, dict) or set(value) != set(keys):
            raise GrantsError(f"an entry must have exactly the fields {', '.join(keys)}")
        entry: Entry = {}
        for key in keys:
            item = value[key]
            if not isinstance(item, str) or not item:
                raise GrantsError(f"{key} must be a text that is not empty")
            if key in absolute and not is_clean_absolute(item):
                raise GrantsError(f"{key} must be an absolute normalized path")
            entry[key] = item
        return entry
    return parse


def is_clean_absolute(path: str) -> bool:
    return path.startswith("/") and posixpath.normpath(path) == path and "\0" not in path


def parse_user(value: object) -> tuple[int, int | None]:
    """A user "<uid>[:<gid>]". Root (UID 0 or GID 0) is never valid."""
    text = str(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    uid_text, _, gid_text = text.partition(":")
    if not uid_text.isdigit() or (gid_text and not gid_text.isdigit()) or (":" in text and not gid_text):
        raise GrantsError("user must be <uid>[:<gid>]")
    uid, gid = int(uid_text), int(gid_text) if gid_text else None
    if uid == 0 or gid == 0:
        raise GrantsError("user must not be root")
    return uid, gid


def run_entry(value: object) -> RunGrant:
    if not isinstance(value, dict) or not set(value) <= {"image", "user", "networks", "mounts", "max_timeout_s"}:
        raise GrantsError("a run-container entry has unknown fields")
    image = value.get("image")
    if not isinstance(image, str) or not image or "@" in image or ":" in image.rpartition("/")[2]:
        raise GrantsError("image must be a repository without tag and digest")
    user = parse_user(value["user"]) if value.get("user") is not None else None
    networks = value.get("networks")
    if not isinstance(networks, list) or not all(isinstance(n, str) and n for n in networks):
        raise GrantsError("networks must be a list of texts")
    mounts: list[MountGrant] = []
    raw_mounts = value.get("mounts", [])
    if not isinstance(raw_mounts, list):
        raise GrantsError("mounts must be a list")
    for mount in raw_mounts:
        if not isinstance(mount, dict) or set(mount) != {"source", "mode"}:
            raise GrantsError("a mount must have exactly the fields source and mode")
        source, mode = mount["source"], mount["mode"]
        if mode not in ("ro", "rw") or not isinstance(source, str):
            raise GrantsError("a mount needs a source and the mode ro or rw")
        if source != "image:*" and not is_clean_absolute(source):
            raise GrantsError("a mount source must be an absolute normalized path or image:*")
        mounts.append(MountGrant(source, str(mode)))
    timeout = value.get("max_timeout_s")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise GrantsError("max_timeout_s must be a positive integer")
    return RunGrant(image, user, tuple(str(n) for n in networks), tuple(mounts), timeout)


FLAG = None   # an operation without power arguments: its value is {}

HOSTOPS_SCHEMA: Mapping[str, EntryParser | None] = {
    "run-container": run_entry,
    "list-containers": FLAG,
    "list-images": FLAG,
    "watch-containers": text_entry("container"),
    "control-container": text_entry("container"),
    "read-container-file": text_entry("container", "path", absolute=("path",)),
    "update-compose-services": text_entry("project"),
    "run-deploy-script": text_entry("folder", absolute=("folder",)),
    "upgrade-packages": FLAG,
    "autoremove-packages": FLAG,
}

VAULTKEEPER_SCHEMA: Mapping[str, EntryParser | None] = {
    "get": text_entry("vault", "system"),
}


def parse_grants(document: object, schema: Mapping[str, EntryParser | None], into: Grants) -> None:
    """Add the entries of one grants document to `into`. An unknown operation makes the file invalid."""
    if document is None:
        return
    if not isinstance(document, dict):
        raise GrantsError("a grants file must be a mapping")
    for op, value in document.items():
        if not isinstance(op, str) or op not in schema:
            raise GrantsError(f"unknown operation {op!r}")
        parser = schema[op]
        if parser is None:
            if value != {}:
                raise GrantsError(f"{op} takes {{}}")
            into.flags.add(op)
            continue
        if not isinstance(value, list):
            raise GrantsError(f"{op} takes a list of entries")
        for item in value:
            parsed = parser(item)
            if isinstance(parsed, RunGrant):
                into.runs.append(parsed)
            else:
                into.entries.setdefault(op, []).append(parsed)


# -- files ------------------------------------------------------------------------------------

def check_folder(folder: str) -> os.stat_result:
    """The stat of a deploy folder. It must be a folder, not a link, and not writable by a user other than its owner."""
    if not is_clean_absolute(folder):
        raise Refused("the deploy folder is not an absolute normalized path")
    try:
        info = os.lstat(folder)
    except OSError as exc:
        raise Refused(f"the deploy folder cannot be read: {exc.strerror}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused("the deploy folder is not a folder")
    if writable_by_others(info):
        raise Refused("the deploy folder is writable by a user other than its owner")
    return info


def read_checked(path: str, owner: int) -> bytes | None:
    """The content of a grants file, None if it does not exist, or Refused (DESIGN 7.2 step 2)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"a grants file cannot be read: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused("a grants file is not a regular file")
        if info.st_uid != owner:
            raise Refused("a grants file has an owner other than the owner of the deploy folder")
        if writable_by_others(info):
            raise Refused("a grants file is writable by a user other than its owner")
        data = file.read(GRANTS_FILE_SIZE_MAX + 1)
    if len(data) > GRANTS_FILE_SIZE_MAX:
        raise Refused("a grants file is too large")
    return data


def covers(source: str, path: str) -> bool:
    """True if a mount of `source` gives access to `path`: the same path or a parent of it."""
    source = posixpath.normpath(source)
    return source == path or source == "/" or path.startswith(source.rstrip("/") + "/")


def writable_mount(mounts: list[Mount], paths: list[str]) -> Mount | None:
    """A writable mount of one of `paths` or of a parent of it (DESIGN 7.2 step 3).

    The check uses the path and the path with each link resolved. The run-container check uses it too.
    """
    wanted = {posixpath.normpath(p) for p in paths} | {os.path.realpath(p) for p in paths}
    for mount in mounts:
        if mount.writable and any(covers(mount.source, path) for path in wanted):
            return mount
    return None


class GrantsLoader:
    def __init__(self, daemon: str, schema: Mapping[str, EntryParser | None], state: DockerState) -> None:
        self._daemon = daemon
        self._schema = schema
        self._state = state

    def files(self, folder: str) -> list[str]:
        return [posixpath.join(folder, f"{self._daemon}-grants.yaml"),
                posixpath.join(folder, f"{self._daemon}-grants.override.yaml")]

    def load(self, folder: str) -> Grants:
        """The grants of the deploy folder `folder`, or Refused. A changed file takes effect at the next call."""
        info = check_folder(folder)
        files = self.files(folder)
        try:
            mount = writable_mount(self._state.mounts(), [folder, *files])
        except EngineError as exc:
            raise Refused(f"the mounts cannot be listed: {exc}") from None
        if mount is not None:
            raise Refused(f"container {mount.container_id[:12]} has a writable mount of the grants")
        grants = Grants()
        for path in files:
            data = read_checked(path, info.st_uid)
            if data is None:
                continue
            try:
                parse_grants(yaml.safe_load(data), self._schema, grants)
            except (yaml.YAMLError, GrantsError, UnicodeDecodeError) as exc:
                raise Refused(f"{posixpath.basename(path)} is not valid: {exc}") from None
        return grants


def check_tree(folder: str, files: list[str], state: DockerState) -> os.stat_result:
    """The checks of a deploy folder for a folder that is not the folder of the caller, e.g. a compose project."""
    info = check_folder(folder)
    try:
        mount = writable_mount(state.mounts(), [folder, *files])
    except EngineError as exc:
        raise Refused(f"the mounts cannot be listed: {exc}") from None
    if mount is not None:
        raise Refused(f"container {mount.container_id[:12]} has a writable mount of {folder}")
    return info
