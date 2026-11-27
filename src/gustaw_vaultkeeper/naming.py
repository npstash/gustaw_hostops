"""Names that install.sh and vaultkeeper both derive: the recipient, the credential and the mount path of a vault."""
from __future__ import annotations

import re
import socket
from pathlib import Path

from gustaw_vaultkeeper.constants import VAULT_MOUNT_ROOT

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")   # the names of credstore


def check_name(name: str, what: str) -> str:
    if not NAME.fullmatch(name):
        raise ValueError(f"{what} name {name!r} is not valid: use letters, digits, '.', '_', '-'")
    return name


def recipient_name(hostname: str | None = None) -> str:
    """The recipient of vaultkeeper in each vault: vaultkeeper-<short host name>."""
    host = re.sub(r"[^A-Za-z0-9._-]", "-", (hostname or socket.gethostname()).split(".")[0]) or "host"
    return check_name(f"vaultkeeper-{host}"[:64], "recipient")


def credential_name(vault: str) -> str:
    """The systemd credential of the key passphrase of vaultkeeper in the vault `vault`."""
    return check_name(f"gustaw-vaultkeeper-{check_name(vault, 'vault')}"[:64], "credential")


def vault_mount(vault: str, root: Path = VAULT_MOUNT_ROOT) -> Path:
    """The path of the vault clone in the unit of vaultkeeper (BindReadOnlyPaths=)."""
    return root / check_name(vault, "vault")
