"""Unit tests of the configuration file, the configuration example and the systemd files."""
from __future__ import annotations

import configparser
import json
from pathlib import Path

import pytest

from gustaw_hostops.config import ConfigError, parse_config
from gustaw_hostops.constants import CALLER_LABEL, EXPORTS_FOLDER
from gustaw_hostops.methods import METHODS
from peercred_rpc import Limits

PROJECT = Path(__file__).resolve().parent.parent


def test_config_needs_only_the_deploy_root() -> None:
    config = parse_config("deploy_root: /home/deployer/containers\n")
    server = config.server_config()
    assert server.name == "hostops" and server.socket_path is None            # the socket of the socket unit
    assert server.grants.deploy_root == "/home/deployer/containers" and server.grants.folder == "{deploy_folder}"
    assert server.limits == Limits() and config.exports == EXPORTS_FOLDER
    assert server.refused_labels == frozenset({CALLER_LABEL})                 # no container of containers.run calls


def test_config_gives_the_socket_and_the_limits() -> None:
    config = parse_config("deploy_root: /srv/deploy\nsocket: /run/gustaw/hostops.sock\nexports: /srv/exports\n"
                          "limits: {caller_connections_max: 4, idle_timeout_s: 30}\n")
    server = config.server_config()
    assert server.socket_path == "/run/gustaw/hostops.sock" and config.exports == Path("/srv/exports")
    assert server.limits == Limits(caller_connections_max=4, idle_timeout_s=30.0)


@pytest.mark.parametrize("text", [
    "socket: /run/x.sock\n",                                   # no deploy root
    "deploy_root: relative/path\n",
    "deploy_root: /srv/../etc\n",
    "deploy_root: /srv\nother: 1\n",                           # an unknown key
    "deploy_root: /srv\nlimits: {connections_max: 0}\n",       # a limit that is not positive
    "deploy_root: /srv\nlimits: {size: 1}\n",
    "deploy_root: /srv\nlimits: {connections_max: yes}\n",
    "deploy_root: /srv\ngrants_folder: '{home}'\n",            # an unknown field of the pattern
    "- a list\n",
    "deploy_root: [\n",
])
def test_invalid_config_is_refused(text: str) -> None:
    with pytest.raises(ConfigError):
        parse_config(text)


def test_config_example_is_valid() -> None:
    config = parse_config((PROJECT / "config" / "hostops.example.yaml").read_text())
    assert config.deploy_root == "/home/<deployer>/containers" and config.server_config().socket_path is None


def test_methods_are_the_methods_of_the_protocol() -> None:
    document = json.loads((PROJECT / "hostops.openrpc.json").read_text())
    assert sorted(m.name for m in METHODS) == sorted(m["name"] for m in document["methods"])


def unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]
    parser.read(PROJECT / "systemd" / name)
    return parser


def test_units_have_the_settings_of_the_design() -> None:
    ops = unit("gustaw-hostops.service")["Service"]
    for key, value in {"User": "root", "NoNewPrivileges": "yes", "StateDirectory": "gustaw-hostops",
                       "StateDirectoryMode": "0700", "CapabilityBoundingSet": "CAP_DAC_READ_SEARCH",
                       "ProtectHome": "read-only", "ProtectSystem": "strict", "PrivateTmp": "yes",
                       "SystemCallFilter": "@system-service", "IPAddressDeny": "any", "LimitCORE": "0",
                       "RestrictAddressFamilies": "AF_UNIX"}.items():
        assert ops[key] == value, key
    assert ops["ExecStart"].endswith("/src/main.py --config /etc/gustaw-hostops/hostops.yaml")
    socket = unit("gustaw-hostops.socket")["Socket"]
    assert (socket["ListenStream"], socket["SocketMode"], socket["SocketGroup"]) == \
        ("/run/gustaw/hostops.sock", "0660", "gustaw")
    assert (PROJECT / "systemd" / "gustaw-hostops.tmpfiles.conf").read_text().splitlines()[-1] == \
        "d /run/gustaw 0750 root gustaw -"


def test_shell_scripts_have_lf_line_endings() -> None:
    packaging = PROJECT / "packaging"
    scripts = [PROJECT / "run.sh"] + [packaging / name for name in
                                      ("create-user.sh", "build-deb.sh", "postinst", "prerm", "postrm")]
    for script in scripts:
        assert b"\r\n" not in script.read_bytes(), script.name
    assert (PROJECT / ".gitattributes").read_text().splitlines()[0] == "* text=auto eol=lf"
