"""Component tests of the methods other than containers.run, through a peercred-rpc server with a test caller."""
from __future__ import annotations

import base64
import contextlib
import json
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

from daemons import Daemon, caller_of, error_code, hostops, writable
from fakes import OTHER_ID, FakeDockerEngine, FakeJobs, compose_labels, write_grants
from gustaw_hostops import host_jobs
from gustaw_hostops.constants import CALLER_LABEL, COMPOSE_FILES_LABEL, COMPOSE_PROJECT_LABEL
from peercred_rpc import ContainerMount

APP_ID = "a" * 64
NOT_GRANTED, FAILED, INVALID_PARAMS = -32001, -32002, -32602


@contextmanager
def started(tmp_path: Path, grants: str, mounts: Sequence[ContainerMount] = (),
            engine: FakeDockerEngine | None = None) -> Iterator[Daemon]:
    """hostops with the grants of the caller in tmp_path/deploy, and the container app with an Env.

    `mounts` are the container mounts of the host. `engine` keeps the containers of an earlier daemon.
    """
    write_grants(tmp_path / "deploy", "hostops", grants)
    if engine is None:
        engine = FakeDockerEngine()
        engine.add_container(APP_ID, "app", {}, env=["SECRET=1"])
    with hostops(tmp_path, engine, caller_of(tmp_path / "deploy"), FakeJobs(), mounts=mounts) as daemon:
        yield daemon


def test_list_methods_remove_env(tmp_path: Path) -> None:
    with started(tmp_path, "containers.list: {}\nimages.list: {}\n") as daemon:
        for method in ("containers.list", "images.list"):
            response = daemon.request(method, {})
            assert error_code(response) is None
            text = json.dumps(response)
            assert '"Env"' not in text and "SECRET" not in text and "PATH=/bin" not in text
        assert json.dumps(daemon.request("containers.list")).count('"Id"') == 1
    with started(tmp_path / "b", "images.list: {}\n") as daemon:
        assert error_code(daemon.request("containers.list")) == NOT_GRANTED


def test_read_file_needs_pair(tmp_path: Path) -> None:
    with started(tmp_path, "containers.read_file:\n  - {container: app, path: /etc/one}\n") as daemon:
        daemon.engine.add_container(OTHER_ID, "db", {})
        daemon.engine.files[(APP_ID, "/etc/one")] = b"content one"
        response = daemon.request("containers.read_file", {"container": "app", "path": "/etc/one"})
        assert response == [{"jsonrpc": "2.0", "id": 7, "result": {"data": "Y29udGVudCBvbmU="}}]
        assert error_code(daemon.request("containers.read_file", {"container": "app", "path": "/etc/two"})) == NOT_GRANTED
        assert error_code(daemon.request("containers.read_file", {"container": "db", "path": "/etc/one"})) == NOT_GRANTED
        for path in ("/etc/../etc/one", "etc/one"):
            assert error_code(daemon.request("containers.read_file", {"container": "app", "path": path})) == INVALID_PARAMS


def test_container_name_is_not_an_id_prefix(tmp_path: Path) -> None:
    with started(tmp_path, "containers.control:\n  - {container: aaaa}\n") as daemon:
        # "aaaa" is a prefix of the ID of the container app.
        assert error_code(daemon.request("containers.control", {"container": "aaaa", "action": "restart"})) == FAILED
        assert "does not exist" in daemon.reason()
        assert not [c for c in daemon.engine.calls if c[0] == "restart"]


def test_control_container(tmp_path: Path) -> None:
    with started(tmp_path, "containers.control:\n  - {container: app}\n") as daemon:
        assert daemon.request("containers.control", {"container": "app", "action": "restart"})[-1]["result"] == {}
        assert ("restart", APP_ID) in daemon.engine.calls
        assert error_code(daemon.request("containers.control", {"container": "app", "action": "remove"})) == INVALID_PARAMS
        assert error_code(daemon.request("containers.control", {"container": "db", "action": "stop"})) == NOT_GRANTED
        assert error_code(daemon.request("containers.control", {"container": "app", "action": "stop",
                                                                "force": True})) == INVALID_PARAMS


