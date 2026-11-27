"""Component tests of the socket server: a daemon on a Unix socket in .local_assets/ (DESIGN 5.1)."""
from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest

from daemons import vaultkeeper
from fakes import FakeDockerEngine, make_vault, write_grants
from gustaw_vaultkeeper.constants import CALLER_CONNECTIONS_MAX, REQUEST_SIZE_MAX
from gustaw_vaultkeeper.server import LineReader

GRANTS = "get:\n  - {vault: vault-test, system: API 01}\n"


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, FakeDockerEngine]:
    monkeypatch.chdir(tmp_path)                 # the daemons change the folder: monkeypatch restores it
    home = tmp_path / "vault-test"
    make_vault(home, {"API 01": {"token": "t1"}})
    folder = tmp_path / "deploy"
    write_grants(folder, "vaultkeeper", "get: []\n", GRANTS)
    engine = FakeDockerEngine()
    engine.add_caller(str(folder))
    return tmp_path, home, engine


def test_request_over_socket(setup: tuple[Path, Path, FakeDockerEngine]) -> None:
    tmp_path, home, engine = setup
    with vaultkeeper(tmp_path, home, engine) as daemon:
        with daemon.connect() as client, client.makefile("rb") as lines:
            for _ in range(2):                  # more than one request on one connection
                client.sendall(b'{"op": "get", "vault": "vault-test", "system": "API 01"}\n')
                response = json.loads(lines.readline())
                assert response["ok"] is True and response["result"]["secrets"] == {"token": "t1"}
            client.sendall(b"not json\n")
            assert json.loads(lines.readline()) == {"ok": False, "error": "invalid-request"}
    assert sum('"result":"allowed"' in line for line in daemon.audit.lines) == 2


def test_large_request_is_refused(setup: tuple[Path, Path, FakeDockerEngine]) -> None:
    tmp_path, home, engine = setup
    with vaultkeeper(tmp_path, home, engine) as daemon:
        with daemon.connect() as client, client.makefile("rb") as lines:
            client.sendall(b'{"op": "get", "x": "' + b"a" * REQUEST_SIZE_MAX + b'"}\n')
            assert json.loads(lines.readline()) == {"ok": False, "error": "invalid-request"}
            assert lines.readline() == b""          # the daemon closed the connection
        # A line of exactly REQUEST_SIZE_MAX bytes is a request: the connection stays open after it.
        line = b'{"op": "get", "vault": "vault-test", "system": "API 01", "pad": "'
        line += b"a" * (REQUEST_SIZE_MAX - len(line) - 2) + b'"}'
        assert len(line) == REQUEST_SIZE_MAX
        with daemon.connect() as client, client.makefile("rb") as lines:
            client.sendall(line + b"\n")
            assert json.loads(lines.readline()) == {"ok": False, "error": "invalid-request"}   # "pad" is unknown
            client.sendall(b'{"op": "get", "vault": "vault-test", "system": "API 01"}\n')
            assert json.loads(lines.readline())["ok"] is True


def test_slow_request_line_is_closed() -> None:
    server, client = socket.socketpair()
    stop = threading.Event()

    def trickle() -> None:                      # one byte in each 0.05 s: each recv() gets data in time
        while not stop.wait(0.05):
            try:
                client.sendall(b"a")
            except OSError:
                return
    thread = threading.Thread(target=trickle, daemon=True)
    thread.start()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            LineReader(server, timeout_s=0.3).readline(REQUEST_SIZE_MAX + 1)
        assert time.monotonic() - started < 2
    finally:
        stop.set()
        thread.join(2)
        server.close()
        client.close()


def test_line_reader_keeps_the_next_line() -> None:
    server, client = socket.socketpair()
    with server, client:
        client.sendall(b'{"a": 1}\n{"b"')
        reader = LineReader(server, timeout_s=1)
        assert reader.readline(100) == b'{"a": 1}\n'
        client.sendall(b": 2}\n")
        assert reader.readline(100) == b'{"b": 2}\n'
        client.sendall(b"x" * 20)
        assert reader.readline(10) == b"x" * 10           # a line longer than the limit gives the limit


def test_connections_of_one_caller_are_limited(setup: tuple[Path, Path, FakeDockerEngine]) -> None:
    tmp_path, home, engine = setup
    get = b'{"op": "get", "vault": "vault-test", "system": "API 01"}\n'
    with vaultkeeper(tmp_path, home, engine) as daemon:
        clients = [daemon.connect() for _ in range(CALLER_CONNECTIONS_MAX)]
        try:
            for client in clients:              # each connection is identified and counted
                client.sendall(get)
                assert json.loads(client.recv(65536))["ok"] is True
            with daemon.connect() as extra, extra.makefile("rb") as lines:
                extra.sendall(get)
                assert json.loads(lines.readline()) == {"ok": False, "error": "not-granted"}
            record = json.loads(daemon.audit.lines[-1].removeprefix("AUDIT "))
            assert record["result"] == "refused" and record["caller"]["service"] == "svc"
            assert "CALLER_CONNECTIONS_MAX" in record["details"]["reason"]
        finally:
            for client in clients:
                client.close()
        for _ in range(200):                    # the daemon sees the closed connections
            with daemon.connect() as client, client.makefile("rb") as lines:
                client.sendall(get)
                if json.loads(lines.readline())["ok"] is True:
                    break
            threading.Event().wait(0.01)
        else:
            raise AssertionError("the connections of the caller are not released")


def test_deeply_nested_request_is_invalid(setup: tuple[Path, Path, FakeDockerEngine]) -> None:
    tmp_path, home, engine = setup
    with vaultkeeper(tmp_path, home, engine) as daemon:
        with daemon.connect() as client, client.makefile("rb") as lines:
            client.sendall(b"[" * (REQUEST_SIZE_MAX - 1) + b"\n")
            assert json.loads(lines.readline()) == {"ok": False, "error": "invalid-request"}
            client.sendall(b'{"op": "get", "vault": "vault-test", "system": "API 01"}\n')
            assert json.loads(lines.readline())["ok"] is True     # the connection stays open
