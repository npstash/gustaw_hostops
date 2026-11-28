"""Host job runner: the slow operations in transient systemd units (DESIGN 5.3 and 6.1.3)."""
from __future__ import annotations

import os
import posixpath
import re
import stat
import subprocess
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path

import yaml

from gustaw_vaultkeeper.constants import (APT_LOCK_TIMEOUT_S, CALLER_LABEL, COMPOSE_FILE_SIZE_MAX, COMPOSE_FILES_LABEL, COMPOSE_FOLDER_LABEL,
                                          COMPOSE_PROJECT_LABEL, JOB_OUTPUT_MAX, JOB_TIMEOUT_S,
                                          REBOOT_REQUIRED_FILE)
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import check_tree, is_clean_absolute, writable_by_others, writable_mount
from gustaw_vaultkeeper.protocol import Failed, InvalidRequest, JsonObject, Refused

PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+")          # a Debian package name (Debian Policy 5.6.1)
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]*")           # a compose project name
SERVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")    # a compose service name
JOB_NAME = re.compile(r"[a-z0-9-]+")

Runner = Callable[[list[str]], tuple[int, bytes]]
"""Run argv. Give the exit code and the end of the output (at most JOB_OUTPUT_MAX bytes)."""


def run_capped(argv: list[str]) -> tuple[int, bytes]:
    """Run argv with stdin from /dev/null. Keep only the last JOB_OUTPUT_MAX bytes of stdout and stderr."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        tail = b""
        if proc.stdout is not None:
            for chunk in iter(lambda: proc.stdout.read(65536) if proc.stdout is not None else b"", b""):
                tail = (tail + chunk)[-JOB_OUTPUT_MAX:]
        return proc.wait(), tail


class HostJobRunner:
    def __init__(self, runner: Runner = run_capped, reboot_file: Path = REBOOT_REQUIRED_FILE) -> None:
        self._runner = runner
        self._reboot_file = reboot_file

    def reboot_required(self) -> bool:
        """True if the reboot marker of apt exists on the host."""
        return os.path.exists(self._reboot_file)

    def command(self, name: str, command: list[str], working_directory: str | None = None,
                environment: Mapping[str, str] | None = None) -> list[str]:
        """The systemd-run command line of a job."""
        if not JOB_NAME.fullmatch(name):
            raise ValueError(f"job name {name!r} is not valid")
        argv = ["systemd-run", f"--unit=gustaw-hostops-{name}-{uuid.uuid4().hex[:12]}", "--wait", "--pipe",
                "--collect", "--quiet", "--service-type=exec", f"--property=RuntimeMaxSec={JOB_TIMEOUT_S}"]
        if working_directory is not None:
            argv.append(f"--working-directory={working_directory}")
        argv += [f"--setenv={k}={v}" for k, v in (environment or {}).items()]
        return argv + ["--", *command]

    def run(self, name: str, command: list[str], working_directory: str | None = None,
            environment: Mapping[str, str] | None = None) -> JsonObject:
        """Run the job and wait for it. Give its exit code and the end of its output."""
        try:
            code, output = self._runner(self.command(name, command, working_directory, environment))
        except OSError as exc:
            raise Failed(f"systemd-run cannot run: {exc}") from None
        return {"exit_code": code, "output": output.decode("utf-8", errors="replace")}


# -- upgrade-packages and autoremove-packages -----------------------------------------------------

def package_names(value: object) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(n, str) and PACKAGE.fullmatch(n) for n in value):
        raise InvalidRequest("packages must be a list of valid Debian package names")
    return [str(n) for n in value]


APT_LOCK = f"DPkg::Lock::Timeout={APT_LOCK_TIMEOUT_S}"
APT_OPTIONS = ["-y", "-o", APT_LOCK, "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]

UPGRADE_SCRIPT = f'apt-get -o {APT_LOCK} update && exec apt-get install --only-upgrade "$@"'
"""Update the package lists, then upgrade. The package names are arguments of the script, not script text."""


def upgrade_command(packages: list[str]) -> list[str]:
    """One job: apt-get update, then apt-get install --only-upgrade of the packages (DESIGN 6.1.3)."""
    return ["/bin/sh", "-c", UPGRADE_SCRIPT, "upgrade-packages", *APT_OPTIONS, *packages]


def autoremove_command() -> list[str]:
    """Remove the packages that apt marks as removable, with their configuration files (DESIGN 6.1.3)."""
    return ["apt-get", "autoremove", "--purge", *APT_OPTIONS]


UPGRADE_ENVIRONMENT = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l", "NEEDRESTART_SUSPEND": "1"}
"""No dialog of debconf. needrestart only lists the services to restart, and does not run during the job."""


# -- run-deploy-script -------------------------------------------------------------------------

def check_parents(path: str, owner: int) -> None:
    """Each parent folder of `path` belongs to root or to `owner`, and no other user can write it."""
    parent = posixpath.dirname(path)
    while True:
        try:
            info = os.stat(parent)
        except OSError as exc:
            raise Refused(f"a parent folder cannot be read: {exc.strerror}") from None
        if info.st_uid not in (0, owner) or writable_by_others(info):
            raise Refused("a parent folder is writable by a user other than root and the folder owner")
        if parent == "/":
            return
        parent = posixpath.dirname(parent)


def deploy_script(folder: str, state: DockerState) -> str:
    """The path of <folder>/deploy.sh after the owner checks (DESIGN 6.1.3), or Refused.

    A container with a writable mount of the folder, of a parent of it or of deploy.sh can change the script.
    """
    if not is_clean_absolute(folder):
        raise InvalidRequest("folder must be an absolute normalized path")
    script = posixpath.join(folder, "deploy.sh")
    info = check_tree(folder, [script], state)
    check_parents(folder, info.st_uid)
    try:
        script_info = os.lstat(script)
    except OSError as exc:
        raise Refused(f"deploy.sh cannot be read: {exc.strerror}") from None
    if not stat.S_ISREG(script_info.st_mode):
        raise Refused("deploy.sh is not a regular file")
    if script_info.st_uid != info.st_uid:
        raise Refused("deploy.sh has an owner other than the owner of the folder")
    if writable_by_others(script_info):
        raise Refused("deploy.sh is writable by a user other than the owner of the folder")
    if not script_info.st_mode & stat.S_IXUSR:
        raise Refused("deploy.sh is not executable")
    return script


# -- update-compose-services -------------------------------------------------------------------

def compose_project(engine: DockerEngine, state: DockerState, project: str) -> tuple[str, list[str]]:
    """The working folder and the compose files of a project, from the labels of its containers.

    A container of run-container is not a container of the project: its image can give compose labels.
    """
    if not PROJECT.fullmatch(project):
        raise InvalidRequest("project is not a valid compose project name")
    found: set[tuple[str, str]] = set()
    for container in engine.list_containers():
        labels = container.get("Labels")
        if isinstance(labels, dict) and CALLER_LABEL not in labels and labels.get(COMPOSE_PROJECT_LABEL) == project:
            found.add((str(labels.get(COMPOSE_FOLDER_LABEL, "")), str(labels.get(COMPOSE_FILES_LABEL, ""))))
    if len(found) != 1:
        raise Failed("the project has no containers, or its containers disagree on the compose files")
    folder, files_text = found.pop()
    files = [f for f in files_text.split(",") if f]
    if not is_clean_absolute(folder) or not files or not all(is_clean_absolute(f) for f in files):
        raise Failed("the compose labels of the project are not valid")
    info = check_tree(folder, files, state)
    documents = [_compose_document(path, info.st_uid) for path in files]
    variables = dotenv(_read_owned(posixpath.join(folder, ".env"), info.st_uid, ".env") or b"")
    for path in env_files(folder, files, documents, variables):
        _check_env_file(path, info.st_uid, state)
    return folder, files


# -- the files that docker compose reads besides the compose files (DESIGN 6.1.3) --------------

VARIABLE = re.compile(r"\$(?:(\$)|\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^}$]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")


def _read_owned(path: str, owner: int, what: str) -> bytes | None:
    """The content of a regular file of `owner` that no other user can write, or None if it does not exist.

    A link is refused.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"{what} cannot be read: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused(f"{what} is not a regular file")
        if info.st_uid != owner or writable_by_others(info):
            raise Refused(f"{what} is writable by a user other than the owner of the folder")
        data = file.read(COMPOSE_FILE_SIZE_MAX + 1)
    if len(data) > COMPOSE_FILE_SIZE_MAX:
        raise Refused(f"{what} is too large")
    return data