def test_watch_takes_exactly_one_container(tmp_path: Path) -> None:
    with started(tmp_path, "containers.watch:\n  - {container: app}\n  - {container: db}\n") as daemon:
        assert error_code(daemon.request("containers.watch", {"containers": ["app", "db"]})) == INVALID_PARAMS
        assert error_code(daemon.request("containers.watch", {"containers": []})) == INVALID_PARAMS
        assert error_code(daemon.request("containers.watch", {"containers": ["other"]})) == NOT_GRANTED


def test_watch_fails_when_the_docker_events_stop(tmp_path: Path) -> None:
    with started(tmp_path, "containers.watch:\n  - {container: app}\n") as daemon:
        daemon.engine.events = [{"Type": "container", "Action": "start", "Actor": {"Attributes": {"name": "app"}}}]
        with daemon.connect() as client, client.makefile("rb") as lines:
            client.sendall(b'{"jsonrpc": "2.0", "id": 1, "method": "containers.watch", '
                           b'"params": {"containers": ["app"]}}\n')
            first = json.loads(lines.readline())
            assert first["method"] == "stream.data" and first["params"]["stream"] == "event"
            for _ in range(200):
                if daemon.engine.streams:
                    break
                time.sleep(0.01)
            daemon.engine.streams[0].stop()
            assert json.loads(lines.readline())["error"]["code"] == FAILED
            assert lines.readline() == b""                      # the connection closes after a stream method
        record = daemon.records()[-1]
        assert record["op"] == "containers.watch" and record["result"] == "allowed"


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


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_deploy_script_owner_checks(tmp_path: Path) -> None:
    folder = owned_tree(tmp_path / "t")
    with started(tmp_path, f"deploy.run_script:\n  - {{folder: {folder}}}\n") as daemon:
        response = daemon.request("deploy.run_script", {"folder": str(folder)})
        assert response[-1]["result"] == {"exit_code": 0, "output": "done\n"}
        command = daemon.jobs.commands[0]
        assert command[0] == "systemd-run" and f"--working-directory={folder}" in command
        assert command[-2:] == ["--", str(folder / "deploy.sh")]

        (folder / "deploy.sh").chmod(0o757)                         # the script is writable by others
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) == NOT_GRANTED
        assert "deploy.sh is writable" in daemon.reason()
        (folder / "deploy.sh").chmod(0o755)
        folder.chmod(0o757)                                         # the folder is writable by others
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) == NOT_GRANTED
        assert "writable" in daemon.reason()
        folder.chmod(0o755)
        (folder / "deploy.sh").chmod(0o644)                         # the script is not executable
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) == NOT_GRANTED
        assert "not executable" in daemon.reason()
        (folder / "deploy.sh").chmod(0o755)
        # A folder that no entry gives, and a path that is not normalized.
        assert error_code(daemon.request("deploy.run_script", {"folder": str(tmp_path)})) == NOT_GRANTED
        assert error_code(daemon.request("deploy.run_script", {"folder": f"{folder}/."})) == INVALID_PARAMS
        assert len(daemon.jobs.commands) == 1


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_deploy_script_writable_mount_is_refused(tmp_path: Path) -> None:
    folder = owned_tree(tmp_path / "t")
    grants = f"deploy.run_script:\n  - {{folder: {folder}}}\n"
    for source in (folder, folder.parent, folder / "deploy.sh"):
        with started(tmp_path, grants, mounts=[writable(source)]) as daemon:
            assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) == NOT_GRANTED
            assert "writable mount" in daemon.reason()             # a container can change deploy.sh
            assert daemon.jobs.commands == []
    read_only = ContainerMount("e" * 64, str(folder), writable=False)
    with started(tmp_path, grants, mounts=[read_only]) as daemon:
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) is None


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_deploy_script_parents_are_checked(tmp_path: Path) -> None:
    folder = owned_tree(tmp_path / "t")
    (tmp_path / "t" / "deployment").chmod(0o777)                # a parent is writable by others
    with started(tmp_path, f"deploy.run_script:\n  - {{folder: {folder}}}\n") as daemon:
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) == NOT_GRANTED
        assert "parent" in daemon.reason()
        assert daemon.jobs.commands == []
        (tmp_path / "t" / "deployment").chmod(0o755)
        assert error_code(daemon.request("deploy.run_script", {"folder": str(folder)})) is None


