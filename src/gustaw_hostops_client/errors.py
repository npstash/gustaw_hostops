"""The errors of the client. Each error of a call is a HostOpsError."""
from __future__ import annotations

NOT_GRANTED = -32001
FAILED = -32002
INVALID_PARAMS = -32602


class HostOpsError(Exception):
    """A call failed. `code` is the JSON-RPC error code of the daemon, or None for an error of the client side."""

    def __init__(self, method: str, detail: str, code: int | None = None) -> None:
        super().__init__(f"{method}: {detail}")
        self.method = method
        self.code = code


class RpcError(HostOpsError):
    """The daemon answered with an error. The daemon gives no detail of a refusal."""


class NotGrantedError(RpcError):
    """-32001: no grant entry of the caller covers the request, or the caller is not identified."""


class FailedError(RpcError):
    """-32002: the daemon cannot do the granted request, e.g. the container does not exist."""


class InvalidParamsError(RpcError):
    """-32602: a parameter is missing, unknown, or has a wrong type or value."""


class TransportError(HostOpsError):
    """The socket is not reachable, a time limit passed, or the daemon closed the connection too early."""


class ProtocolError(HostOpsError):
    """A line of the daemon is not a valid JSON-RPC message of the protocol."""


def rpc_error(method: str, code: int, message: str) -> RpcError:
    """The error of an error response."""
    kinds: dict[int, type[RpcError]] = {NOT_GRANTED: NotGrantedError, FAILED: FailedError,
                                        INVALID_PARAMS: InvalidParamsError}
    return kinds.get(code, RpcError)(method, f"the daemon answered {code} {message}", code)
