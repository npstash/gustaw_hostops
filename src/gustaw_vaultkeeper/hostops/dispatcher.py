"""Operation dispatcher of hostops: check a request against the grant entries and give it to its handler (DESIGN 7.2)."""
from __future__ import annotations

from base64 import b64encode
from collections.abc import Callable

from gustaw_vaultkeeper.audit import ALLOWED, FAILED, REFUSED, AuditLog
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, Grants, GrantsLoader, is_clean_absolute
from gustaw_vaultkeeper.hostops import host_jobs
from gustaw_vaultkeeper.hostops.container_control import ContainerControl, container_name
from gustaw_vaultkeeper.hostops.container_runner import ContainerRunner
from gustaw_vaultkeeper.hostops.event_watcher import EventWatcher
from gustaw_vaultkeeper.hostops.host_jobs import HostJobRunner
from gustaw_vaultkeeper.hostops.run_request import SourceCheck, covering_entry, parse_run_request
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import (Failed, InvalidRequest, JsonObject, Refused, RequestError, ok, only_fields,
                                         text, text_list)
from gustaw_vaultkeeper.server import Connection, RequestHandler

ENV_KEYS = ("Env",)


def without_env(value: object) -> object:
    """A copy of a Docker object without each key Env, at each depth."""
    if isinstance(value, dict):
        return {k: without_env(v) for k, v in value.items() if k not in ENV_KEYS}
    if isinstance(value, list):
        return [without_env(v) for v in value]
    return value


class _Context:
    """One request: its audit details, and if the audit line is written."""

    def __init__(self, request: JsonObject, identity: Identity, conn: Connection, grants: Grants) -> None:
        self.request = request
        self.identity = identity
        self.conn = conn
        self.grants = grants
        self.details: dict[str, object] = {}
        self.audited = False


Operation = Callable[[_Context], None]


