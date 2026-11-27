"""Event watcher: the Docker events of granted containers for watch-containers (DESIGN 5.3)."""
from __future__ import annotations

import json
import threading

from gustaw_vaultkeeper.docker_engine import DockerEngine, EngineError
from gustaw_vaultkeeper.protocol import FAILED, error, frame
from gustaw_vaultkeeper.server import Connection


EXEC_PREFIX = "exec_"
EXEC_ATTRIBUTES = ("name", "image", "execID", "exitCode")   # the attributes of an exec event that hold no command


def without_command(event: dict[str, object]) -> dict[str, object]:
    """A copy of an event without the command line of an exec event.

    Docker writes the command into the action, e.g. "exec_start: <cmd>". The copy keeps only "exec_start",
    and only the attributes of EXEC_ATTRIBUTES that do not hold the command.
    """
    actions = [event.get(key) for key in ("Action", "status")]
    command = ""
    for action in actions:
        if isinstance(action, str) and action.startswith(EXEC_PREFIX) and ":" in action:
            command = action.partition(":")[2].strip()
    if not any(isinstance(a, str) and a.startswith(EXEC_PREFIX) for a in actions):
        return event
    copy = dict(event)
    for key in ("Action", "status"):
        value = copy.get(key)
        if isinstance(value, str):
            copy[key] = value.partition(":")[0]
    actor = copy.get("Actor")
    if isinstance(actor, dict):
        attributes = actor.get("Attributes")
        kept: dict[str, object] = {}
        if isinstance(attributes, dict):
            for key in EXEC_ATTRIBUTES:
                value = attributes.get(key)
                if isinstance(value, str) and not (command and command in value):
                    kept[key] = value
        copy["Actor"] = {**{str(k): v for k, v in actor.items()}, "Attributes": kept}
    return copy


def event_name(event: dict[str, object]) -> str | None:
    actor = event.get("Actor")
    attributes = actor.get("Attributes") if isinstance(actor, dict) else None
    name = attributes.get("name") if isinstance(attributes, dict) else None
    return name if isinstance(name, str) else None


class EventWatcher:
    def __init__(self, engine: DockerEngine) -> None:
        self._engine = engine

    def watch(self, names: set[str], conn: Connection) -> None:
        """Send each event of the containers `names` until the caller closes the connection."""
        stream = self._engine.container_events()
        conn.watch_close()

        def close_when_gone() -> None:
            conn.wait_gone(None)
            stream.close()
        threading.Thread(target=close_when_gone, name="watch-close", daemon=True).start()
        try:
            for event in stream:
                if event.get("Type", "container") == "container" and event_name(event) in names:
                    conn.send(frame("event", json.dumps(without_command(event), separators=(",", ":")).encode()))
        except EngineError:
            if not conn.gone():
                conn.send(error(FAILED))
        except OSError:
            pass
        finally:
            conn.mark_gone()
