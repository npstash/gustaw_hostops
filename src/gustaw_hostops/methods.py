"""The JSON-RPC methods of hostops: read the parameters, check one grant entry, and do the operation.

The grant of a method in a grants file has the name of the method.
"""
from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar

from peercred_rpc import (NO_RESPONSE, CallContext, Failed, GrantEntry, GrantForm, InvalidGrant, InvalidParams,
                          JsonValue, Method, NoResponse, NotGranted, Params, RequestMethod, Stream, StreamMethod,
                          is_clean_absolute)

from gustaw_hostops import host_jobs
from gustaw_hostops.container_control import ACTIONS, NAME_PATTERN, ContainerControl
from gustaw_hostops.container_runner import ContainerRunner, caller_label
from gustaw_hostops.docker_engine import DockerEngine, EngineError
from gustaw_hostops.event_watcher import EventWatcher
from gustaw_hostops.host_jobs import HostJobRunner, JobResult
from gustaw_hostops.run_request import (RunRequest, SourceCheck, covering_entry, parse_run_grant,
                                        parse_run_request)

ENV_KEYS = frozenset({"Env"})
ANY_PROJECT = "*"
ABSOLUTE = r"/.*"


def without_env(value: object) -> JsonValue:
    """A JSON copy of a Docker object without each key Env, at each depth."""
    if isinstance(value, Mapping):
        return {str(k): without_env(v) for k, v in value.items() if k not in ENV_KEYS}
    if isinstance(value, (list, tuple)):
        return [without_env(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def text_entry(entry: GrantEntry, *keys: str, absolute: tuple[str, ...] = ()) -> None:
    """Check an entry with exactly these text fields. The fields in `absolute` are absolute normalized paths."""
    if set(entry) != set(keys):
        raise InvalidGrant(f"an entry must have exactly the fields {', '.join(keys)}")
    for key in keys:
        item = entry[key]
        if not isinstance(item, str) or not item:
            raise InvalidGrant(f"{key} must be a text that is not empty")
        if key in absolute and not is_clean_absolute(item):
            raise InvalidGrant(f"{key} must be an absolute normalized path")


def require_entry(context: CallContext, **wanted: str) -> None:
    """One single entry of the method must give each power argument."""
    if not any(all(entry.get(k) == v for k, v in wanted.items()) for entry in context.grants.of(context.method)):
        raise NotGranted("no single grant entry covers the request")


def require_flag(context: CallContext) -> None:
    if not context.grants.allows(context.method):
        raise NotGranted("the method is not granted")


def clean_path(params: Params, name: str) -> str:
    """An absolute normalized path."""
    path = params.text(name, pattern=ABSOLUTE)
    if not is_clean_absolute(path):
        raise InvalidParams(f"{name} must be an absolute normalized path")
    return path


def job_result(result: JobResult) -> dict[str, JsonValue]:
    return {"exit_code": result.exit_code, "output": result.output}


@dataclass(frozen=True)
class HostOperations:
    """The parts that the methods share."""

    engine: DockerEngine
    runner: ContainerRunner
    jobs: HostJobRunner
    sources: SourceCheck

    @property
    def control(self) -> ContainerControl:
        return ContainerControl(self.engine)


# -- methods ----------------------------------------------------------------------------------------

class ContainersList(RequestMethod[None]):
    name: ClassVar[str] = "containers.list"
    grant_form = GrantForm.FLAG

    def __init__(self, ops: HostOperations) -> None:
        self._ops = ops

    def parse(self, params: Params) -> None:
        return None

    def call(self, params: None, context: CallContext) -> JsonValue:
        require_flag(context)
        try:
            return without_env(self._ops.engine.list_containers())
        except EngineError as exc:
            raise Failed(str(exc)) from None


class ImagesList(RequestMethod[None]):
    name: ClassVar[str] = "images.list"
    grant_form = GrantForm.FLAG

    def __init__(self, ops: HostOperations) -> None:
        self._ops = ops

    def parse(self, params: Params) -> None:
        return None

    def call(self, params: None, context: CallContext) -> JsonValue:
        require_flag(context)
        try:
            return without_env(self._ops.engine.list_images())
        except EngineError as exc:
            raise Failed(str(exc)) from None


class ContainersWatch(StreamMethod[str]):
    name: ClassVar[str] = "containers.watch"

    def __init__(self, ops: HostOperations) -> None:
        self._watcher = EventWatcher(ops.engine)

    def check_grant(self, entry: GrantEntry) -> None:
        text_entry(entry, "container")

    def parse(self, params: Params) -> str:
        return params.text_list("containers", min_items=1, max_items=1, pattern=NAME_PATTERN)[0]

    def call(self, params: str, context: CallContext, stream: Stream) -> JsonValue | NoResponse:
        context.audit(containers=[params])
        require_entry(context, container=params)
        context.audit_now()
        self._watcher.watch(params, stream)
        return NO_RESPONSE


@dataclass(frozen=True)
class ControlParams:
    container: str
    action: str


class ContainersControl(RequestMethod[ControlParams]):
    name: ClassVar[str] = "containers.control"

    def __init__(self, ops: HostOperations) -> None:
        self._control = ops.control

    def check_grant(self, entry: GrantEntry) -> None:
        text_entry(entry, "container")

    def parse(self, params: Params) -> ControlParams:
        container = params.text("container", pattern=NAME_PATTERN)
        action = params.text("action")
        if action not in ACTIONS:
            raise InvalidParams("action must be start, stop or restart")
        return ControlParams(container, action)

    def call(self, params: ControlParams, context: CallContext) -> JsonValue:
        context.audit(container=params.container, action=params.action)
        require_entry(context, container=params.container)
        try:
            self._control.control(params.container, params.action)
        except EngineError as exc:
            raise Failed(str(exc)) from None
        return {}


class ContainersRun(StreamMethod[RunRequest]):
    name: ClassVar[str] = "containers.run"

    def __init__(self, ops: HostOperations) -> None:
        self._ops = ops

    def check_grant(self, entry: GrantEntry) -> None:
        parse_run_grant(entry)

    def parse(self, params: Params) -> RunRequest:
        return parse_run_request(params)

    def call(self, params: RunRequest, context: CallContext, stream: Stream) -> JsonValue | NoResponse:
        context.audit(**params.power())
        entries = [parse_run_grant(entry) for entry in context.grants.of(self.name)]
        _, user = covering_entry(params, entries, context.caller)
        self._ops.sources.check(params)
        context.audit(user=f"{user[0]}:{user[1]}")
        code = self._ops.runner.run(params, caller_label(context.caller), user, stream, context.paths)
        context.audit(exit_code=code)
        return {"exit_code": code}


@dataclass(frozen=True)
class FileParams:
    container: str
    path: str


class ContainersReadFile(RequestMethod[FileParams]):
    name: ClassVar[str] = "containers.read_file"

    def __init__(self, ops: HostOperations) -> None:
        self._control = ops.control

    def check_grant(self, entry: GrantEntry) -> None:
        text_entry(entry, "container", "path", absolute=("path",))

    def parse(self, params: Params) -> FileParams:
        return FileParams(params.text("container", pattern=NAME_PATTERN), clean_path(params, "path"))

    def call(self, params: FileParams, context: CallContext) -> JsonValue:
        context.audit(container=params.container, path=params.path)
        require_entry(context, container=params.container, path=params.path)
        try:
            data = self._control.read_file(params.container, params.path)
        except EngineError as exc:
            raise Failed(str(exc)) from None
        return {"data": b64encode(data).decode()}


@dataclass(frozen=True)
class ComposeParams:
    project: str
    services: tuple[str, ...]


class ComposeUpdateServices(RequestMethod[ComposeParams]):
    name: ClassVar[str] = "compose.update_services"

    def __init__(self, ops: HostOperations) -> None:
        self._ops = ops

    def check_grant(self, entry: GrantEntry) -> None:
        text_entry(entry, "project")

    def parse(self, params: Params) -> ComposeParams:
        project = params.text("project", pattern=host_jobs.PROJECT)
        services = params.text_list("services", required=False, pattern=host_jobs.SERVICE)
        return ComposeParams(project, tuple(services))

    def call(self, params: ComposeParams, context: CallContext) -> JsonValue:
        context.audit(project=params.project, services=list(params.services))
        if not any(entry.get("project") in (params.project, ANY_PROJECT) for entry in context.grants.of(self.name)):
            raise NotGranted("no single grant entry covers the request")
        folder, files = host_jobs.compose_project(self._ops.engine, params.project, context.paths)
        result = JobResult(0, "")
        commands = host_jobs.compose_commands(params.project, folder, files, list(params.services))
        for step, command in zip(("pull", "up"), commands):
            result = self._ops.jobs.run(f"compose-{step}", command, working_directory=folder)
            if result.exit_code != 0:
                break
        context.audit(exit_code=result.exit_code)
        return job_result(result)


class DeployRunScript(RequestMethod[str]):
    name: ClassVar[str] = "deploy.run_script"

    def __init__(self, ops: HostOperations) -> None:
        self._ops = ops

    def check_grant(self, entry: GrantEntry) -> None:
        text_entry(entry, "folder", absolute=("folder",))

    def parse(self, params: Params) -> str:
        return clean_path(params, "folder")

    def call(self, params: str, context: CallContext) -> JsonValue:
        context.audit(folder=params)
        require_entry(context, folder=params)
        script = host_jobs.deploy_script(params, context.paths)
        result = self._ops.jobs.run("deploy", [script], working_directory=params)
        context.audit(exit_code=result.exit_code)
        return job_result(result)


class PackagesUpgrade(RequestMethod[tuple[str, ...]]):
    name: ClassVar[str] = "packages.upgrade"
    grant_form = GrantForm.FLAG

    def __init__(self, ops: HostOperations) -> None:
        self._jobs = ops.jobs

    def parse(self, params: Params) -> tuple[str, ...]:
        return tuple(params.text_list("packages", min_items=1, pattern=host_jobs.PACKAGE))

    def call(self, params: tuple[str, ...], context: CallContext) -> JsonValue:
        context.audit(packages=list(params))
        require_flag(context)
        result = self._jobs.run("packages-upgrade", host_jobs.upgrade_command(list(params)),
                                environment=host_jobs.UPGRADE_ENVIRONMENT)
        return package_result(self._jobs, result, context)


class PackagesAutoremove(RequestMethod[None]):
    name: ClassVar[str] = "packages.autoremove"
    grant_form = GrantForm.FLAG

    def __init__(self, ops: HostOperations) -> None:
        self._jobs = ops.jobs

    def parse(self, params: Params) -> None:
        return None

    def call(self, params: None, context: CallContext) -> JsonValue:
        require_flag(context)
        result = self._jobs.run("packages-autoremove", host_jobs.autoremove_command(),
                                environment=host_jobs.UPGRADE_ENVIRONMENT)
        return package_result(self._jobs, result, context)


def package_result(jobs: HostJobRunner, result: JobResult, context: CallContext) -> JsonValue:
    """The job result with reboot_required: the reboot marker of apt after the job."""
    reboot = jobs.reboot_required()
    context.audit(exit_code=result.exit_code, reboot_required=reboot)
    return {**job_result(result), "reboot_required": reboot}


METHODS: tuple[type[ContainersList | ImagesList | ContainersWatch | ContainersControl | ContainersRun
                     | ContainersReadFile | ComposeUpdateServices | DeployRunScript | PackagesUpgrade
                     | PackagesAutoremove], ...] = (
    ContainersList, ImagesList, ContainersWatch, ContainersControl, ContainersRun, ContainersReadFile,
    ComposeUpdateServices, DeployRunScript, PackagesUpgrade, PackagesAutoremove)


def hostops_methods(ops: HostOperations) -> dict[str, Method]:
    """Each method of hostops by its name."""
    return {method.name: method(ops) for method in METHODS}
