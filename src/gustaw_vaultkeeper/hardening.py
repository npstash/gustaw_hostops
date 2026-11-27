"""Process protection of vaultkeeper (DESIGN 9.2): no core dump, no memory in swap."""
from __future__ import annotations

import ctypes
import os

PR_SET_DUMPABLE = 4
MCL_CURRENT = 1
MCL_FUTURE = 2


class HardeningError(RuntimeError):
    pass


def harden_process() -> None:
    """prctl(PR_SET_DUMPABLE, 0) and mlockall(MCL_CURRENT | MCL_FUTURE). A failure stops the daemon."""
    libc = ctypes.CDLL(None, use_errno=True)
    result: int = libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    if result != 0:
        raise HardeningError(f"prctl(PR_SET_DUMPABLE, 0) failed: {os.strerror(ctypes.get_errno())}")
    result = libc.mlockall(MCL_CURRENT | MCL_FUTURE)
    if result != 0:
        raise HardeningError(f"mlockall failed: {os.strerror(ctypes.get_errno())}; set LimitMEMLOCK= of the unit")
