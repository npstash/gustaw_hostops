"""Caches of Docker facts that the Docker events keep up to date (DESIGN 7.1 step 6 and 7.2 step 3).

A cache is used only while the events stream is open. Without the stream, each call asks the Docker Engine.
Each container event clears the mount list. The events die and destroy remove the identity of a container.
"""
from __future__ import annotations

import sys
import threading
from dataclasses import dataclass

from gustaw_vaultkeeper.constants import EVENTS_RETRY_S
from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError, EventStream
from gustaw_vaultkeeper.identity import ContainerInfo

STOP_EVENTS = frozenset({"die", "destroy", "stop", "kill", "oom"})


@dataclass(frozen=True)
class Mount:
    """A mount of a container: the host path and if the container can write to it."""

    container_id: str
    source: str
    writable: bool


def mounts_of(containers: list[dict[str, object]]) -> list[Mount]:
    """The mounts of the containers of a container list. A mount with an unknown mode counts as writable."""
    found: list[Mount] = []
    for container in containers:
        cid = container.get("Id")
        entries = container.get("Mounts")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source = entry.get("Source")
            if isinstance(source, str) and source:
                found.append(Mount(str(cid), source, entry.get("RW") is not False))
    return found


class DockerState:
    def __init__(self, engine: DockerEngine) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._watching = False
        self._generation = 0
        self._identities: dict[str, ContainerInfo] = {}
        self._mounts: list[Mount] | None = None
        self._stream: EventStream | None = None
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    # -- events -----------------------------------------------------------------------------

    def start(self) -> None:
        """Start the thread that reads the Docker events."""
        self._thread = threading.Thread(target=self._watch, name="docker-events", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        stream = self._stream
        if stream is not None:
            stream.close()

    def _watch(self) -> None:
        while not self._stopped.is_set():
            try:
                stream = self._engine.container_events()
                self._stream = stream
                with self._lock:
                    self._watching = True
                    self._clear()
                for event in stream:
                    self.apply(event)
            except EngineError as exc:
                print(f"warning: Docker events: {exc}", file=sys.stderr)
            finally:
                with self._lock:
                    self._watching = False
                    self._clear()
            self._stopped.wait(EVENTS_RETRY_S)

    def _clear(self) -> None:
        self._generation += 1
        self._identities.clear()
        self._mounts = None

    def apply(self, event: dict[str, object]) -> None:
        """Update the caches for one container event."""
        actor = event.get("Actor")
        cid = actor.get("ID") if isinstance(actor, dict) else None
        action = event.get("Action") or event.get("status")
        with self._lock:
            self._generation += 1
            self._mounts = None
            if isinstance(cid, str) and (not isinstance(action, str) or action.split(":")[0] in STOP_EVENTS):
                self._identities.pop(cid, None)

    def watching(self) -> bool:
        with self._lock:
            return self._watching

    def set_watching(self, value: bool) -> None:
        """For tests: act as if the events stream is open."""
        with self._lock:
            self._watching = value
            self._clear()

    # -- identities -------------------------------------------------------------------------

    def identity(self, container_id: str) -> ContainerInfo | None:
        with self._lock:
            return self._identities.get(container_id) if self._watching else None

    def remember(self, info: ContainerInfo, generation: int) -> None:
        """Keep `info` if no event came after `generation`."""
        with self._lock:
            if self._watching and generation == self._generation:
                self._identities[info.container_id] = info

    def generation(self) -> int:
        with self._lock:
            return self._generation

    # -- mounts -----------------------------------------------------------------------------

    def mounts(self) -> list[Mount]:
        """The mounts of all containers, also of the stopped ones."""
        with self._lock:
            if self._watching and self._mounts is not None:
                return list(self._mounts)
            generation = self._generation
        found = mounts_of(self._engine.list_containers())
        with self._lock:
            if self._watching and generation == self._generation:
                self._mounts = found
        return list(found)