@pytest.mark.parametrize("names", [["-oAPT::x"], ["vim; rm -rf /"], ["a b"], ["$(id)"], ["Vim"], ["x"], [], "vim"])
def test_package_names_are_checked(tmp_path: Path, names: object) -> None:
    with started(tmp_path, "packages.upgrade: {}\n") as daemon:
        assert error_code(daemon.request("packages.upgrade", {"packages": names})) == INVALID_PARAMS
        assert daemon.jobs.commands == []


def test_valid_package_names_are_upgraded(tmp_path: Path) -> None:
    with started(tmp_path, "packages.upgrade: {}\n") as daemon:
        response = daemon.request("packages.upgrade", {"packages": ["libssl3t64", "g++", "python3.12"]})
        assert response[-1]["result"] == {"exit_code": 0, "output": "done\n", "reboot_required": False}
        assert len(daemon.jobs.commands) == 1                      # update and upgrade in one transient unit
        command = daemon.jobs.commands[0]
    end = command.index("--")
    assert "--setenv=DEBIAN_FRONTEND=noninteractive" in command[:end]
    assert command[end + 1:end + 3] == ["/bin/sh", "-c"]
    assert command[end + 3] == 'apt-get -o DPkg::Lock::Timeout=900 update && exec apt-get install --only-upgrade "$@"'
    assert command[end + 5:] == ["-y", "-o", "DPkg::Lock::Timeout=900", "-o", "Dpkg::Options::=--force-confdef", "-o",
                                 "Dpkg::Options::=--force-confold", "libssl3t64", "g++", "python3.12"]


@pytest.mark.parametrize("method, packages", [("packages.upgrade", ["vim"]), ("packages.autoremove", None)])
def test_package_jobs_wait_for_the_lock_and_skip_needrestart(tmp_path: Path, method: str,
                                                             packages: list[str] | None) -> None:
    with started(tmp_path, f"{method}: {{}}\n") as daemon:
        daemon.request(method, {} if packages is None else {"packages": packages})
        command = daemon.jobs.commands[0]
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


@pytest.mark.parametrize("method, packages", [("packages.upgrade", ["vim"]), ("packages.autoremove", None)])
def test_package_jobs_report_the_reboot_marker(tmp_path: Path, method: str, packages: list[str] | None) -> None:
    params: dict[str, object] = {} if packages is None else {"packages": packages}
    with started(tmp_path, f"{method}: {{}}\n") as daemon:
        assert daemon.request(method, params)[-1]["result"] == {"exit_code": 0, "output": "done\n",
                                                                 "reboot_required": False}
        daemon.reboot_file.write_text("*** System restart required ***\n")
        assert daemon.request(method, params)[-1]["result"] == {"exit_code": 0, "output": "done\n",
                                                                 "reboot_required": True}
        record = daemon.records()[-1]
    details = record["details"]
    assert isinstance(details, dict) and details["reboot_required"] is True and record["result"] == "allowed"


