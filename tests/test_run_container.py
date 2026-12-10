"""Tests of containers.run: the check against one grant entry and the fixed constraints."""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

from daemons import Daemon, Message, caller_of, error_code, hostops, writable
from fakes import FakeDockerEngine, write_grants
from gustaw_hostops.constants import CALLER_LABEL, RUN_CONCURRENT_MAX, RUN_CPUS_MAX, RUN_MEMORY_MAX, RUN_PIDS_MAX
from gustaw_hostops.container_runner import caller_label
from gustaw_hostops.run_request import (SOCKETS, MountGrant, RunGrant, SourceCheck, covering_entry,
                                        parse_run_grant, parse_run_request)
from peercred_rpc import ContainerMount, InvalidGrant, InvalidParams, NotGranted, Params

GRANTS = """\
containers.run:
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
CALLER = caller_of("/home/deployer/containers/svc")
NOT_GRANTED, FAILED, INVALID_PARAMS = -32001, -32002, -32602


def request(**fields: object) -> dict[str, object]:
    base: dict[str, object] = {"image": "ghcr.io/x/scanner:1.2", "network": "scan-net",
                               "mounts": [{"source": "/srv/data", "target": "/data", "mode": "ro"}], "timeout_s": 300}
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


def check(**fields: object) -> tuple[RunGrant, tuple[int, int]]:
    return covering_entry(parse_run_request(Params(request(**fields))), [ENTRY_1, ENTRY_2], CALLER)


def test_entries_never_combine() -> None:
    with pytest.raises(NotGranted):     # the image of entry 1 with a mount of entry 2
        check(mounts=[{"source": "/srv/work", "target": "/w", "mode": "rw"}])
    with pytest.raises(NotGranted):     # the image of entry 2 with the network of entry 1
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
    with pytest.raises(NotGranted):
        check(**fields)


def test_root_is_refused() -> None:
    with pytest.raises(NotGranted):
        check(user="0:0")
    with pytest.raises(NotGranted):
        check(user="1000:0")
    with pytest.raises(NotGranted):     # a uid of the entry 2 that is not the uid of the caller
        check(user="2000:2000")
    assert check(image="ghcr.io/x/builder", user="2000:2000", network="none", mounts=[], timeout_s=60)[1] == (2000, 2000)
    with pytest.raises(InvalidParams):  # the user must give the UID and the GID
        check(user="1000")
    root_entry = yaml.safe_load("""{image: x, user: "0:0", networks: [none], max_timeout_s: 1}""")
    with pytest.raises(InvalidGrant, match="root"):
        parse_run_grant(root_entry)


def test_any_tag_of_repository_is_allowed() -> None:
    assert check(image="ghcr.io/x/scanner:latest")[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner@sha256:" + "a" * 64)[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner:2@sha256:" + "b" * 64)[0] == ENTRY_1
    assert check(image="ghcr.io/x/scanner")[0] == ENTRY_1
    with pytest.raises(InvalidParams):
        check(image="ghcr.io/x/scanner@sha256:short")


# -- the runner with the fixed constraints, through the server -----------------------------------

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


@contextmanager
def scanner_daemon(tmp_path: Path, mounts: Sequence[ContainerMount] = ()) -> Iterator[Daemon]:
    """hostops with GRANTS, the images of the requests, and the container mounts `mounts` of the host."""
    write_grants(tmp_path / "deploy", "hostops", GRANTS)
    engine = FakeDockerEngine()
    engine.images["ghcr.io/x/scanner:1.2"] = {"Id": "sha256:" + "4" * 64}
    engine.images["sha256:" + "5" * 64] = {"Id": "sha256:" + "5" * 64}
    with hostops(tmp_path, engine, sources=SourceCheck(False, fake_realpath), start_timer=no_timer,
                 mounts=mounts) as running:
        yield running


@pytest.fixture
def daemon(tmp_path: Path) -> Iterator[Daemon]:
    with scanner_daemon(tmp_path) as running:
        yield running


def run(daemon: Daemon, **fields: object) -> list[Message]:
    return daemon.request("containers.run", request(**fields))


def test_fixed_constraints_are_applied(daemon: Daemon) -> None:
    engine = daemon.engine
    engine.output = [("stdout", b"hello\n"), ("stderr", b"warn\n")]
    lines = run(daemon, env={"TOKEN": "env-value"}, tmpfs=["/tmp"], args=["--scan", ""],
                mounts=[{"source": "/srv/data", "target": "/data", "mode": "ro"},
                        {"source": "image:sha256:" + "5" * 64, "target": "/image.tar", "mode": "ro"}])
    assert lines[-1] == {"jsonrpc": "2.0", "id": 7, "result": {"exit_code": 0}} and len(lines) == 3
    assert [line["params"] for line in lines[:2]] == [{"stream": "stdout", "data": "aGVsbG8K"},
                                                      {"stream": "stderr", "data": "d2Fybgo="}]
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
    assert body["Labels"] == {CALLER_LABEL: caller_label(caller_of(daemon.reboot_file.parent / "deploy"))}
    assert body["Cmd"] == ["--scan", ""] and body["Env"] == ["TOKEN=env-value"]
    assert ("remove", "run1") in engine.calls
    assert "env-value" not in "".join(daemon.audit.lines)

    for fields, code in (({"entrypoint": ["/bin/sh"]}, INVALID_PARAMS), ({"privileged": True}, INVALID_PARAMS),
                         ({"labels": {"x": "y"}}, INVALID_PARAMS), ({"network": "host"}, NOT_GRANTED),
                         ({"network": "container:db"}, NOT_GRANTED),
                         ({"mounts": [{"source": "/var/run", "target": "/r", "mode": "rw"}],
                           "image": "ghcr.io/x/builder:1", "network": "none", "timeout_s": 10}, NOT_GRANTED)):
        assert error_code(run(daemon, **fields)) == code, fields
    assert len(engine.created) == 1


def test_default_user_is_caller_uid(daemon: Daemon) -> None:
    run(daemon)
    assert daemon.engine.created[0]["User"] == "1000:1000"


def start_in_thread(daemon: Daemon, results: list[list[Message]]) -> threading.Thread:
    thread = threading.Thread(target=lambda: results.append(run(daemon)))
    thread.start()
    return thread


def wait_for(condition: Callable[[], bool]) -> None:
    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("the condition did not become true")


def test_concurrent_limit(daemon: Daemon) -> None:
    engine = daemon.engine
    engine.block_output = threading.Event()
    results: list[list[Message]] = []
    threads = [start_in_thread(daemon, results) for _ in range(RUN_CONCURRENT_MAX)]
    wait_for(lambda: ("start", f"run{RUN_CONCURRENT_MAX}") in engine.calls)
    assert len(engine.created) == RUN_CONCURRENT_MAX
    assert error_code(run(daemon)) == NOT_GRANTED
    assert "RUN_CONCURRENT_MAX" in daemon.reason()
    assert len(engine.created) == RUN_CONCURRENT_MAX
    engine.block_output.set()
    for thread in threads:
        thread.join(5)
    assert all(error_code(lines) is None for lines in results)
    run(daemon)                                 # the slot is free again
    assert len(engine.created) == RUN_CONCURRENT_MAX + 1


def test_docker_counts_the_containers_of_a_caller(daemon: Daemon) -> None:
    engine = daemon.engine
    label = caller_label(caller_of(daemon.reboot_file.parent / "deploy"))
    engine.add_container("e" * 64, "old", {CALLER_LABEL: label}, running=False)    # a stopped container
    engine.add_container("f" * 64, "other", {CALLER_LABEL: "other@/x"})            # another caller
    assert error_code(run(daemon)) is None
    engine.add_container("e" * 64, "old", {CALLER_LABEL: label})                   # e.g. of a former hostops
    assert error_code(run(daemon)) == NOT_GRANTED
    assert len(engine.created) == 1


def test_two_starts_of_one_caller_at_the_same_moment(daemon: Daemon) -> None:
    engine = daemon.engine
    engine.block_create = threading.Event()
    engine.block_output = threading.Event()
    results: list[list[Message]] = []
    first = start_in_thread(daemon, results)
    wait_for(lambda: bool(engine.created))
    second = start_in_thread(daemon, results)  # the first request is in the create call: it holds the lock
    time.sleep(0.1)
    assert len(engine.created) == 1
    engine.block_create.set()
    second.join(5)
    assert len(results) == 1 and error_code(results[0]) == NOT_GRANTED and len(engine.created) == 1
    engine.block_output.set()
    first.join(5)
    assert error_code(results[1]) is None


@pytest.mark.parametrize("source, writable", [
    ("/srv", True),                     # a parent of the source
    ("/srv/data", True),                # the source
    ("/srv", False),                    # a read-only mount is no refusal
    ("/srv/data/sub", True),            # a sub-folder cannot replace the source
    ("/srv/data-2", True),              # a sibling with a common prefix
])
def test_writable_mount_of_a_source_is_refused(tmp_path: Path, source: str, writable: bool) -> None:
    with scanner_daemon(tmp_path, [ContainerMount("e" * 64, source, writable)]) as daemon:
        if writable and source in ("/srv", "/srv/data"):
            assert error_code(run(daemon)) == NOT_GRANTED
            assert "writable mount of /srv/data" in daemon.reason()
            assert daemon.engine.created == []
        else:
            assert error_code(run(daemon)) is None
            assert len(daemon.engine.created) == 1


def test_source_that_others_can_write_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "shared"
    source.mkdir()
    source.chmod(0o777)
    grants = GRANTS.replace("/srv/data", str(source))
    with scanner_daemon(tmp_path) as daemon:
        write_grants(tmp_path / "deploy", "hostops", grants)
        mounts = [{"source": str(source), "target": "/data", "mode": "ro"}]
        assert error_code(run(daemon, mounts=mounts)) == NOT_GRANTED
        assert "writable by a user other than its owner" in daemon.reason()
        source.chmod(0o755)
        assert error_code(run(daemon, mounts=mounts)) is None


def test_image_mount_needs_no_mount_check(tmp_path: Path) -> None:
    # The tar files of hostops are not a source of the request: a mount of their folder is no refusal.
    with scanner_daemon(tmp_path, [writable(tmp_path / "exports")]) as daemon:
        run(daemon, mounts=[{"source": "image:sha256:" + "5" * 64, "target": "/i.tar", "mode": "ro"}])
        assert len(daemon.engine.created) == 1


def test_missing_image_is_pulled(daemon: Daemon) -> None:
    engine = daemon.engine
    engine.pullable.add("ghcr.io/x/scanner:2")
    assert error_code(run(daemon, image="ghcr.io/x/scanner:2")) is None
    assert ("pull", "ghcr.io/x/scanner:2") in engine.calls and len(engine.created) == 1
    assert error_code(run(daemon, image="ghcr.io/x/scanner:3")) == FAILED      # the pull fails
    assert len(engine.created) == 1


def test_timeout_kills_the_container(tmp_path: Path) -> None:
    write_grants(tmp_path / "deploy", "hostops", GRANTS)
    engine = FakeDockerEngine()
    engine.images["ghcr.io/x/scanner:1.2"] = {"Id": "x"}
    engine.block_output = threading.Event()
    timers: list[float] = []

    def timer(seconds: float, action: Callable[[], None]) -> Callable[[], None]:
        timers.append(seconds)
        action()                                 # the time is over at once
        return lambda: None

    with hostops(tmp_path, engine, start_timer=timer) as running:
        assert error_code(run(running)) is None
    assert timers == [300.0] and ("kill", "run1") in engine.calls


def test_close_of_the_client_kills_the_container(daemon: Daemon) -> None:
    engine = daemon.engine
    engine.output = [("stdout", b"first\n")]
    engine.block_output = threading.Event()
    with daemon.connect() as client, client.makefile("rb") as lines:
        client.sendall(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "containers.run",
                                   "params": request()}).encode() + b"\n")
        assert json.loads(lines.readline())["method"] == "stream.data"
    wait_for(lambda: ("remove", "run1") in engine.calls)
    assert ("kill", "run1") in engine.calls
    wait_for(lambda: daemon.records()[-1]["op"] == "containers.run")
    assert daemon.records()[-1]["result"] == "allowed"


def host_scan(source: str) -> dict[str, object]:
    return {"image": "ghcr.io/x/host-scan:1", "network": "none", "timeout_s": 60,
            "mounts": [{"source": source, "target": "/host", "mode": "ro"}]}


@pytest.mark.parametrize("source", ["/run", "/run/x", "/var/run", "/var/run/docker.sock", "/srv/to-run"])
def test_sources_in_run_are_refused(source: str) -> None:
    with pytest.raises(NotGranted, match="is in /run"):
        SourceCheck(False, fake_realpath).check(parse_run_request(Params(request(**host_scan(source)))))


def test_link_to_run_is_refused(tmp_path: Path) -> None:
    """The default check follows a real symbolic link."""
    (tmp_path / "link").symlink_to("/run")
    with pytest.raises(NotGranted, match="is in /run"):
        SourceCheck(False).check(parse_run_request(Params(request(**host_scan(str(tmp_path / "link"))))))


def test_source_check_follows_the_grant_check(daemon: Daemon) -> None:
    assert error_code(run(daemon, **host_scan("/run"))) == NOT_GRANTED
    assert error_code(run(daemon, **host_scan("/run/x"))) == NOT_GRANTED   # not in the grant entry: refused first
    reasons = []
    for record in daemon.records():
        details = record["details"]
        reasons.append(details.get("reason") if isinstance(details, dict) else None)
    assert reasons == ["the mount source /run is in /run", "no single grant entry covers the request"]
    assert daemon.engine.created == []


def test_root_is_allowed_with_a_separate_run() -> None:
    check = SourceCheck.at_start(fake_stat({"/": 1, "/run": 2}), fake_realpath)
    assert check.root_bind_unsafe is False
    check.check(parse_run_request(Params(request(**host_scan("/")))))


def test_root_is_allowed_by_the_method(daemon: Daemon) -> None:
    daemon.engine.images["ghcr.io/x/host-scan:1"] = {"Id": "sha256:" + "6" * 64}
    assert error_code(run(daemon, **host_scan("/"))) is None
    host = daemon.engine.created[0]["HostConfig"]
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
    with pytest.raises(NotGranted, match="mount source / is refused"):
        check.check(parse_run_request(Params(request(**host_scan("/")))))
    check.check(parse_run_request(Params(request(**host_scan("/srv/data")))))     # other sources stay allowed


def test_each_image_is_exported_once(daemon: Daemon) -> None:
    engine = daemon.engine
    full = "sha256:" + "5" * 64
    engine.images["5" * 12] = engine.images["5" * 20] = {"Id": full}       # ID prefixes of the same image
    mounts = [{"source": f"image:{ref}", "target": f"/i{n}.tar", "mode": "ro"}
              for n, ref in enumerate(("5" * 12, "5" * 20, full))]
    run(daemon, mounts=mounts)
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
    from gustaw_hostops.docker_engine import SdkDockerEngine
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