def _compose_document(path: str, owner: int) -> dict[str, object]:
    data = _read_owned(path, owner, "a compose file")
    if data is None:
        raise Refused("a compose file does not exist")
    try:
        document = yaml.safe_load(data)
    except (yaml.YAMLError, UnicodeDecodeError):
        raise Refused("a compose file is not valid YAML") from None
    if not isinstance(document, dict):
        raise Refused("a compose file is not a mapping")
    return {str(k): v for k, v in document.items()}


def dotenv(data: bytes) -> dict[str, str]:
    """The variables of a .env file: KEY=VALUE lines, with optional quotes and an optional "export "."""
    variables: dict[str, str] = {}
    for raw in data.decode("utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        else:
            value = value.split(" #", 1)[0].rstrip()
        variables[key] = value
    return variables


def interpolate(text: str, variables: Mapping[str, str]) -> str:
    """Replace the variables of a compose value as docker compose does. Refused if the result is not certain."""
    def replace(match: re.Match[str]) -> str:
        if match.group(1):
            raise Refused("a path of the compose files has a literal $")
        name = match.group(2) or match.group(5)
        operator, word = match.group(3), match.group(4) or ""
        value = variables.get(name)
        empty = value is None or (value == "" and operator is not None and operator.startswith(":"))
        if operator is None:
            if value is None:
                raise Refused(f"the variable {name} of a path of the compose files is not set")
            return value
        if operator.endswith("-"):
            return word if empty else str(value)
        if operator.endswith("?"):
            if empty:
                raise Refused(f"the variable {name} of a path of the compose files is not set")
            return str(value)
        return "" if empty else word                     # :+ and +

    result = VARIABLE.sub(replace, text)
    if "$" in VARIABLE.sub("", text):
        raise Refused("a path of the compose files has a variable that cannot be resolved")
    return result


def _env_file_paths(value: object) -> list[str]:
    """The paths of an env_file value: a text, a list of texts, or a list of {path, required, format}."""
    items = value if isinstance(value, list) else [value]
    paths: list[str] = []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else item
        if not isinstance(path, str) or not path:
            raise Refused("an env_file of the compose files is not valid")
        paths.append(path)
    return paths


def env_files(folder: str, files: list[str], documents: list[dict[str, object]],
              variables: Mapping[str, str]) -> list[str]:
    """The env files of the compose files: .env of the folder and each env_file path, as absolute paths.

    A relative path is relative to the project folder. A path relative to the folder of its compose file is
    checked too. A compose file with include, or with extends of another file, is refused: hostops does not
    check the files that they name.
    """
    found = [posixpath.join(folder, ".env")]
    for path, document in zip(files, documents):
        if "include" in document:
            raise Refused("a compose file has include")
        services = document.get("services")
        for service in services.values() if isinstance(services, dict) else []:
            if not isinstance(service, dict):
                continue
            extends = service.get("extends")
            if isinstance(extends, dict) and "file" in extends:
                raise Refused("a compose file has extends of another file")
            if service.get("env_file") is None:
                continue
            for raw in _env_file_paths(service["env_file"]):
                resolved = interpolate(raw, variables)
                if "\0" in resolved or not resolved:
                    raise Refused("an env_file of the compose files is not valid")
                for base in dict.fromkeys((folder, posixpath.dirname(path))):
                    candidate = posixpath.normpath(posixpath.join(base, resolved))
                    if candidate not in found and (base == folder or os.path.lexists(candidate)):
                        found.append(candidate)
    return found


def _check_existing_parents(path: str, owner: int) -> None:
    """Each existing parent folder of `path` belongs to root or to `owner`, and no other user can write it."""
    parent = posixpath.dirname(path)
    while True:
        try:
            info = os.stat(parent)
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise Refused(f"a parent folder of an env file cannot be read: {exc.strerror}") from None
        if info is not None and (info.st_uid not in (0, owner) or writable_by_others(info)):
            raise Refused("a parent folder of an env file is writable by a user other than root and the folder owner")
        if parent == "/":
            return
        parent = posixpath.dirname(parent)


def _check_env_file(path: str, owner: int, state: DockerState) -> None:
    """The checks of the compose files for an env file (DESIGN 6.1.3). A missing file must stay missing."""
    _read_owned(path, owner, "an env file")
    _check_existing_parents(path, owner)
    try:
        mount = writable_mount(state.mounts(), [path])
    except EngineError as exc:
        raise Refused(f"the mounts cannot be listed: {exc}") from None
    if mount is not None:
        raise Refused(f"container {mount.container_id[:12]} has a writable mount of an env file")


def service_names(value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(n, str) and SERVICE.fullmatch(n) for n in value):
        raise InvalidRequest("services must be a list of valid service names")
    return [str(n) for n in value]


def compose_commands(project: str, folder: str, files: list[str], services: list[str]) -> list[list[str]]:
    base = ["docker", "compose", "--project-name", project, "--project-directory", folder]
    for path in files:
        base += ["--file", path]
    return [base + ["pull", *services], base + ["up", "--detach", "--no-deps", *services]]
