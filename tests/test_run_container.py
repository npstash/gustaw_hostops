"""Unit tests of run-container: the check against one grant entry and the fixed constraints (DESIGN 6.1.3 and 7.4)."""
from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from fakes import AuditLines, FakeDockerEngine, FakeJobs, identity, write_grants
from gustaw_vaultkeeper.constants import CALLER_LABEL, RUN_CONCURRENT_MAX, RUN_CPUS_MAX, RUN_MEMORY_MAX, RUN_PIDS_MAX
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, GrantsLoader, MountGrant, RunGrant
from gustaw_vaultkeeper.hostops.container_runner import ContainerRunner
from gustaw_vaultkeeper.hostops.dispatcher import OperationDispatcher
from gustaw_vaultkeeper.hostops.host_jobs import HostJobRunner
from gustaw_vaultkeeper.hostops.image_exporter import ImageExporter
from gustaw_vaultkeeper.hostops.run_request import SOCKETS, SourceCheck, covering_entry, parse_run_request
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import InvalidRequest, JsonObject, Refused, RequestError
from gustaw_vaultkeeper.server import Connection

GRANTS = """\
run-container:
  - image: ghcr.io/x/scanner
    networks: [scan-net]
    mounts:
      - {source: /srv/data, mode: ro}
      - {source: "image:*", mode: ro}
    max_timeout_s: 600
  - image: ghcr.io/x/builder
    user: "2000:2000"
    networks: [none]
    mounts:
      - {source: /srv/work, mode: rw}
      - {source: /var/run, mode: rw}
    max_timeout_s: 60
  - image: ghcr.io/x/host-scan
    networks: [none]
    mounts:
      - {source: /, mode: ro}
      - {source: /run, mode: ro}
    max_timeout_s: 60
"""
ENTRY_1 = RunGrant("ghcr.io/x/scanner", None, ("scan-net",), (MountGrant("/srv/data", "ro"), MountGrant("image:*", "ro")), 600)
ENTRY_2 = RunGrant("ghcr.io/x/builder", (2000, 2000), ("none",), (MountGrant("/srv/work", "rw"),), 60)
CALLER = identity("/home/deployer/containers/svc")


def request(**fields: object) -> JsonObject:
    base: JsonObject = {"op": "run-container", "image": "ghcr.io/x/scanner:1.2", "network": "scan-net",
                        "mounts": [{"source": "/srv/data", "target": "/data", "mode": "ro"}], "timeout_s": 300}
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


def check(**fields: object) -> tuple[RunGrant, tuple[int, int]]:
    return covering_entry(parse_run_request(request(**fields)), [ENTRY_1, ENTRY_2], CALLER)


def test_entries_never_combine() -> None:
    with pytest.raises(Refused):        # the image of entry 1 with a mount of entry 2
        check(mounts=[{"source": "/srv/work", "target": "/w", "mode": "rw"}])
    with pytest.raises(Refused):        # the image of entry 2 with the network of entry 1
        check(image="ghcr.io/x/builder:2", user="2000:2000", mounts=[], network="scan-net", timeout_s=30)
    assert check()[0] == ENTRY_1


@pytest.mark.parametrize("fields", [
    {"image": "ghcr.io/x/other:1"},                                                   # another repository
    {"image": "ghcr.io/x/scanner-extra:1"},
    {"mounts": [{"source": "/srv/other", "target": "/data", "mode": "ro"}]},          # a source not in the entry
    {"mounts": [{"source": "/srv/data", "target": "/data", "mode": "rw"}]},           # rw under an ro entry
    {"mounts": [{"source": "/srv/data/sub", "target": "/data", "mode": "ro"}]},       # a sub-folder is another source
    {"network": "bridge"},                                                            # a network not in the entry
    {"timeout_s": 601},                                                               # above max_timeout_s
])
def test_power_arguments_are_checked(fields: dict[str, object]) -> None:
    with pytest.raises(Refused):
        check(**fields)