def test_autoremove_packages(tmp_path: Path) -> None:
    with started(tmp_path, "packages.autoremove: {}\n") as daemon:
        daemon.jobs.exit_code = 100
        response = daemon.request("packages.autoremove")
        assert response[-1]["result"] == {"exit_code": 100, "output": "done\n", "reboot_required": False}
        command = daemon.jobs.commands[0]
        end = command.index("--")
        assert command[0] == "systemd-run" and any(a.startswith("--unit=gustaw-hostops-packages-autoremove-")
                                                   for a in command[:end])
        assert "--setenv=DEBIAN_FRONTEND=noninteractive" in command[:end]
        assert command[end + 1:] == ["apt-get", "autoremove", "--purge", "-y", "-o", "DPkg::Lock::Timeout=900",
                                     "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
        # The method has no parameters.
        assert error_code(daemon.request("packages.autoremove", {"packages": ["vim"]})) == INVALID_PARAMS
        assert len(daemon.jobs.commands) == 1
    with started(tmp_path / "b", "packages.upgrade: {}\n") as daemon:
        assert error_code(daemon.request("packages.autoremove")) == NOT_GRANTED


def add_project(engine: FakeDockerEngine, cid: str, name: str, folder: Path, project: str, *,
                caller: bool = False) -> None:
    labels = {COMPOSE_PROJECT_LABEL: project, **compose_labels(str(folder), name),
              COMPOSE_FILES_LABEL: str(folder / "compose.yaml")}
    if caller:
        labels[CALLER_LABEL] = "svc@/x"
    engine.add_container(cid, name, labels)


def write_compose(folder: Path, text: str = "services: {}\n") -> None:
    (folder / "compose.yaml").write_text(text)
    (folder / "compose.yaml").chmod(0o644)


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_update_compose_services(tmp_path: Path) -> None:
    project = owned_tree(tmp_path / "p")
    write_compose(project)
    with started(tmp_path, "compose.update_services:\n  - {project: \"*\"}\n") as daemon:
        add_project(daemon.engine, OTHER_ID, "web", project, "web")
        response = daemon.request("compose.update_services", {"project": "web", "services": ["web"]})
        assert error_code(response) is None
        pull, up = daemon.jobs.commands
        assert pull[pull.index("--") + 1:] == ["docker", "compose", "--project-name", "web", "--project-directory",
                                               str(project), "--file", str(project / "compose.yaml"), "pull", "web"]
        assert up[-4:] == ["up", "--detach", "--no-deps", "web"]
        assert error_code(daemon.request("compose.update_services", {"project": "web",
                                                                     "services": ["--force"]})) == INVALID_PARAMS
        assert error_code(daemon.request("compose.update_services", {"project": "Web"})) == INVALID_PARAMS
        engine = daemon.engine
    for source in (project, project / "compose.yaml"):                # a container can change the compose files
        with started(tmp_path, "compose.update_services:\n  - {project: \"*\"}\n", [writable(source)],
                     engine) as daemon:
            assert error_code(daemon.request("compose.update_services", {"project": "web"})) == NOT_GRANTED
            assert "writable mount" in daemon.reason()


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_update_compose_services_needs_the_project_or_any(tmp_path: Path) -> None:
    project = owned_tree(tmp_path / "p")
    write_compose(project)
    with started(tmp_path, "compose.update_services:\n  - {project: web}\n") as daemon:
        add_project(daemon.engine, OTHER_ID, "web", project, "web")
        assert error_code(daemon.request("compose.update_services", {"project": "web"})) is None
        assert error_code(daemon.request("compose.update_services", {"project": "db"})) == NOT_GRANTED


@pytest.mark.target
@pytest.mark.target_safe_parents
@pytest.mark.parametrize("compose_steps, pull_code", [(2, 0), (1, 1)])
def test_compose_up_runs_only_after_a_successful_pull(tmp_path: Path,
                                                      compose_steps: int, pull_code: int) -> None:
    project = owned_tree(tmp_path / "p")
    write_compose(project)
    with started(tmp_path, "compose.update_services:\n  - {project: web}\n") as daemon:
        add_project(daemon.engine, OTHER_ID, "web", project, "web")
        daemon.jobs.exit_code = pull_code
        response = daemon.request("compose.update_services", {"project": "web"})
        assert response[-1]["result"] == {"exit_code": pull_code, "output": "done\n"}
        assert len(daemon.jobs.commands) == compose_steps


@pytest.mark.parametrize("services", [[], ["web"], ["web", "db"]])
def test_compose_up_never_starts_dependencies(services: list[str]) -> None:
    pull, up = host_jobs.compose_commands("p", "/srv/p", ["/srv/p/compose.yaml"], services)
    assert pull[-1 - len(services):] == ["pull", *services]
    assert up[-3 - len(services):] == ["up", "--detach", "--no-deps", *services]


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_compose_labels_of_a_run_container_are_ignored(tmp_path: Path) -> None:
    project = owned_tree(tmp_path / "p")
    fake = owned_tree(tmp_path / "f")
    for folder in (project, fake):
        write_compose(folder)
    with started(tmp_path, "compose.update_services:\n  - {project: \"*\"}\n") as daemon:
        # A container of containers.run: its image gives compose labels of a project that does not exist.
        add_project(daemon.engine, "e" * 64, "run", fake, "evil", caller=True)
        assert error_code(daemon.request("compose.update_services", {"project": "evil"})) == FAILED
        assert "no containers" in daemon.reason()
        # The same for the name of a real project: the labels of the run container do not make it ambiguous.
        add_project(daemon.engine, OTHER_ID, "web", project, "web")
        add_project(daemon.engine, "f" * 64, "run2", fake, "web", caller=True)
        assert error_code(daemon.request("compose.update_services", {"project": "web"})) is None
        assert all(str(fake) not in " ".join(command) for command in daemon.jobs.commands)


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

    GRANTS = "compose.update_services:\n  - {project: web}\n"

    def __init__(self, tmp_path: Path, compose: str = COMPOSE_WITH_ENV_FILES) -> None:
        self.tmp_path = tmp_path
        self.folder = owned_tree(tmp_path / "p")
        self.conf = tmp_path / "conf"
        self.conf.mkdir(mode=0o755)
        self.conf.chmod(0o755)
        files = {self.folder / "compose.yaml": compose, self.folder / ".env": f"CONF={self.conf}\n",
                 self.folder / "local.env": "A=1\n", self.conf / "web.env": "TOKEN=x\n"}
        for path, text in files.items():
            path.write_text(text)
            path.chmod(0o644)
        self.engine = FakeDockerEngine()
        add_project(self.engine, OTHER_ID, "web", self.folder, "web")

    def started(self, mounts: Sequence[ContainerMount] = ()) -> contextlib.AbstractContextManager[Daemon]:
        return started(self.tmp_path, self.GRANTS, mounts, self.engine)


def update(daemon: Daemon) -> int | None:
    return error_code(daemon.request("compose.update_services", {"project": "web"}))


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_update_compose_services_checks_the_env_files(tmp_path: Path) -> None:
    project = ComposeProject(tmp_path)
    with project.started() as daemon:
        assert update(daemon) is None
        for path in (project.folder / ".env", project.conf / "web.env", project.folder / "local.env"):
            path.chmod(0o646)                                       # writable by others
            assert update(daemon) == NOT_GRANTED
            assert "writable by a user other than its owner" in daemon.reason()
            path.chmod(0o644)
        env = project.folder / ".env"
        env.rename(project.folder / "env.real")
        env.symlink_to(project.folder / "env.real")                 # a link
        assert update(daemon) == NOT_GRANTED
        assert "symbolic link" in daemon.reason()
        env.unlink()
        (project.folder / "env.real").rename(env)
        project.conf.chmod(0o777)                                   # a parent folder of an env file
        assert update(daemon) == NOT_GRANTED
        project.conf.chmod(0o755)
        assert len(daemon.jobs.commands) == 2
    for source in (project.conf, project.conf / "web.env"):        # a container can change the env file
        with project.started([writable(source)]) as daemon:
            assert update(daemon) == NOT_GRANTED
            assert "writable mount" in daemon.reason()
    (project.conf / "web.env").unlink()                             # a missing optional env file is no refusal
    with project.started() as daemon:
        assert update(daemon) is None
    project.conf.rmdir()                                            # also with a missing parent folder
    with project.started() as daemon:
        assert update(daemon) is None


@pytest.mark.target
@pytest.mark.target_safe_parents
@pytest.mark.parametrize("compose, env", [
    ("services:\n  web: {image: x, env_file: ${NOPE}/a.env}\n", "CONF=/x\n"),        # a variable that is not set
    ("services:\n  web: {image: x, env_file: '${CONF:?x}/a.env'}\n", ""),              # :? of a missing variable
    ("services:\n  web: {image: x, env_file: '$$x.env'}\n", ""),                       # a literal $
    ("services:\n  web: {image: x, env_file: '${CONF:-$OTHER}/a.env'}\n", ""),         # a nested variable
    ("include: [other.yaml]\nservices: {}\n", ""),                                    # a file that hostops does not check
    ("services:\n  web: {extends: {file: other.yaml, service: web}}\n", ""),
    ("- not a mapping\n", ""),
])
def test_compose_files_that_hostops_cannot_check_are_refused(tmp_path: Path,
                                                             compose: str, env: str) -> None:
    project = ComposeProject(tmp_path, compose)
    (project.folder / ".env").write_text(env)
    with project.started() as daemon:
        assert update(daemon) == NOT_GRANTED
        assert daemon.jobs.commands == []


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


@pytest.mark.target
@pytest.mark.target_safe_parents
def test_parents_of_a_missing_env_file_are_checked(tmp_path: Path) -> None:
    project = ComposeProject(tmp_path)
    (project.conf / "web.env").unlink()
    (project.conf / "sub").mkdir()
    (project.folder / ".env").write_text(f"CONF={project.conf}/sub/missing\n")
    project.conf.chmod(0o777)                                       # an existing parent is writable by others
    with project.started() as daemon:
        assert update(daemon) == NOT_GRANTED
        assert "writable by a user other than its owner" in daemon.reason()


def test_exec_events_have_no_command_line(tmp_path: Path) -> None:
    command = "sh -c 'curl -H token-value https://x'"
    with started(tmp_path, "containers.watch:\n  - {container: app}\n") as daemon:
        daemon.engine.events = [
            {"Type": "container", "Action": f"exec_start: {command}", "status": f"exec_start: {command}",
             "Actor": {"ID": APP_ID, "Attributes": {"name": "app", "image": "x", "execID": "e1", "cmd": command,
                                                    "com.docker.compose.service": "app"}}},
            {"Type": "container", "Action": "start", "Actor": {"ID": OTHER_ID, "Attributes": {"name": "db"}}},
            {"Type": "container", "Action": "exec_die", "Actor": {"ID": APP_ID,
                                                                  "Attributes": {"name": "app", "exitCode": "0"}}},
            {"Type": "container", "Action": "start", "Actor": {"ID": APP_ID, "Attributes": {"name": "app", "x": "y"}}},
        ]
        with daemon.connect() as client, client.makefile("rb") as lines:
            client.sendall(b'{"jsonrpc": "2.0", "id": 1, "method": "containers.watch", '
                           b'"params": {"containers": ["app"]}}\n')
            notes = [json.loads(lines.readline()) for _ in range(3)]
        for _ in range(200):                                        # the daemon closes the Docker events stream
            if daemon.engine.streams and daemon.engine.streams[0].closed.is_set():
                break
            time.sleep(0.01)
        assert daemon.engine.streams[0].closed.is_set()
    assert all(n["method"] == "stream.data" and n["params"]["stream"] == "event" and "id" not in n for n in notes)
    events = [json.loads(base64.b64decode(n["params"]["data"])) for n in notes]
    assert "token-value" not in json.dumps(events)
    assert events[0]["Action"] == "exec_start" and events[0]["status"] == "exec_start"
    assert events[0]["Actor"]["Attributes"] == {"name": "app", "image": "x", "execID": "e1"}
    assert events[1]["Actor"]["Attributes"] == {"name": "app", "exitCode": "0"}   # the event of db is not sent
    assert events[2]["Actor"]["Attributes"] == {"name": "app", "x": "y"}        # other events stay as they are


def test_audit_line_of_a_refusal(tmp_path: Path) -> None:
    with started(tmp_path, "containers.control:\n  - {container: app}\n") as daemon:
        assert error_code(daemon.request("containers.control", {"container": "db", "action": "stop"})) == NOT_GRANTED
        record = daemon.records()[-1]
    details, caller = record["details"], record["caller"]
    assert record["result"] == "refused" and record["op"] == "containers.control" and record["daemon"] == "hostops"
    assert isinstance(details, dict) and details["container"] == "db"
    assert isinstance(caller, dict) and caller["service"] == "svc"


def test_invalid_grant_entry_refuses_each_request(tmp_path: Path) -> None:
    with started(tmp_path, "containers.list: {}\ncontainers.control:\n  - {container: app, extra: x}\n") as daemon:
        assert error_code(daemon.request("containers.list")) == NOT_GRANTED
        assert "not valid" in daemon.reason()
    with started(tmp_path / "b", "containers.list: {}\nlist-containers: {}\n") as daemon:   # an old method name
        assert error_code(daemon.request("containers.list")) == NOT_GRANTED
