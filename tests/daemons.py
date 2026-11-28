"""Running daemons for the component tests and the QAS tests: a socket server on a Unix socket in tmp_path.

A Unix socket path has at most 107 bytes. Thus the socket has a relative path, and the test runs in tmp_path.
"""
from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from fakes import AuditLines, CountingFactory, FakeDockerEngine, FakeJobs, FakePeerSource, credstore_fake
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, VAULTKEEPER_SCHEMA, GrantsLoader
from gustaw_vaultkeeper.hostops.container_runner import ContainerRunner
from gustaw_vaultkeeper.hostops.dispatcher import OperationDispatcher
from gustaw_vaultkeeper.hostops.host_jobs import HostJobRunner
from gustaw_vaultkeeper.hostops.image_exporter import ImageExporter
from gustaw_vaultkeeper.hostops.run_request import SourceCheck
from gustaw_vaultkeeper.peer import PeerIdentification
from gustaw_vaultkeeper.protocol import JsonObject
from gustaw_vaultkeeper.server import RequestHandler, SocketServer, bound_listener
from gustaw_vaultkeeper.vaultkeeper.credential_handler import CredentialHandler
from gustaw_vaultkeeper.vaultkeeper.vault_reader import VaultReader


class Daemon:
    def __init__(self, path: str, engine: FakeDockerEngine, peer: FakePeerSource, handler: RequestHandler,
                 audit: AuditLines) -> None:
        self.path = path
        self.engine = engine
        self.peer = peer
        self.audit = audit
        state = DockerState(engine)
        self.server = SocketServer(bound_listener(path), PeerIdentification(peer, engine, state).identify, handler,
                                   audit.log)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def connect(self) -> socket.socket:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(10)
        client.connect(self.path)
        return client

    def request(self, message: Mapping[str, object]) -> list[JsonObject]:
        """Send one request line. Give each response line until the daemon closes or sends the last line."""
        with self.connect() as client, client.makefile("rb") as lines:
            client.sendall(json.dumps(message).encode() + b"\n")
            responses: list[JsonObject] = []
            for line in lines:
                responses.append(json.loads(line))
                if "ok" in responses[-1]:
                    break
            return responses

    def stop(self) -> None:
        self.server.shutdown()
        self.thread.join(5)
        os.unlink(self.path)


@contextmanager
def vaultkeeper(tmp_path: Path, vault_home: Path, engine: FakeDockerEngine,
                peer: FakePeerSource | None = None) -> Iterator[Daemon]:
    os.chdir(tmp_path)
    reader = VaultReader({"vault-test": vault_home}, "vaultkeeper-host", CountingFactory(credstore_fake()))
    audit = AuditLines("vaultkeeper")
    handler = CredentialHandler(GrantsLoader("vaultkeeper", VAULTKEEPER_SCHEMA, DockerState(engine)), reader, audit.log)
    daemon = Daemon("vaultkeeper.sock", engine, peer or FakePeerSource(), handler, audit)
    try:
        yield daemon
    finally:
        daemon.stop()


@contextmanager
def hostops(tmp_path: Path, engine: FakeDockerEngine, peer: FakePeerSource | None = None) -> Iterator[Daemon]:
    os.chdir(tmp_path)
    state = DockerState(engine)
    audit = AuditLines("hostops")
    dispatcher = OperationDispatcher(GrantsLoader("hostops", HOSTOPS_SCHEMA, state), engine, state,
                                     ContainerRunner(engine, ImageExporter(engine, tmp_path / "exports")),
                                     HostJobRunner(FakeJobs()), audit.log, sources=SourceCheck(False))
    daemon = Daemon("hostops.sock", engine, peer or FakePeerSource(), dispatcher, audit)
    try:
        yield daemon
    finally:
        daemon.stop()
