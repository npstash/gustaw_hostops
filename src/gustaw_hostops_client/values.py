"""The values of the host operation protocol: the parameters and the results of the methods."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeAlias, Union

JsonValue: TypeAlias = Union[None, bool, int, float, str, Sequence["JsonValue"], Mapping[str, "JsonValue"]]
DockerObject: TypeAlias = Mapping[str, JsonValue]
"""A container, an image or an event as the Docker Engine API gives it. The daemon removes each key Env."""

ContainerAction: TypeAlias = Literal["start", "stop", "restart"]
MountMode: TypeAlias = Literal["ro", "rw"]
StreamName: TypeAlias = Literal["stdout", "stderr", "event"]


@dataclass(frozen=True)
class Mount:
    """A bind mount of containers.run. `source` is an absolute host path, or image:<image ID> for an image tar file."""

    source: str
    target: str
    mode: MountMode = "ro"


@dataclass(frozen=True)
class RunSpec:
    """The parameters of containers.run. None and empty values are not sent: the daemon uses its defaults.

    `user` is "<uid>:<gid>"; the default is the user of the caller. `network` defaults to none. `timeout_s`
    defaults to 900 s in the daemon.
    """

    image: str
    user: str | None = None
    network: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    tmpfs: Sequence[str] = ()
    mounts: Sequence[Mount] = ()
    args: Sequence[str] = ()
    timeout_s: int | None = None


@dataclass(frozen=True)
class StreamData:
    """One notification stream.data: a part of stdout or stderr, or one Docker event as JSON."""

    stream: StreamName
    data: bytes


@dataclass(frozen=True)
class RunOutput:
    """The complete result of containers.run: the exit code and the collected output."""

    exit_code: int
    stdout: bytes
    stderr: bytes


@dataclass(frozen=True)
class JobResult:
    """The result of a host job: the exit code and the end of stdout and stderr of its last unit."""

    exit_code: int
    output: str


@dataclass(frozen=True)
class PackageJobResult(JobResult):
    """The result of an apt job. `reboot_required` is true if a package needs a reboot of the host."""

    reboot_required: bool = False


@dataclass(frozen=True)
class Timeouts:
    """The time limits of the client in seconds.

    `request_s` applies to containers.list, images.list, containers.control and containers.read_file.
    `job_s` applies to the host jobs. A compose update runs two units of at most 3600 s each.
    `run_margin_s` is added to the timeout_s of containers.run. containers.watch has no time limit.
    """

    connect_s: float = 10.0
    request_s: float = 60.0
    job_s: float = 7500.0
    run_margin_s: float = 300.0
