"""Unit tests of the hostops operations other than run-container (DESIGN 6.1.3)."""
from __future__ import annotations

import base64
import json
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from fakes import OTHER_ID, AuditLines, FakeDockerEngine, FakeJobs, compose_labels, identity, write_grants
from gustaw_vaultkeeper.constants import CALLER_LABEL, COMPOSE_FILES_LABEL, COMPOSE_PROJECT_LABEL
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, GrantsLoader
from gustaw_vaultkeeper.hostops import host_jobs
from gustaw_vaultkeeper.hostops.container_runner import ContainerRunner
from gustaw_vaultkeeper.hostops.dispatcher import OperationDispatcher
from gustaw_vaultkeeper.hostops.host_jobs import HostJobRunner
from gustaw_vaultkeeper.hostops.image_exporter import ImageExporter
from gustaw_vaultkeeper.hostops.run_request import SourceCheck
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import Failed, InvalidRequest, JsonObject, Refused
from gustaw_vaultkeeper.server import Connection

APP_ID = "a" * 64


class Setup:
    def __init__(self, tmp_path: Path, grants: str) -> None:
        self.reboot_file = tmp_path / "reboot-required"
        self.folder = tmp_path / "deploy"
        write_grants(self.folder, "hostops", grants)
        self.engine = FakeDockerEngine()
        self.engine.add_container(APP_ID, "app", {}, env=["SECRET=1"])
        self.jobs = FakeJobs()
        self.audit = AuditLines("hostops")
        state = DockerState(self.engine)
        self.dispatcher = OperationDispatcher(
            GrantsLoader("hostops", HOSTOPS_SCHEMA, state), self.engine, state,
            ContainerRunner(self.engine, ImageExporter(self.engine, tmp_path / "exports")), HostJobRunner(self.jobs, self.reboot_file),
            self.audit.log, sources=SourceCheck(False))
        self.caller: Identity = identity(str(self.folder))

    def call(self, **request: object) -> list[JsonObject]:
        server, client = socket.socketpair()
        with server, client:
            self.dispatcher.handle(dict(request), self.caller, Connection(server))
            server.shutdown(socket.SHUT_WR)
            data = b""
            while chunk := client.recv(65536):
                data += chunk
        return [json.loads(line) for line in data.splitlines()]


def test_list_operations_remove_env(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "list-containers: {}\nlist-images: {}\n")
    for op in ("list-containers", "list-images"):
        response = setup.call(op=op)
        assert response[0]["ok"] is True
        text = json.dumps(response)
        assert '"Env"' not in text and "SECRET" not in text and "PATH=/bin" not in text
    assert json.dumps(setup.call(op="list-containers")).count('"Id"') == 1
    with pytest.raises(Refused):
        Setup(tmp_path / "b", "list-images: {}\n").call(op="list-containers")


def test_read_file_needs_pair(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "read-container-file:\n  - {container: app, path: /etc/one}\n")
    setup.engine.add_container(OTHER_ID, "db", {})
    setup.engine.files[(APP_ID, "/etc/one")] = b"content one"
    response = setup.call(op="read-container-file", container="app", path="/etc/one")
    assert response == [{"ok": True, "result": {"data": "Y29udGVudCBvbmU="}}]
    with pytest.raises(Refused):
        setup.call(op="read-container-file", container="app", path="/etc/two")
    with pytest.raises(Refused):
        setup.call(op="read-container-file", container="db", path="/etc/one")
    with pytest.raises(InvalidRequest):
        setup.call(op="read-container-file", container="app", path="/etc/../etc/one")


def test_container_name_is_not_an_id_prefix(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "control-container:\n  - {container: aaaa}\n")
    with pytest.raises(Failed, match="does not exist"):        # "aaaa" is a prefix of the ID of the container app
        setup.call(op="control-container", container="aaaa", action="restart")
    assert not [c for c in setup.engine.calls if c[0] == "restart"]