def test_root_is_refused() -> None:
    with pytest.raises(Refused):
        check(user="0")
    with pytest.raises(Refused):
        check(user="1000:0")
    with pytest.raises(Refused):     # a uid of the entry 2 that is not the uid of the caller
        check(user="2000:2000")
    assert check(image="ghcr.io/x/builder", user="2000:2000", network="none", mounts=[], timeout_s=60)[1] == (2000, 2000)
    root_entry = """run-container:\n  - {image: x, user: "0:0", networks: [none], max_timeout_s: 1}\n"""
    from gustaw_vaultkeeper.grants import Grants, GrantsError, parse_grants
    import yaml
    with pytest.raises(GrantsError, match="root"):
        parse_grants(yaml.safe_load(root_entry), HOSTOPS_SCHEMA, Grants())


def test_any_tag_of_repository_is_allowed() -> None:
    assert check(image="ghcr.io/x/scanner:latest")[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner@sha256:" + "a" * 64)[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner:2@sha256:" + "b" * 64)[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner")[0] == ENTRY_1
    with pytest.raises(InvalidRequest):
        check(image="ghcr.io/x/scanner@sha256:short")


# -- the runner with the fixed constraints ------------------------------------------------------

class Peer:
    """A connection to hostops: the test end reads the response lines."""

    def __init__(self) -> None:
        self.server, self.client = socket.socketpair()
        self.conn = Connection(self.server)

    def lines(self) -> list[str]:
        self.server.shutdown(socket.SHUT_WR)
        data = b""
        while chunk := self.client.recv(65536):
            data += chunk
        return data.decode().splitlines()

    def close(self) -> None:
        self.server.close()
        self.client.close()


def no_timer(seconds: float, action: Callable[[], None]) -> Callable[[], None]:
    return lambda: None


LINKS = {"/var/run": "/run", "/srv/to-run": "/run", "/srv/sockets": "/var/lib/sockets"}
"""The symbolic links of the fake file system: link -> target."""


def fake_realpath(path: str) -> str:
    """os.path.realpath on the fake file system of LINKS."""
    for link, target in LINKS.items():
        if path == link or path.startswith(link + "/"):
            return fake_realpath(target + path[len(link):])
    return path


def fake_stat(devices: dict[str, int]) -> Callable[[str], os.stat_result]:
    """os.stat that gives only the device ID of each path."""
    return lambda path: os.stat_result((0, 0, devices[path], 0, 0, 0, 0, 0, 0, 0))


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]]:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", GRANTS)
    engine = FakeDockerEngine()
    engine.images["ghcr.io/x/scanner:1.2"] = {"Id": "sha256:" + "4" * 64}
    engine.images["sha256:" + "5" * 64] = {"Id": "sha256:" + "5" * 64}
    state = DockerState(engine)
    audit = AuditLines("hostops")
    runner = ContainerRunner(engine, ImageExporter(engine, tmp_path / "exports"), start_timer=no_timer)
    dispatcher = OperationDispatcher(GrantsLoader("hostops", HOSTOPS_SCHEMA, state), engine, state, runner,
                                     HostJobRunner(FakeJobs()), audit.log, sources=SourceCheck(False, fake_realpath))
    yield engine, dispatcher, audit, identity(str(folder))


def run(dispatcher: OperationDispatcher, caller: Identity, **fields: object) -> list[str]:
    peer = Peer()
    try:
        dispatcher.handle(request(**fields), caller, peer.conn)
        return peer.lines()
    finally:
        peer.close()


