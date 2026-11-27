"""The configuration of vaultkeeper: /etc/gustaw_vaultkeeper/vaultkeeper.yaml (DESIGN 7.5)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from gustaw_vaultkeeper.naming import check_name

SAFE_PATH = re.compile(r"/[A-Za-z0-9._/@+-]*")   # no space, no quote, no ':' in a path of a unit setting


@dataclass(frozen=True)
class VaultConfig:
    name: str
    home: Path        # the vault clone on the host


class ConfigError(ValueError):
    pass


def parse_config(text: str) -> list[VaultConfig]:
    document = yaml.safe_load(text)
    if not isinstance(document, dict) or set(document) != {"vaults"} or not isinstance(document["vaults"], list):
        raise ConfigError("the configuration must have exactly the key vaults: a list")
    vaults: list[VaultConfig] = []
    for item in document["vaults"]:
        if not isinstance(item, dict) or set(item) != {"name", "home"}:
            raise ConfigError("each vault must have exactly the keys name and home")
        name, home = item["name"], item["home"]
        if not isinstance(name, str) or not isinstance(home, str):
            raise ConfigError("name and home must be texts")
        try:
            check_name(name, "vault")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        if not SAFE_PATH.fullmatch(home) or "/../" in home + "/" or "//" in home:
            raise ConfigError(f"the home of vault {name!r} must be an absolute path without special characters")
        vaults.append(VaultConfig(name, Path(home)))
    if len({v.name for v in vaults}) != len(vaults):
        raise ConfigError("each vault name must be unique")
    return vaults


def load_config(path: Path) -> list[VaultConfig]:
    return parse_config(path.read_text(encoding="utf-8"))