def test_control_container(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "control-container:\n  - {container: app}\n")
    assert setup.call(op="control-container", container="app", action="restart") == [{"ok": True, "result": {}}]
    assert ("restart", APP_ID) in setup.engine.calls
    with pytest.raises(InvalidRequest):
        setup.call(op="control-container", container="app", action="remove")
    with pytest.raises(Refused):
        setup.call(op="control-container", container="db", action="stop")


def test_watch_needs_one_entry_for_its_containers(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "watch-containers:\n  - {container: app}\n  - {container: db}\n")
    with pytest.raises(Refused, match="one container"):
        setup.call(op="watch-containers", containers=["app", "db"])
    with pytest.raises(Refused):
        setup.call(op="watch-containers", containers=["other"])


def owned_tree(tmp_path: Path) -> Path:
    """A deploy folder of the deployment project, and its parents up to tmp_path, writable only by the owner."""
    folder = tmp_path / "deployment" / "svc"
    folder.mkdir(parents=True)
    for path in (tmp_path, tmp_path / "deployment", folder):
        path.chmod(0o755)
    script = folder / "deploy.sh"
    script.write_text("#!/usr/bin/env bash\n")
    script.chmod(0o755)
    return folder


def test_deploy_script_owner_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = owned_tree(tmp_path)
    monkeypatch.setattr(host_jobs, "check_parents", lambda path, owner: None)   # the parents of tmp_path are not ours
    setup = Setup(tmp_path / "caller", f"run-deploy-script:\n  - {{folder: {folder}}}\n")
    response = setup.call(op="run-deploy-script", folder=str(folder))
    assert response[0]["ok"] is True and response[0]["result"] == {"exit_code": 0, "output": "done\n"}
    command = setup.jobs.commands[0]
    assert command[0] == "systemd-run" and f"--working-directory={folder}" in command
    assert command[-2:] == ["--", str(folder / "deploy.sh")]

    (folder / "deploy.sh").chmod(0o757)                         # the script is writable by others
    with pytest.raises(Refused, match="deploy.sh is writable"):
        setup.call(op="run-deploy-script", folder=str(folder))
    (folder / "deploy.sh").chmod(0o755)
    folder.chmod(0o757)                                         # the folder is writable by others
    with pytest.raises(Refused, match="writable"):
        setup.call(op="run-deploy-script", folder=str(folder))
    folder.chmod(0o755)
    with pytest.raises(Refused):                                # a folder that no entry gives
        setup.call(op="run-deploy-script", folder=str(tmp_path))
    assert len(setup.jobs.commands) == 1


def test_deploy_script_writable_mount_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = owned_tree(tmp_path)
    monkeypatch.setattr(host_jobs, "check_parents", lambda path, owner: None)   # the parents of tmp_path are not ours
    setup = Setup(tmp_path / "caller", f"run-deploy-script:\n  - {{folder: {folder}}}\n")
    for source in (folder, folder.parent, folder / "deploy.sh"):
        setup.engine.containers.pop("e" * 64, None)
        setup.engine.add_container("e" * 64, "x", {}, mounts=[{"Type": "bind", "Source": str(source), "RW": True}])
        with pytest.raises(Refused, match="writable mount"):    # a container can change deploy.sh
            setup.call(op="run-deploy-script", folder=str(folder))
    assert setup.jobs.commands == []
    setup.engine.containers.pop("e" * 64)
    setup.engine.add_container("e" * 64, "x", {}, mounts=[{"Type": "bind", "Source": str(folder), "RW": False}])
    assert setup.call(op="run-deploy-script", folder=str(folder))[0]["ok"] is True


def test_deploy_script_parents_are_checked(tmp_path: Path) -> None:
    folder = owned_tree(tmp_path)
    (tmp_path / "deployment").chmod(0o777)
    with pytest.raises(Refused, match="parent folder"):
        host_jobs.check_parents(str(folder), folder.stat().st_uid)