class OperationDispatcher(RequestHandler):
    def __init__(self, grants: GrantsLoader, engine: DockerEngine, state: DockerState, runner: ContainerRunner,
                 jobs: HostJobRunner, audit: AuditLog, *, sources: SourceCheck) -> None:
        self._grants = grants
        self._sources = sources
        self._engine = engine
        self._state = state
        self._runner = runner
        self._jobs = jobs
        self._control = ContainerControl(engine)
        self._watcher = EventWatcher(engine)
        self._audit = audit
        self._operations: dict[str, Operation] = {
            "list-containers": self._list_containers,
            "list-images": self._list_images,
            "watch-containers": self._watch_containers,
            "control-container": self._control_container,
            "run-container": self._run_container,
            "read-container-file": self._read_container_file,
            "update-compose-services": self._update_compose_services,
            "run-deploy-script": self._run_deploy_script,
            "upgrade-packages": self._upgrade_packages,
            "autoremove-packages": self._autoremove_packages,
        }
        if set(self._operations) != set(HOSTOPS_SCHEMA):
            raise RuntimeError("the operations and the grants schema of hostops differ")

    def handle(self, request: JsonObject, identity: Identity, conn: Connection) -> None:
        op = str(request["op"])
        operation = self._operations.get(op)
        context: _Context | None = None
        try:
            if operation is None:
                raise InvalidRequest("unknown operation")
            context = _Context(request, identity, conn, self._grants.load(identity.deploy_folder))
            operation(context)
            if not context.audited:
                self._audit.write(op, identity, ALLOWED, context.details)
        except EngineError as exc:
            self._write_error(op[:64], identity, context, Failed(str(exc)))
            raise Failed(str(exc)) from None
        except RequestError as exc:
            self._write_error(op[:64], identity, context, exc)
            raise
        except OSError:
            if context is not None and not context.audited:
                self._audit.write(op, identity, ALLOWED, {**context.details, "reason": "the caller closed the connection"})
            raise

    def _write_error(self, op: str, identity: Identity, context: _Context | None, exc: RequestError) -> None:
        if context is not None and context.audited:
            return
        details = dict(context.details) if context is not None else {}
        details["reason"] = exc.detail
        self._audit.write(op, identity, FAILED if isinstance(exc, Failed) else REFUSED, details)

    def _allow(self, context: _Context) -> None:
        """Write the audit line now: for a stream that has no end result."""
        self._audit.write(str(context.request["op"]), context.identity, ALLOWED, context.details)
        context.audited = True

    @staticmethod
    def _flag(context: _Context) -> None:
        only_fields(context.request, set())
        if not context.grants.allows(str(context.request["op"])):
            raise Refused("the operation is not granted")

    @staticmethod
    def _entry(context: _Context, **wanted: str) -> None:
        """One single entry of the operation must give each power argument."""
        if not any(all(entry.get(k) == v for k, v in wanted.items()) for entry in context.grants.of(str(context.request["op"]))):
            raise Refused("no single grant entry covers the request")

    # -- operations ---------------------------------------------------------------------------

    def _list_containers(self, context: _Context) -> None:
        self._flag(context)
        context.conn.send(ok(without_env(self._engine.list_containers())))

    def _list_images(self, context: _Context) -> None:
        self._flag(context)
        context.conn.send(ok(without_env(self._engine.list_images())))

    def _watch_containers(self, context: _Context) -> None:
        only_fields(context.request, {"containers"})
        names = [container_name(n) for n in text_list(context.request, "containers")]
        if not names:
            raise InvalidRequest("containers must not be empty")
        context.details["containers"] = names
        if len(set(names)) != 1:
            raise Refused("one grant entry gives one container: watch one container in each request")
        self._entry(context, container=names[0])
        self._allow(context)
        self._watcher.watch(set(names), context.conn)

    def _control_container(self, context: _Context) -> None:
        only_fields(context.request, {"container", "action"})
        name = container_name(context.request.get("container"))
        action = text(context.request, "action")
        context.details.update(container=name, action=action)
        self._entry(context, container=name)
        self._control.control(name, action)
        context.conn.send(ok({}))

    def _read_container_file(self, context: _Context) -> None:
        only_fields(context.request, {"container", "path"})
        name = container_name(context.request.get("container"))
        path = text(context.request, "path")
        if not is_clean_absolute(path):
            raise InvalidRequest("path must be an absolute normalized path")
        context.details.update(container=name, path=path)
        self._entry(context, container=name, path=path)
        data = self._control.read_file(name, path)
        context.conn.send(ok({"data": b64encode(data).decode()}))

    def _run_container(self, context: _Context) -> None:
        request = parse_run_request(context.request)
        context.details.update(request.power())
        _, user = covering_entry(request, context.grants.runs, context.identity)
        self._sources.check(request)
        context.details["user"] = f"{user[0]}:{user[1]}"
        try:
            code = self._runner.run(request, context.identity, user, context.conn)
        finally:
            context.conn.mark_gone()     # the close watcher read the input: the connection ends after the stream
        context.details["exit_code"] = code
        context.conn.send({"ok": True, "exit_code": code})

    def _update_compose_services(self, context: _Context) -> None:
        only_fields(context.request, {"project", "services"})
        project = text(context.request, "project")
        services = host_jobs.service_names(context.request.get("services"))
        context.details.update(project=project, services=services)
        if not any(e["project"] in (project, "*") for e in context.grants.of("update-compose-services")):
            raise Refused("no single grant entry covers the request")
        folder, files = host_jobs.compose_project(self._engine, self._state, project)
        result: JsonObject = {}
        for step, command in zip(("pull", "up"), host_jobs.compose_commands(project, folder, files, services)):
            result = self._jobs.run(f"compose-{step}", command, working_directory=folder)
            if result["exit_code"] != 0:
                break
        context.details["exit_code"] = result.get("exit_code")
        context.conn.send(ok(result))

    def _run_deploy_script(self, context: _Context) -> None:
        only_fields(context.request, {"folder"})
        folder = text(context.request, "folder")
        context.details["folder"] = folder
        self._entry(context, folder=folder)
        script = host_jobs.deploy_script(folder, self._state)
        result = self._jobs.run("deploy", [script], working_directory=folder)
        context.details["exit_code"] = result["exit_code"]
        context.conn.send(ok(result))

    def _upgrade_packages(self, context: _Context) -> None:
        only_fields(context.request, {"packages"})
        packages = host_jobs.package_names(context.request.get("packages"))
        context.details["packages"] = packages
        if not context.grants.allows("upgrade-packages"):
            raise Refused("the operation is not granted")
        result = self._jobs.run("upgrade-packages", host_jobs.upgrade_command(packages),
                                environment=host_jobs.UPGRADE_ENVIRONMENT)
        self._send_package_result(context, result)

    def _autoremove_packages(self, context: _Context) -> None:
        self._flag(context)
        result = self._jobs.run("autoremove-packages", host_jobs.autoremove_command(),
                                environment=host_jobs.UPGRADE_ENVIRONMENT)
        self._send_package_result(context, result)

    def _send_package_result(self, context: _Context, result: JsonObject) -> None:
        """Add reboot_required: the reboot marker of apt after the job."""
        result["reboot_required"] = self._jobs.reboot_required()
        context.details.update(exit_code=result["exit_code"], reboot_required=result["reboot_required"])
        context.conn.send(ok(result))
