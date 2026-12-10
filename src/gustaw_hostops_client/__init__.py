"""gustaw_hostops_client: the client of the host operation protocol (hostops.openrpc.json).

Import each name from this package. The modules with a leading "_" are internal. The verified fake for the tests
of a client project is in gustaw_hostops_client.fake.
"""
from gustaw_hostops_client._async import AsyncSocketHostOps as _AsyncSocketHostOps
from gustaw_hostops_client._protocol import LINE_MAX
from gustaw_hostops_client._sync import SocketHostOps as _SocketHostOps
from gustaw_hostops_client.errors import (FailedError, HostOpsError, InvalidParamsError, NotGrantedError,
                                          ProtocolError, RpcError, TransportError)
from gustaw_hostops_client.interfaces import (AsyncEventStream, AsyncHostOps, AsyncOutputStream, EventStream, HostOps,
                                              OutputStream)
from gustaw_hostops_client.values import (ContainerAction, DockerObject, JobResult, JsonValue, Mount, MountMode,
                                          PackageJobResult, RunOutput, RunSpec, StreamData, StreamName, Timeouts)


def hostops_client(socket_path: str, timeouts: Timeouts = Timeouts(), line_max: int = LINE_MAX) -> HostOps:
    """The blocking client of the daemon at `socket_path`, e.g. /run/gustaw/hostops.sock."""
    return _SocketHostOps(socket_path, timeouts, line_max)


def async_hostops_client(socket_path: str, timeouts: Timeouts = Timeouts(), line_max: int = LINE_MAX) -> AsyncHostOps:
    """The asyncio client of the daemon at `socket_path`, e.g. /run/gustaw/hostops.sock."""
    return _AsyncSocketHostOps(socket_path, timeouts, line_max)


__all__ = [
    "AsyncEventStream", "AsyncHostOps", "AsyncOutputStream", "ContainerAction", "DockerObject", "EventStream",
    "FailedError", "HostOps", "HostOpsError", "InvalidParamsError", "JobResult", "JsonValue", "Mount", "MountMode",
    "NotGrantedError", "OutputStream", "PackageJobResult", "ProtocolError", "RpcError", "RunOutput", "RunSpec",
    "StreamData", "StreamName", "Timeouts", "TransportError", "async_hostops_client", "hostops_client",
]