@pytest.mark.parametrize("names", [["-oAPT::x"], ["vim; rm -rf /"], ["a b"], ["$(id)"], ["Vim"], ["x"], [], "vim"])
def test_package_names_are_checked(tmp_path: Path, names: object) -> None:
    setup = Setup(tmp_path, "upgrade-packages: {}\n")
    with pytest.raises(InvalidRequest):
        setup.call(op="upgrade-packages", packages=names)
    assert setup.jobs.commands == []


def test_valid_package_names_are_upgraded(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "upgrade-packages: {}\n")
    response = setup.call(op="upgrade-packages", packages=["libssl3t64", "g++", "python3.12"])
    assert response == [{"ok": True, "result": {"exit_code": 0, "output": "done\n", "reboot_required": False}}]
    assert len(setup.jobs.commands) == 1                      # update and upgrade in one transient unit
    command = setup.jobs.commands[0]
    end = command.index("--")
    assert "--setenv=DEBIAN_FRONTEND=noninteractive" in command[:end]
    assert command[end + 1:end + 3] == ["/bin/sh", "-c"]
    assert command[end + 3] == 'apt-get -o DPkg::Lock::Timeout=900 update && exec apt-get install --only-upgrade "$@"'
    assert command[end + 5:] == ["-y", "-o", "DPkg::Lock::Timeout=900", "-o", "Dpkg::Options::=--force-confdef", "-o",
                                 "Dpkg::Options::=--force-confold", "libssl3t64", "g++", "python3.12"]


@pytest.mark.parametrize("op, packages", [("upgrade-packages", ["vim"]), ("autoremove-packages", None)])
def test_package_jobs_wait_for_the_lock_and_skip_needrestart(tmp_path: Path, op: str,
                                                             packages: list[str] | None) -> None:
    setup = Setup(tmp_path, f"{op}: {{}}\n")
    setup.call(**({"op": op} if packages is None else {"op": op, "packages": packages}))
    command = setup.jobs.commands[0]
    end = command.index("--")
    assert {"--setenv=DEBIAN_FRONTEND=noninteractive", "--setenv=NEEDRESTART_MODE=l",
            "--setenv=NEEDRESTART_SUSPEND=1"} <= set(command[:end])
    apt = command[end + 1:]
    assert apt[apt.index("DPkg::Lock::Timeout=900") - 1] == "-o"


def test_upgrade_script_runs_update_before_the_upgrade(tmp_path: Path) -> None:
    """The script of the job, with a fake apt-get: update first, the upgrade only after a successful update."""
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "calls"
    apt = tools / "apt-get"
    apt.write_text(f'#!/bin/sh\necho "$*" >> {log}\n[ "$3" != update ] || exit "${{UPDATE_CODE:-0}}"\n')
    apt.chmod(0o755)
    command = host_jobs.upgrade_command(["vim", "g++"])
    environment = {"PATH": f"{tools}:/usr/bin:/bin"}
    assert subprocess.run(command, env=environment, check=False).returncode == 0
    assert log.read_text().splitlines() == ["-o DPkg::Lock::Timeout=900 update",
                                            "install --only-upgrade -y -o DPkg::Lock::Timeout=900 "
                                            "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold vim g++"]
    log.unlink()
    assert subprocess.run(command, env={**environment, "UPDATE_CODE": "100"}, check=False).returncode == 100
    assert log.read_text().splitlines() == ["-o DPkg::Lock::Timeout=900 update"]


@pytest.mark.parametrize("op, packages", [("upgrade-packages", ["vim"]), ("autoremove-packages", None)])
def test_package_jobs_report_the_reboot_marker(tmp_path: Path, op: str, packages: list[str] | None) -> None:
    setup = Setup(tmp_path, f"{op}: {{}}\n")
    request: dict[str, object] = {"op": op} if packages is None else {"op": op, "packages": packages}
    assert setup.call(**request)[0]["result"] == {"exit_code": 0, "output": "done\n", "reboot_required": False}
    setup.reboot_file.write_text("*** System restart required ***\n")
    assert setup.call(**request)[0]["result"] == {"exit_code": 0, "output": "done\n", "reboot_required": True}
    audit = json.loads(setup.audit.lines[-1].removeprefix("AUDIT "))
    assert audit["details"]["reboot_required"] is True and audit["result"] == "allowed"