def test_fixed_constraints_are_applied(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, audit, caller = setup
    engine.output = [("stdout", b"hello\n"), ("stderr", b"warn\n")]
    lines = run(dispatcher, caller, labels={"com.docker.compose.service": "svc", "x": "y"}, env={"TOKEN": "env-value"},
                tmpfs=["/tmp"], args=["--scan", ""],
                mounts=[{"source": "/srv/data", "target": "/data", "mode": "ro"},
                        {"source": "image:sha256:" + "5" * 64, "target": "/image.tar", "mode": "ro"}])
    assert lines[-1] == '{"ok":true,"exit_code":0}' and len(lines) == 3
    body = engine.created[0]
    host = body["HostConfig"]
    assert isinstance(host, dict)
    assert host["ReadonlyRootfs"] is True and host["CapDrop"] == ["ALL"] and host["CapAdd"] == []
    assert host["SecurityOpt"] == ["no-new-privileges:true"] and host["Privileged"] is False
    assert host["Devices"] == [] and host["DeviceRequests"] == []
    assert host["PidMode"] == "" and host["IpcMode"] == "private" and host["UTSMode"] == ""
    assert host["NetworkMode"] == "scan-net" and host["Binds"] == []
    assert host["Memory"] == RUN_MEMORY_MAX and host["PidsLimit"] == RUN_PIDS_MAX
    assert host["NanoCpus"] == RUN_CPUS_MAX * 1_000_000_000
    assert host["LogConfig"] == {"Type": "none", "Config": {}}           # the output goes only through the attach
    mounts = host["Mounts"]
    assert isinstance(mounts, list) and all(m["BindOptions"] == {"NonRecursive": True} and m["ReadOnly"] for m in mounts)
    assert ("export", "sha256:" + "5" * 64) in engine.calls                              # the image mount is a tar file
    assert mounts[1]["Source"].endswith(".tar") and not Path(mounts[1]["Source"]).exists()   # deleted after the run
    assert "Entrypoint" not in body                                         # the entrypoint of the image
    assert body["Labels"] == {CALLER_LABEL: caller.label()}                 # only the labels of hostops
    assert body["Cmd"] == ["--scan", ""] and body["Env"] == ["TOKEN=env-value"]
    assert ("remove", "run1") in engine.calls
    assert "env-value" not in "".join(audit.lines)

    for fields in ({"entrypoint": ["/bin/sh"]}, {"privileged": True}, {"network": "host"},
                   {"mounts": [{"source": "/var/run", "target": "/r", "mode": "rw"}], "image": "ghcr.io/x/builder:1",
                    "network": "none", "timeout_s": 10}):
        with pytest.raises(RequestError):
            run(dispatcher, caller, **fields)
    assert len(engine.created) == 1


def test_default_user_is_caller_uid(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    run(dispatcher, caller)
    assert engine.created[0]["User"] == f"{caller.uid}:{caller.gid}"


def test_concurrent_limit(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    engine.block_output = threading.Event()
    peers = [Peer() for _ in range(RUN_CONCURRENT_MAX)]
    threads = [threading.Thread(target=dispatcher.handle, args=(request(), caller, p.conn)) for p in peers]
    for thread in threads:
        thread.start()
    for _ in range(200):
        if ("start", f"run{RUN_CONCURRENT_MAX}") in engine.calls:
            break
        threading.Event().wait(0.01)
    assert len(engine.created) == RUN_CONCURRENT_MAX
    with pytest.raises(Refused, match="RUN_CONCURRENT_MAX"):
        run(dispatcher, caller)
    assert len(engine.created) == RUN_CONCURRENT_MAX
    engine.block_output.set()
    for thread in threads:
        thread.join(5)
    for peer in peers:
        peer.close()
    run(dispatcher, caller)                     # the slot is free again
    assert len(engine.created) == RUN_CONCURRENT_MAX + 1


def test_docker_counts_the_containers_of_a_caller(
        setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    engine.add_container("e" * 64, "old", {CALLER_LABEL: caller.label()}, running=False)    # a stopped container
    engine.add_container("f" * 64, "other", {CALLER_LABEL: "other@/x"})                     # another caller
    run(dispatcher, caller)
    engine.add_container("e" * 64, "old", {CALLER_LABEL: caller.label()})                   # e.g. of a former hostops
    with pytest.raises(Refused, match="RUN_CONCURRENT_MAX"):
        run(dispatcher, caller)
    assert len(engine.created) == 1


def test_two_starts_of_one_caller_at_the_same_moment(
        setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    engine.block_create = threading.Event()
    engine.block_output = threading.Event()
    errors: list[BaseException] = []

    def start(peer: Peer) -> None:
        try:
            dispatcher.handle(request(), caller, peer.conn)
        except RequestError as exc:
            errors.append(exc)

    peers = [Peer(), Peer()]
    threads = [threading.Thread(target=start, args=(p,)) for p in peers]
    threads[0].start()
    for _ in range(200):
        if engine.created:
            break
        threading.Event().wait(0.01)
    threads[1].start()                          # the first request is in the create call: it holds the lock
    threading.Event().wait(0.1)
    assert len(engine.created) == 1
    engine.block_create.set()
    threads[1].join(5)
    assert len(errors) == 1 and isinstance(errors[0], Refused) and len(engine.created) == 1
    engine.block_output.set()
    threads[0].join(5)
    for peer in peers:
        peer.close()


@pytest.mark.parametrize("source, writable", [
    ("/srv", True),                     # a parent of the source
    ("/srv/data", True),                # the source
    ("/srv", False),                    # a read-only mount is no refusal
    ("/srv/data/sub", True),            # a sub-folder cannot replace the source
    ("/srv/data-2", True),              # a sibling with a common prefix
])
def test_writable_mount_of_a_source_is_refused(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity],
                                               source: str, writable: bool) -> None:
    engine, dispatcher, _, caller = setup
    # A stopped container counts too: it can start again.
    engine.add_container("e" * 64, "x", {}, running=False, mounts=[{"Type": "bind", "Source": source, "RW": writable}])
    refused = writable and source in ("/srv", "/srv/data")
    if refused:
        with pytest.raises(Refused, match="writable mount of a mount source"):
            run(dispatcher, caller)
        assert engine.created == []
    else:
        run(dispatcher, caller)
        assert len(engine.created) == 1


def test_image_mount_needs_no_mount_check(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity],
                                         tmp_path: Path) -> None:
    engine, dispatcher, _, caller = setup
    # The tar files of hostops are not a source of the request: a mount of their folder is no refusal.
    engine.add_container("e" * 64, "x", {}, mounts=[{"Type": "bind", "Source": str(tmp_path / "exports"), "RW": True}])
    run(dispatcher, caller, mounts=[{"source": "image:sha256:" + "5" * 64, "target": "/i.tar", "mode": "ro"}])
    assert len(engine.created) == 1


def test_missing_image_is_pulled(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    engine.pullable.add("ghcr.io/x/scanner:2")
    run(dispatcher, caller, image="ghcr.io/x/scanner:2")
    assert ("pull", "ghcr.io/x/scanner:2") in engine.calls and len(engine.created) == 1
    with pytest.raises(RequestError):
        run(dispatcher, caller, image="ghcr.io/x/scanner:3")      # the pull fails
    assert len(engine.created) == 1


def test_timeout_kills_the_container(tmp_path: Path) -> None:
    engine = FakeDockerEngine()
    engine.images["ghcr.io/x/scanner:1.2"] = {"Id": "x"}
    engine.block_output = threading.Event()
    timers: list[float] = []

    def timer(seconds: float, action: Callable[[], None]) -> Callable[[], None]:
        timers.append(seconds)
        action()                                 # the time is over at once
        return lambda: None

    runner = ContainerRunner(engine, ImageExporter(engine, tmp_path / "exports"), start_timer=timer)
    peer = Peer()
    try:
        runner.run(parse_run_request(request()), CALLER, (1000, 1000), peer.conn)
    finally:
        peer.close()
    assert timers == [300.0] and ("kill", "run1") in engine.calls


def host_scan(source: str) -> JsonObject:
    return {"image": "ghcr.io/x/host-scan:1", "network": "none", "timeout_s": 60,
            "mounts": [{"source": source, "target": "/host", "mode": "ro"}]}


@pytest.mark.parametrize("source", ["/run", "/run/x", "/var/run", "/var/run/docker.sock", "/srv/to-run"])
def test_sources_in_run_are_refused(source: str) -> None:
    with pytest.raises(Refused, match="is in /run"):
        SourceCheck(False, fake_realpath).check(parse_run_request(request(**host_scan(source))))


def test_link_to_run_is_refused(tmp_path: Path) -> None:
    """The default check follows a real symbolic link."""
    (tmp_path / "link").symlink_to("/run")
    with pytest.raises(Refused, match="is in /run"):
        SourceCheck(False).check(parse_run_request(request(**host_scan(str(tmp_path / "link")))))


def test_source_check_follows_the_grant_check(
        setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, audit, caller = setup
    with pytest.raises(Refused):
        run(dispatcher, caller, **host_scan("/run"))
    with pytest.raises(Refused):              # not in the grant entry: the grant check refuses it first
        run(dispatcher, caller, **host_scan("/run/x"))
    reasons = [json.loads(line.removeprefix("AUDIT "))["details"]["reason"] for line in audit.lines]
    assert reasons == ["the mount source /run is in /run", "no single grant entry covers the request"]
    assert engine.created == []


def test_root_is_allowed_with_a_separate_run() -> None:
    check = SourceCheck.at_start(fake_stat({"/": 1, "/run": 2}), fake_realpath)
    assert check.root_bind_unsafe is False
    check.check(parse_run_request(request(**host_scan("/"))))


def test_root_is_allowed_by_the_dispatcher(
        setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    engine.images["ghcr.io/x/host-scan:1"] = {"Id": "sha256:" + "6" * 64}
    run(dispatcher, caller, **host_scan("/"))
    host = engine.created[0]["HostConfig"]
    assert isinstance(host, dict) and isinstance(host["Mounts"], list)
    assert host["Mounts"][0]["Source"] == "/" and host["Mounts"][0]["BindOptions"] == {"NonRecursive": True}


@pytest.mark.parametrize("devices, sockets", [
    ({"/": 1, "/run": 1}, SOCKETS),                                     # /run is not a separate mount
    ({"/": 1, "/run": 2}, ("/srv/sockets/docker.sock", SOCKETS[1])),    # a socket is not under /run
])
def test_root_is_refused_when_unsafe(devices: dict[str, int], sockets: tuple[str, ...],
                                     capsys: pytest.CaptureFixture[str]) -> None:
    check = SourceCheck.at_start(fake_stat(devices), fake_realpath, sockets)
    assert check.root_bind_unsafe is True
    assert "warning" in capsys.readouterr().err
    with pytest.raises(Refused, match="mount source / is refused"):
        check.check(parse_run_request(request(**host_scan("/"))))
    check.check(parse_run_request(request(**host_scan("/srv/data"))))     # other sources stay allowed


def test_each_image_is_exported_once(setup: tuple[FakeDockerEngine, OperationDispatcher, AuditLines, Identity]) -> None:
    engine, dispatcher, _, caller = setup
    full = "sha256:" + "5" * 64
    engine.images["5" * 12] = engine.images["5" * 20] = {"Id": full}       # ID prefixes of the same image
    mounts = [{"source": f"image:{ref}", "target": f"/i{n}.tar", "mode": "ro"}
              for n, ref in enumerate(("5" * 12, "5" * 20, full))]
    run(dispatcher, caller, mounts=mounts)
    assert engine.calls.count(("export", full)) == 1 and len([c for c in engine.calls if c[0] == "export"]) == 1
    host = engine.created[0]["HostConfig"]
    assert isinstance(host, dict) and isinstance(host["Mounts"], list)
    assert len({m["Source"] for m in host["Mounts"]}) == 1


class RecordingApi:
    """The low-level APIClient of the Docker SDK: it records the keyword arguments of each call."""

    def __init__(self) -> None:
        self.calls: dict[str, dict[str, object]] = {}

    def create_container(self, **kwargs: object) -> dict[str, str]:
        self.calls["create_container"] = kwargs
        return {"Id": "x"}

    def remove_container(self, container_id: str, **kwargs: object) -> None:
        self.calls["remove_container"] = kwargs

    def attach(self, container_id: str, **kwargs: object) -> Iterator[object]:
        self.calls["attach"] = kwargs
        return iter([])


def test_sdk_calls_remove_volumes_add_no_proxy_and_attach_without_logs() -> None:
    from gustaw_vaultkeeper.docker_engine import SdkDockerEngine
    engine = object.__new__(SdkDockerEngine)        # without a connection to a Docker Engine
    api = RecordingApi()
    setattr(engine, "_api", api)
    setattr(engine, "_stream_api", api)
    engine.create_container({"Image": "x", "Cmd": [], "User": "1:1", "Env": [], "Labels": {}, "HostConfig": {}})
    engine.remove_container("x")
    assert list(engine.attach_output("x")) == []
    assert api.calls["attach"]["logs"] is False             # the log driver none has no log to read
    assert api.calls["create_container"]["use_config_proxy"] is False      # no proxy variables of root
    assert api.calls["remove_container"] == {"force": True, "v": True}      # no anonymous volume stays
