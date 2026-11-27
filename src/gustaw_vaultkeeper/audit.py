"""The audit log: one journald line for each request (DESIGN 8.4).

The daemon writes the line to stdout. systemd gives stdout of the unit to journald.
The caller of `write` gives no secret, no env value and no system name in `details`.
"""
from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone

from gustaw_vaultkeeper.identity import Identity

ALLOWED = "allowed"
REFUSED = "refused"
FAILED = "failed"


def _stdout(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class AuditLog:
    def __init__(self, daemon: str, sink: Callable[[str], None] = _stdout) -> None:
        self._daemon = daemon
        self._sink = sink
        self._lock = threading.Lock()

    def write(self, op: str, identity: Identity | None, result: str,
              details: Mapping[str, object] | None = None) -> None:
        record: dict[str, object] = {
            "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "daemon": self._daemon,
            "op": op,
            "caller": identity.audit() if identity is not None else None,
            "details": dict(details or {}),
            "result": result,
        }
        line = "AUDIT " + json.dumps(record, separators=(",", ":"), ensure_ascii=True, default=str)
        with self._lock:
            self._sink(line)