def test_autoremove_packages(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "autoremove-packages: {}\n")
    setup.jobs.exit_code = 100
    response = setup.call(op="autoremove-packages")
    assert response == [{"ok": True, "result": {"exit_code": 100, "output": "done\n", "reboot_required": False}}]
    command = setup.jobs.commands[0]
    end = command.index("--")
    assert command[0] == "systemd-run" and any(a.startswith("--unit=gustaw-hostops-autoremove-packages-")
                                               for a in command[:end])
    assert "--setenv=DEBIAN_FRONTEND=noninteractive" in command[:end]
    assert command[end + 1:] == ["apt-get", "autoremove", "--purge", "-y", "-o", "DPkg::Lock::Timeout=900",
                                 "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
    with pytest.raises(InvalidRequest):                       # the operation has no arguments
        setup.call(op="autoremove-packages", packages=["vim"])
    with pytest.raises(Refused):
        Setup(tmp_path / "b", "upgrade-packages: {}\n").call(op="autoremove-packages")
    assert len(setup.jobs.commands) == 1


def test_update_compose_services(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_jobs, "_check_existing_parents", lambda path, owner: None)   # the parents of tmp_path
    project = owned_tree(tmp_path / "p")
    (project / "compose.yaml").write_text("services: {}\n")
    (project / "compose.yaml").chmod(0o644)
    setup = Setup(tmp_path, "update-compose-services:\n  - {project: \"*\"}\n")
    setup.engine.add_container(OTHER_ID, "web", {COMPOSE_PROJECT_LABEL: "web", **compose_labels(str(project), "web"),
                                                 COMPOSE_FILES_LABEL: str(project / "compose.yaml")})
    response = setup.call(op="update-compose-services", project="web", services=["web"])
    assert response[0]["ok"] is True
    pull, up = setup.jobs.commands
    assert pull[pull.index("--") + 1:] == ["docker", "compose", "--project-name", "web", "--project-directory",
                                           str(project), "--file", str(project / "compose.yaml"), "pull", "web"]
    assert up[-4:] == ["up", "--detach", "--no-deps", "web"]
    with pytest.raises(InvalidRequest):
        setup.call(op="update-compose-services", project="web", services=["--force"])
    setup.engine.add_container("e" * 64, "x", {}, mounts=[{"Type": "bind", "Source": str(project), "RW": True}])
    with pytest.raises(Refused, match="writable mount"):        # a container can change the compose files
        setup.call(op="update-compose-services", project="web")


@pytest.mark.parametrize("services", [[], ["web"], ["web", "db"]])
def test_compose_up_never_starts_dependencies(services: list[str]) -> None:
    pull, up = host_jobs.compose_commands("p", "/srv/p", ["/srv/p/compose.yaml"], services)
    assert pull[-1 - len(services):] == ["pull", *services]
    assert up[-3 - len(services):] == ["up", "--detach", "--no-deps", *services]


def test_compose_labels_of_a_run_container_are_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_jobs, "_check_existing_parents", lambda path, owner: None)   # the parents of tmp_path
    project = owned_tree(tmp_path / "p")
    fake = owned_tree(tmp_path / "f")
    for folder in (project, fake):
        (folder / "compose.yaml").write_text("services: {}\n")
        (folder / "compose.yaml").chmod(0o644)
    setup = Setup(tmp_path, "update-compose-services:\n  - {project: \"*\"}\n")
    # A container of run-container: its image gives compose labels of a project that does not exist.
    setup.engine.add_container("e" * 64, "run", {CALLER_LABEL: "svc@/x", COMPOSE_PROJECT_LABEL: "evil",
                                                 **compose_labels(str(fake), "evil"),
                                                 COMPOSE_FILES_LABEL: str(fake / "compose.yaml")})
    with pytest.raises(Failed, match="no containers"):
        setup.call(op="update-compose-services", project="evil")
    # The same for the name of a real project: the labels of the run container do not make it ambiguous.
    setup.engine.add_container(OTHER_ID, "web", {COMPOSE_PROJECT_LABEL: "web", **compose_labels(str(project), "web"),
                                                 COMPOSE_FILES_LABEL: str(project / "compose.yaml")})
    setup.engine.add_container("f" * 64, "run2", {CALLER_LABEL: "svc@/x", COMPOSE_PROJECT_LABEL: "web",
                                                  **compose_labels(str(fake), "web"),
                                                  COMPOSE_FILES_LABEL: str(fake / "compose.yaml")})
    assert setup.call(op="update-compose-services", project="web")[0]["ok"] is True
    assert all(str(fake) not in " ".join(command) for command in setup.jobs.commands)


