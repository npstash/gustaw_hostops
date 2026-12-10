"""A running hostops for the tests: the methods of hostops in a peercred-rpc server with a test caller.

The server reads and checks the grants files and the host paths as in production. The test caller replaces the
peer identification. The test gives the container mounts of the host at the start of the server. A Unix socket path has at most 107 bytes. Thus
the socket has a relative path, and the test runs in tmp_path.
"""
from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from fakes import CALLER_ID, AuditLines, FakeDockerEngine, FakeJobs
from gustaw_hostops.config import HostopsConfig
from gustaw_hostops.container_runner import ContainerRunner
from gustaw_hostops.host_jobs import HostJobRunner
from gustaw_hostops.image_exporter import ImageExporter
from gustaw_hostops.methods import HostOperations, hostops_methods
from gustaw_hostops.run_request import SourceCheck
from gustaw_hostops_client import AsyncHostOps, HostOps, async_hostops_client, hostops_client
from peercred_rpc import Caller, ContainerMount, ServerBuilder

SOCKET = "hostops.sock"
IMAGE_ID = "sha256:" + "1" * 64

Timer = Callable[[float, Callable[[], None]], Callable[[], None]]
Message = dict[str, object]


def writable(source: Path | str, container_id: str = "e" * 64) -> ContainerMount:
    """A writable mount of `source` in another container."""
    return ContainerMount(container_id, str(source), writable=True)


def caller_of(folder: Path | str, service: str = "svc", uid: int = 1000, gid: int = 1000) -> Caller:
    """The caller of each connection: a container of the compose project proj in `folder`."""
    return Caller(CALLER_ID, IMAGE_ID, str(folder), service, "proj", uid, gid)


class Daemon:
    def __init__(self, tmp_path: Path, engine: FakeDockerEngine, caller: Caller | None, jobs: FakeJobs,
                 sources: SourceCheck, start_timer: Timer | None, mounts: Sequence[ContainerMount]) -> None:
        self.engine = engine
        self.jobs = jobs
        self.audit = AuditLines()
        self.reboot_file = tmp_path / "reboot-required"
        runner = ContainerRunner(engine, ImageExporter(engine, tmp_path / "exports"), start_timer=start_timer)
        ops = HostOperations(engine, runner, HostJobRunner(jobs, self.reboot_file), sources)
        config = replace(HostopsConfig(deploy_root=str(tmp_path), socket=SOCKET).server_config(), audit=self.audit)
        self.server = ServerBuilder(config).methods(hostops_methods(ops)).with_test_caller(caller, mounts=mounts).build()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def client(self) -> HostOps:
        return hostops_client(SOCKET)

    def async_client(self) -> AsyncHostOps:
        return async_hostops_client(SOCKET)

    def connect(self) -> socket.socket:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(10)
        client.connect(SOCKET)
        return client

    def request(self, method: str, params: Mapping[str, object] | None = None) -> list[Message]:
        """Send one request line. Give each line of the daemon until the response or the end of the connection."""
        request: Message = {"jsonrpc": "2.0", "id": 7, "method": method}
        if params is not None:
            request["params"] = dict(params)
        with self.connect() as client, client.makefile("rb") as lines:
            client.sendall(json.dumps(request).encode() + b"\n")
            found: list[Message] = []
            for line in lines:
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise AssertionError(f"a line of the daemon is not an object: {value!r}")
                found.append(value)
                if "id" in value:
                    break
            return found

    def records(self) -> list[Message]:
        """The audit records."""
        found: list[Message] = []
        for line in self.audit.lines:
            value = json.loads(line.removeprefix("AUDIT "))
            if isinstance(value, dict):
                found.append(value)
        return found

    def reason(self) -> str:
        """The reason of the last audit record."""
        details = self.records()[-1]["details"]
        reason = details.get("reason") if isinstance(details, dict) else None
        return reason if isinstance(reason, str) else ""

    def stop(self) -> None:
        self.server.shutdown()
        self.thread.join(5)
        os.unlink(SOCKET)


def error_code(lines: list[Message]) -> int | None:
    """The error code of the response, or None for a result."""
    error = lines[-1].get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) else None


@contextmanager
def hostops(tmp_path: Path, engine: FakeDockerEngine | None = None, caller: Caller | None = None,
            jobs: FakeJobs | None = None, sources: SourceCheck | None = None,
            start_timer: Timer | None = None, mounts: Sequence[ContainerMount] = ()) -> Iterator[Daemon]:
    """hostops on the socket hostops.sock in tmp_path. The default caller has the deploy folder tmp_path/deploy.

    `mounts` are the container mounts of the host for the path checks of the server.
    """
    os.chdir(tmp_path)
    daemon = Daemon(tmp_path, engine or FakeDockerEngine(), caller or caller_of(tmp_path / "deploy"),
                    jobs or FakeJobs(), sources or SourceCheck(False), start_timer, mounts)
    try:
        yield daemon
    finally:
        daemon.stop()
