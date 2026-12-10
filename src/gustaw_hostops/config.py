"""The configuration file of hostops, e.g. /etc/gustaw-hostops/hostops.yaml."""
from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import yaml
from peercred_rpc import GrantsLocation, Limits, ServerConfig, is_clean_absolute

from gustaw_hostops.constants import CALLER_LABEL, DAEMON_NAME, DOCKER_URL, EXPORTS_FOLDER

KEYS = frozenset({"deploy_root", "grants_folder", "socket", "exports", "docker_url", "limits"})
LIMIT_KEYS = frozenset(f.name for f in fields(Limits))


class ConfigError(ValueError):
    """The configuration file is not valid."""


@dataclass(frozen=True)
class HostopsConfig:
    """The values of the configuration file.

    `socket` None takes the socket of systemd socket activation.
    """

    deploy_root: str
    grants_folder: str = "{deploy_folder}"
    socket: str | None = None
    exports: Path = EXPORTS_FOLDER
    docker_url: str = DOCKER_URL
    limits: Limits = Limits()

    def server_config(self) -> ServerConfig:
        """The configuration of the server. It refuses each caller container that hostops created."""
        return ServerConfig(DAEMON_NAME, GrantsLocation(self.deploy_root, self.grants_folder), socket_path=self.socket,
                            limits=self.limits, refused_labels=frozenset({CALLER_LABEL}), docker_url=self.docker_url)


def _text(document: dict[str, object], key: str) -> str | None:
    value = document.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{key} must be a text that is not empty")
    return value


def _path(document: dict[str, object], key: str) -> str | None:
    value = _text(document, key)
    if value is not None and not is_clean_absolute(value):
        raise ConfigError(f"{key} must be an absolute normalized path")
    return value


def _limits(value: object) -> Limits:
    if value is None:
        return Limits()
    if not isinstance(value, dict) or not set(value) <= LIMIT_KEYS:
        raise ConfigError(f"limits must be a mapping with the keys {', '.join(sorted(LIMIT_KEYS))}")
    numbers: dict[str, int | float] = {}
    for key, number in value.items():
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise ConfigError(f"limits.{key} must be a number")
        numbers[str(key)] = number
    try:
        return Limits(
            request_size_max=int(numbers.get("request_size_max", Limits.request_size_max)),
            connections_max=int(numbers.get("connections_max", Limits.connections_max)),
            caller_connections_max=int(numbers.get("caller_connections_max", Limits.caller_connections_max)),
            idle_timeout_s=float(numbers.get("idle_timeout_s", Limits.idle_timeout_s)),
            grants_file_size_max=int(numbers.get("grants_file_size_max", Limits.grants_file_size_max)))
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


def parse_config(text: str) -> HostopsConfig:
    """The configuration of a YAML text. Raise ConfigError."""
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"the configuration is not valid YAML: {exc}") from None
    if not isinstance(document, dict) or not all(isinstance(k, str) for k in document):
        raise ConfigError("the configuration must be a mapping")
    values: dict[str, object] = {str(k): v for k, v in document.items()}
    unknown = sorted(set(values) - KEYS)
    if unknown:
        raise ConfigError(f"unknown keys: {', '.join(unknown)}")
    deploy_root = _path(values, "deploy_root")
    if deploy_root is None:
        raise ConfigError("deploy_root is required")
    exports = _path(values, "exports")
    config = HostopsConfig(deploy_root=deploy_root,
                           grants_folder=_text(values, "grants_folder") or HostopsConfig.grants_folder,
                           socket=_path(values, "socket"),
                           exports=Path(exports) if exports is not None else EXPORTS_FOLDER,
                           docker_url=_text(values, "docker_url") or DOCKER_URL,
                           limits=_limits(values.get("limits")))
    try:
        config.server_config()
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    return config


def load_config(path: Path) -> HostopsConfig:
    return parse_config(path.read_text(encoding="utf-8"))