COMPOSE_WITH_ENV_FILES = """\
services:
  web:
    image: x
    env_file:
      - path: ${CONF:?run prepare.sh}/web.env
        required: false
      - ./local.env
"""


class ComposeProject:
    """A compose project with a .env, an env_file in another folder and an env_file in the project folder."""

    def __init__(self, tmp_path: Path, compose: str = COMPOSE_WITH_ENV_FILES) -> None:
        self.folder = owned_tree(tmp_path / "p")
        self.conf = tmp_path / "conf"
        self.conf.mkdir(mode=0o755)
        self.conf.chmod(0o755)
        files = {self.folder / "compose.yaml": compose, self.folder / ".env": f"CONF={self.conf}\n",
                 self.folder / "local.env": "A=1\n", self.conf / "web.env": "TOKEN=x\n"}
        for path, text in files.items():
            path.write_text(text)
            path.chmod(0o644)
        self.setup = Setup(tmp_path, "update-compose-services:\n  - {project: web}\n")
        self.setup.engine.add_container(OTHER_ID, "web", {
            COMPOSE_PROJECT_LABEL: "web", **compose_labels(str(self.folder), "web"),
            COMPOSE_FILES_LABEL: str(self.folder / "compose.yaml")})

    def update(self) -> list[JsonObject]:
        return self.setup.call(op="update-compose-services", project="web")


def test_update_compose_services_checks_the_env_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_jobs, "_check_existing_parents", lambda path, owner: None)   # the parents of tmp_path
    project = ComposeProject(tmp_path)
    assert project.update()[0]["ok"] is True
    for path in (project.folder / ".env", project.conf / "web.env", project.folder / "local.env"):
        path.chmod(0o646)                                       # writable by others
        with pytest.raises(Refused, match="writable by a user other than the owner"):
            project.update()
        path.chmod(0o644)
    env = project.folder / ".env"
    env.rename(project.folder / "env.real")
    env.symlink_to(project.folder / "env.real")                 # a link
    with pytest.raises(Refused, match="cannot be read"):
        project.update()
    env.unlink()
    (project.folder / "env.real").rename(env)
    for source in (project.conf, project.conf / "web.env"):     # a container can change the env file
        project.setup.engine.add_container("e" * 64, "x", {}, mounts=[{"Type": "bind", "Source": str(source), "RW": True}])
        with pytest.raises(Refused, match="writable mount of an env file"):
            project.update()
        project.setup.engine.containers.pop("e" * 64)
    (project.conf / "web.env").unlink()                         # a missing optional env file is no refusal
    assert project.update()[0]["ok"] is True
    assert len(project.setup.jobs.commands) == 4


@pytest.mark.parametrize("compose, env", [
    ("services:\n  web: {image: x, env_file: ${NOPE}/a.env}\n", "CONF=/x\n"),        # a variable that is not set
    ("services:\n  web: {image: x, env_file: '${CONF:?x}/a.env'}\n", ""),              # :? of a missing variable
    ("services:\n  web: {image: x, env_file: '$$x.env'}\n", ""),                       # a literal $
    ("services:\n  web: {image: x, env_file: '${CONF:-$OTHER}/a.env'}\n", ""),         # a nested variable
    ("include: [other.yaml]\nservices: {}\n", ""),                                    # a file that hostops does not check
    ("services:\n  web: {extends: {file: other.yaml, service: web}}\n", ""),
    ("- not a mapping\n", ""),
])
def test_compose_files_that_hostops_cannot_check_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                             compose: str, env: str) -> None:
    monkeypatch.setattr(host_jobs, "_check_existing_parents", lambda path, owner: None)   # the parents of tmp_path
    project = ComposeProject(tmp_path, compose)
    (project.folder / ".env").write_text(env)
    with pytest.raises(Refused):
        project.update()
    assert project.setup.jobs.commands == []


