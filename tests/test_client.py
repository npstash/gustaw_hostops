"""End-to-end tests of the client: the blocking and the asyncio client against hostops on its socket."""
from __future__ import annotations

import ast
import asyncio
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from daemons import Daemon, hostops
from fakes import FakeDockerEngine, FakeJobs, write_grants
from gustaw_hostops_client import (FailedError, InvalidParamsError, Mount, NotGrantedError,
                                   PackageJobResult, ProtocolError, RunOutput, RunSpec, StreamData, Timeouts,
                                   TransportError, async_hostops_client, hostops_client)

PROJECT = Path(__file__).resolve().parent.parent
APP_ID = "a" * 64
GRANTS = """\
containers.list: {}
images.list: {}
containers.watch:
  - {container: app}
containers.control:
  - {container: app}
containers.read_file:
  - {container: app, path: /etc/one}
containers.run:
  - {image: ghcr.io/x/scanner, networks: [none], mounts: [{source: /srv/data, mode: ro}], max_timeout_s: 900}
packages.upgrade: {}
packages.autoremove: {}
"""
EVENT: dict[str, object] = {"Type": "container", "Action": "start", "Actor": {"ID": APP_ID, "Attributes": {"name": "app"}}}


@contextmanager
def started(tmp_path: Path, grants: str = GRANTS) -> Iterator[Daemon]:
    write_grants(tmp_path / "deploy", "hostops", grants)
    engine = FakeDockerEngine()
    engine.add_container(APP_ID, "app", {}, env=["SECRET=1"])
    engine.files[(APP_ID, "/etc/one")] = b"content one"
    engine.images["ghcr.io/x/scanner:1"] = {"Id": "sha256:" + "4" * 64}
    with hostops(tmp_path, engine, jobs=FakeJobs()) as daemon:
        yield daemon


def wait_for(condition: Callable[[], bool]) -> None:
    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("the condition did not become true")


