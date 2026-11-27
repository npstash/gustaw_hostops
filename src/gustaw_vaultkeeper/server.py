"""Socket server: accept connections, read one JSON request on each line, give it to the handler (DESIGN 5.1)."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping

from gustaw_vaultkeeper.audit import FAILED, REFUSED, AuditLog
from gustaw_vaultkeeper.constants import (CALLER_CONNECTIONS_MAX, CONNECTION_IDLE_TIMEOUT_S, CONNECTIONS_MAX,
                                          REQUEST_SIZE_MAX)
from gustaw_vaultkeeper.identity import Identity
from gustaw_vaultkeeper.protocol import (INVALID_REQUEST, NOT_GRANTED, JsonObject, RequestError, decode, encode,
                                         error, safe_op)

SD_LISTEN_FDS_START = 3


class Connection:
    """One client connection. send() writes one JSON line. closed() tells if the client went away."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self._lock = threading.Lock()
        self._gone = threading.Event()

    def send(self, message: Mapping[str, object]) -> None:
        with self._lock:
            try:
                self.sock.sendall(encode(message))
            except OSError:
                self._gone.set()
                raise

    def mark_gone(self) -> None:
        self._gone.set()

    def gone(self) -> bool:
        return self._gone.is_set()

    def wait_gone(self, timeout_s: float | None) -> bool:
        return self._gone.wait(timeout_s)

    def watch_close(self) -> None:
        """Start a thread that marks the connection gone when the client closes it. For stream operations."""
        def watch() -> None:
            try:
                self.sock.settimeout(None)
                while self.sock.recv(4096):
                    pass
            except OSError:
                pass
            self._gone.set()
        threading.Thread(target=watch, name="connection-close", daemon=True).start()


class LineReader:
    """The request lines of a connection. Each line must be complete in CONNECTION_IDLE_TIMEOUT_S.

    A time limit for each recv() is not sufficient: a client that sends one byte in each interval keeps the connection.
    """

    def __init__(self, sock: socket.socket, timeout_s: float = CONNECTION_IDLE_TIMEOUT_S) -> None:
        self._sock = sock
        self._timeout_s = timeout_s
        self._buffer = b""

    def readline(self, limit: int) -> bytes:
        """One line with its line break, or at most `limit` bytes. b"" at the end. TimeoutError after the time limit."""
        deadline = time.monotonic() + self._timeout_s
        while b"\n" not in self._buffer[:limit] and len(self._buffer) < limit:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("the request line is not complete in the time limit")
            self._sock.settimeout(remaining)
            chunk = self._sock.recv(65536)
            if not chunk:
                line, self._buffer = self._buffer, b""
                return line
            self._buffer += chunk
        end = self._buffer.find(b"\n", 0, limit)
        cut = end + 1 if end >= 0 else limit
        line, self._buffer = self._buffer[:cut], self._buffer[cut:]
        return line


class RequestHandler(ABC):
    """The operations of a daemon."""

    @abstractmethod
    def handle(self, request: JsonObject, identity: Identity, conn: Connection) -> None:
        """Do one request: send the response lines and write the audit line. Raise RequestError for an error."""


Identify = Callable[[socket.socket], Identity]


class SocketServer:
    def __init__(self, listener: socket.socket, identify: Identify, handler: RequestHandler, audit: AuditLog) -> None:
        self._listener = listener
        self._identify = identify
        self._handler = handler
        self._audit = audit
        self._slots = threading.BoundedSemaphore(CONNECTIONS_MAX)
        self._stopped = threading.Event()
        self._callers: dict[str, int] = {}           # container ID -> open connections
        self._callers_lock = threading.Lock()

    def serve_forever(self) -> None:
        while not self._stopped.is_set():
            try:
                conn, _ = self._listener.accept()
            except OSError:
                if self._stopped.is_set():
                    return
                raise
            if not self._slots.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=self._serve_slot, args=(conn,), name="connection", daemon=True).start()

    def shutdown(self) -> None:
        self._stopped.set()
        try:
            self._listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._listener.close()

    def _serve_slot(self, conn: socket.socket) -> None:
        try:
            self.serve_connection(conn)
        finally:
            self._slots.release()

    def _enter(self, container_id: str) -> bool:
        """Count a connection of a caller. False if the caller has CALLER_CONNECTIONS_MAX connections already."""
        with self._callers_lock:
            count = self._callers.get(container_id, 0)
            if count >= CALLER_CONNECTIONS_MAX:
                return False
            self._callers[container_id] = count + 1
            return True

    def _leave(self, container_id: str) -> None:
        with self._callers_lock:
            self._callers[container_id] -= 1
            if not self._callers[container_id]:
                del self._callers[container_id]

    def serve_connection(self, sock: socket.socket) -> None:
        with sock:
            conn = Connection(sock)
            identity: Identity | None
            reason = ""
            try:
                identity = self._identify(sock)
            except RequestError as exc:
                identity, reason = None, exc.detail
            except Exception as exc:   # noqa: BLE001 - each other failure is a refusal too
                identity, reason = None, f"identification failed: {type(exc).__name__}"
            counted = identity.container.container_id if identity is not None else None
            if counted is not None and not self._enter(counted):
                # One caller cannot take all connections of the daemon. The audit line keeps the caller.
                reason, counted = "the caller has CALLER_CONNECTIONS_MAX connections already", None
            try:
                lines = LineReader(sock)
                while not conn.gone():
                    line = lines.readline(REQUEST_SIZE_MAX + 1)
                    if not line:
                        return
                    if not self._one(line, identity, reason, conn):
                        return
            except OSError:
                return
            finally:
                if counted is not None:
                    self._leave(counted)

    def _one(self, line: bytes, identity: Identity | None, reason: str, conn: Connection) -> bool:
        """Do one request line. A `reason` refuses the request. False closes the connection."""
        if len(line) > REQUEST_SIZE_MAX and not line.endswith(b"\n"):
            self._audit.write("?", identity, REFUSED, {"reason": "the request line is too long"})
            conn.send(error(INVALID_REQUEST))
            return False
        if identity is None or reason:
            self._audit.write(self._op_of(line), identity, REFUSED, {"reason": reason})
            conn.send(error(NOT_GRANTED))
            return False
        try:
            request = decode(line)
        except RequestError as exc:
            self._audit.write("?", identity, REFUSED, {"reason": exc.detail})
            conn.send(error(exc.code))
            return True
        try:
            self._handler.handle(request, identity, conn)
        except RequestError as exc:
            # The handler wrote the audit line of a refusal. The caller gets only the code.
            conn.send(error(exc.code))
        except OSError:
            return False
        except Exception as exc:   # noqa: BLE001 - a fault in one request must not stop the daemon
            print(f"error: {safe_op(request)}: {type(exc).__name__}: {exc}", file=sys.stderr)
            self._audit.write(safe_op(request), identity, FAILED, {"reason": type(exc).__name__})
            conn.send(error("failed"))
        return True

    @staticmethod
    def _op_of(line: bytes) -> str:
        try:
            return safe_op(decode(line))
        except RequestError:
            return "?"


def systemd_listener() -> socket.socket:
    """The socket that the socket unit gives (sd_listen_fds protocol)."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("start the daemon through its socket unit: LISTEN_FDS must be 1")
    for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(name, None)
    os.set_inheritable(SD_LISTEN_FDS_START, False)
    return socket.socket(fileno=SD_LISTEN_FDS_START)


def bound_listener(path: str) -> socket.socket:
    """A listening socket at `path`, for a start without systemd, e.g. in a test."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(16)
    return listener