def test_interpolation_of_env_file_paths() -> None:
    variables = {"A": "/a", "EMPTY": ""}
    assert host_jobs.interpolate("${A}/x", variables) == "/a/x"
    assert host_jobs.interpolate("$A/x", variables) == "/a/x"
    assert host_jobs.interpolate("${EMPTY:-/d}/x", variables) == "/d/x"
    assert host_jobs.interpolate("${EMPTY-/d}/x", variables) == "/x"
    assert host_jobs.interpolate("${MISSING-/d}/x", variables) == "/d/x"
    assert host_jobs.interpolate("${A:?message}/x", variables) == "/a/x"
    assert host_jobs.interpolate("${A:+/alt}/x", variables) == "/alt/x"
    assert host_jobs.dotenv(b"# c\nexport A=1\nB='two words'\nC=x #comment\nbad line\n") == {
        "A": "1", "B": "two words", "C": "x"}


def test_parents_of_a_missing_env_file_are_checked(tmp_path: Path) -> None:
    folder = owned_tree(tmp_path)
    (tmp_path / "deployment").chmod(0o777)
    with pytest.raises(Refused, match="parent folder"):
        host_jobs._check_existing_parents(str(folder / "missing" / "web.env"), folder.stat().st_uid)


def test_exec_events_have_no_command_line(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "watch-containers:\n  - {container: app}\n")
    command = "sh -c 'curl -H token-value https://x'"
    setup.engine.events = [
        {"Type": "container", "Action": f"exec_start: {command}", "status": f"exec_start: {command}",
         "Actor": {"ID": APP_ID, "Attributes": {"name": "app", "image": "x", "execID": "e1", "cmd": command,
                                                "com.docker.compose.service": "app"}}},
        {"Type": "container", "Action": "exec_die", "Actor": {"ID": APP_ID, "Attributes": {"name": "app", "exitCode": "0"}}},
        {"Type": "container", "Action": "start", "Actor": {"ID": APP_ID, "Attributes": {"name": "app", "x": "y"}}},
    ]
    server, client = socket.socketpair()
    with server, client:
        thread = threading.Thread(target=setup.dispatcher.handle,
                                  args=({"op": "watch-containers", "containers": ["app"]}, setup.caller, Connection(server)))
        thread.start()
        lines = client.makefile("rb")
        events = [json.loads(base64.b64decode(json.loads(lines.readline())["data"])) for _ in range(3)]
        client.shutdown(socket.SHUT_RDWR)
        thread.join(5)
    assert "token-value" not in json.dumps(events)
    assert events[0]["Action"] == "exec_start" and events[0]["status"] == "exec_start"
    assert events[0]["Actor"]["Attributes"] == {"name": "app", "image": "x", "execID": "e1"}
    assert events[1]["Actor"]["Attributes"] == {"name": "app", "exitCode": "0"}
    assert events[2]["Actor"]["Attributes"] == {"name": "app", "x": "y"}        # other events stay as they are


def test_audit_line_of_a_refusal(tmp_path: Path) -> None:
    setup = Setup(tmp_path, "control-container:\n  - {container: app}\n")
    with pytest.raises(Refused):
        setup.call(op="control-container", container="db", action="stop")
    record = json.loads(setup.audit.lines[-1].removeprefix("AUDIT "))
    assert record["result"] == "refused" and record["op"] == "control-container"
    assert record["details"]["container"] == "db" and record["caller"]["service"] == "svc"