def test_request_methods(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        client = daemon.client()
        containers = client.containers_list()
        assert [c["Id"] for c in containers] == [APP_ID] and "SECRET" not in json.dumps(containers)
        assert client.images_list()[0]["RepoTags"] == ["alpine:3"]
        assert client.containers_control("app", "restart") is None
        assert client.containers_read_file("app", "/etc/one") == b"content one"
        assert client.packages_upgrade(["vim"]) == PackageJobResult(0, "done\n", False)
        assert client.packages_autoremove() == PackageJobResult(0, "done\n", False)


def test_errors_of_the_daemon(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        client = daemon.client()
        with pytest.raises(NotGrantedError) as refused:
            client.containers_control("db", "stop")
        assert refused.value.code == -32001 and refused.value.method == "containers.control"
        daemon.engine.files.clear()
        with pytest.raises(FailedError):                         # a granted file that does not exist
            client.containers_read_file("app", "/etc/one")
        with pytest.raises(InvalidParamsError):
            client.containers_read_file("app", "etc/one")
        with pytest.raises(NotGrantedError):
            client.deploy_run_script("/srv/deploy")
        with pytest.raises(NotGrantedError):
            client.compose_update_services("web", ["web"])


def test_run_streams_the_output_then_the_exit_code(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.output = [("stdout", b"hello\n"), ("stderr", b"warn\n"), ("stdout", b"end\n")]
        daemon.engine.exit_code = 3
        client = daemon.client()
        spec = RunSpec("ghcr.io/x/scanner:1", network="none", env={"A": "1"}, tmpfs=["/tmp"],
                       mounts=[Mount("/srv/data", "/data")], args=["--x", ""], timeout_s=60)
        with client.containers_run(spec) as run:
            parts = list(run)
            assert run.exit_code() == 3
        assert parts == [StreamData("stdout", b"hello\n"), StreamData("stderr", b"warn\n"), StreamData("stdout", b"end\n")]
        assert client.containers_run_output(spec) == RunOutput(3, b"hello\nend\n", b"warn\n")
        created = daemon.engine.created[0]
        assert created["Cmd"] == ["--x", ""] and created["Env"] == ["A=1"] and created["User"] == "1000:1000"
        with client.containers_run(spec) as run:                    # exit_code() drops the output
            assert run.exit_code() == 3
        with pytest.raises(NotGrantedError):
            client.containers_run_output(RunSpec("ghcr.io/x/other:1", network="none"))
        with pytest.raises(InvalidParamsError):
            client.containers_run_output(RunSpec("ghcr.io/x/scanner:1", user="1000"))


def test_close_of_a_run_stops_the_container(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.output = [("stdout", b"first\n")]
        daemon.engine.block_output = threading.Event()
        with daemon.client().containers_run(RunSpec("ghcr.io/x/scanner:1", network="none")) as run:
            assert next(iter(run)) == StreamData("stdout", b"first\n")
        wait_for(lambda: ("remove", "run1") in daemon.engine.calls)
        assert ("kill", "run1") in daemon.engine.calls


def test_watch_gives_the_events_until_the_close(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.events = [EVENT, {**EVENT, "Action": "die"}]
        with daemon.client().containers_watch("app") as events:
            found = iter(events)
            assert next(found)["Action"] == "start"
            assert next(found)["Action"] == "die"
        wait_for(lambda: daemon.engine.streams[0].closed.is_set())   # the daemon closes the Docker events stream
        with pytest.raises(NotGrantedError):
            list(daemon.client().containers_watch("db"))


def test_watch_fails_when_the_docker_events_stop(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.events = [EVENT]
        with daemon.client().containers_watch("app") as events:
            found = iter(events)
            assert next(found)["Action"] == "start"
            daemon.engine.streams[0].stop()
            with pytest.raises(FailedError):
                next(found)


def test_unreachable_socket_and_time_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)                 # a Unix socket path has at most 107 bytes
    with pytest.raises(TransportError):
        hostops_client("missing.sock").containers_list()
    silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = "s.sock"
    silent.bind(path)
    silent.listen(1)
    try:
        with pytest.raises(TransportError, match="time limit"):
            hostops_client(path, Timeouts(request_s=0.2)).containers_list()
    finally:
        silent.close()


def test_damaged_line_of_the_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = "d.sock"
    server.bind(path)
    server.listen(1)

    def answer() -> None:
        conn, _ = server.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b'{"jsonrpc": "2.0", "id": 1, "result": {"no": "list"}}\n')
    thread = threading.Thread(target=answer)
    thread.start()
    try:
        with pytest.raises(ProtocolError):
            hostops_client(path).containers_list()
    finally:
        thread.join(5)
        server.close()


# -- asyncio ----------------------------------------------------------------------------------------

def test_async_client(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.output = [("stdout", b"hello\n"), ("stderr", b"warn\n")]
        daemon.engine.events = [EVENT, {**EVENT, "Action": "die"}]

        async def scenario() -> None:
            client = daemon.async_client()
            assert [c["Id"] for c in await client.containers_list()] == [APP_ID]
            assert len(await client.images_list()) == 1
            await client.containers_control("app", "start")
            assert await client.containers_read_file("app", "/etc/one") == b"content one"
            assert await client.packages_upgrade(["vim"]) == PackageJobResult(0, "done\n", False)
            spec = RunSpec("ghcr.io/x/scanner:1", network="none")
            assert await client.containers_run_output(spec) == RunOutput(0, b"hello\n", b"warn\n")
            async with client.containers_run(spec) as run:
                assert [part.stream async for part in run] == ["stdout", "stderr"]
                assert await run.exit_code() == 0
            async with client.containers_watch("app") as events:
                actions = []
                async for event in events:
                    actions.append(event["Action"])
                    if len(actions) == 2:
                        break
            assert actions == ["start", "die"]
            with pytest.raises(NotGrantedError):
                await client.containers_control("db", "stop")
            with pytest.raises(InvalidParamsError):
                await client.packages_upgrade(["Vim"])
            with pytest.raises(NotGrantedError):
                await client.deploy_run_script("/srv/deploy")
            with pytest.raises(NotGrantedError):
                await client.compose_update_services("web")

        asyncio.run(scenario())
        wait_for(lambda: daemon.engine.streams[0].closed.is_set())


def test_async_watch_ends_on_cancel(tmp_path: Path) -> None:
    with started(tmp_path) as daemon:
        daemon.engine.events = [EVENT]

        async def scenario() -> None:
            client = daemon.async_client()
            seen = asyncio.Event()

            async def watch() -> None:
                async with client.containers_watch("app") as events:
                    async for _ in events:
                        seen.set()

            task = asyncio.create_task(watch())
            await asyncio.wait_for(seen.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        wait_for(lambda: daemon.engine.streams[0].closed.is_set())


def test_async_unreachable_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    async def scenario() -> None:
        with pytest.raises(TransportError):
            await async_hostops_client("missing.sock").containers_list()

    asyncio.run(scenario())


def test_client_imports_only_the_standard_library() -> None:
    """The wheel gustaw-hostops-client has no dependencies: no daemon code, no peercred-rpc, no third-party package."""
    allowed = {"__future__", "abc", "asyncio", "base64", "binascii", "collections", "dataclasses", "json",
               "posixpath", "re", "socket", "time", "types", "typing", "gustaw_hostops_client"}
    for path in sorted((PROJECT / "src" / "gustaw_hostops_client").glob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                assert name.split(".")[0] in allowed, f"{path.name} imports {name}"

