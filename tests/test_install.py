"""Unit tests of the install files: the configuration, the drop-in, the enrolment helper and the units (DESIGN 7.5, 9.2)."""
from __future__ import annotations

import configparser
import re
import shutil
from pathlib import Path

import pytest

from gustaw_vaultkeeper.config import ConfigError, VaultConfig, parse_config
from gustaw_vaultkeeper.constants import VAULTKEEPER_MEMORY_MAX
from gustaw_vaultkeeper.dependencies import find
from gustaw_vaultkeeper.install_helper import dropin, enrol
from gustaw_vaultkeeper.naming import credential_name, recipient_name

PROJECT = Path(__file__).resolve().parent.parent


def test_config_lists_the_vaults() -> None:
    vaults = parse_config("vaults:\n  - name: vault-example\n    home: /home/deployer/ws/vaults/vault-example\n")
    assert vaults == [VaultConfig("vault-example", Path("/home/deployer/ws/vaults/vault-example"))]
    for text in ("vaults: {}\n", "vaults:\n  - {name: ../x, home: /a}\n", "vaults:\n  - {name: v, home: 'a b'}\n",
                 "vaults:\n  - {name: v, home: /a:/b}\n", "vaults:\n  - {name: v, home: /a}\n  - {name: v, home: /b}\n",
                 "other: 1\n"):
        with pytest.raises(ConfigError):
            parse_config(text)


def test_names() -> None:
    assert recipient_name("nuc.lan") == "vaultkeeper-nuc"
    assert credential_name("vault-example") == "gustaw-vaultkeeper-vault-example"


def test_dropin_binds_each_vault_and_loads_its_passphrase() -> None:
    text = dropin([VaultConfig("vault-example", Path("/home/d/vaults/vault-example"))], "/home/d/containers")
    assert "BindReadOnlyPaths=/home/d/vaults/vault-example:/run/gustaw-vaultkeeper/vaults/vault-example\n" in text
    assert ("LoadCredentialEncrypted=gustaw-vaultkeeper-vault-example:"
            "/etc/credstore.encrypted/gustaw-vaultkeeper-vault-example.cred\n") in text
    binds = [line for line in text.splitlines() if line.startswith("BindReadOnlyPaths=")]
    assert binds == ["BindReadOnlyPaths=/home/d/vaults/vault-example:/run/gustaw-vaultkeeper/vaults/vault-example",
                     "BindReadOnlyPaths=-/home/d/containers"]          # only one deploy root, at the same path
    for root in ("/home/d/my containers", "/home/d/../x", "relative"):
        with pytest.raises(ConfigError):
            dropin([], root)


def test_install_binds_only_the_deploy_root_of_the_deployer() -> None:
    script = (PROJECT / "install.sh").read_text()
    assert '--deploy-root "$DEPLOYER_HOME/containers"' in script
    assert script.count("--deploy-root") == 1
    assert "GUSTAW_HOME/containers" not in script


def test_install_checks_the_config_before_a_change_in_etc() -> None:
    lines = (PROJECT / "install.sh").read_text().splitlines()
    check = next(n for n, line in enumerate(lines) if 'check-config --config "$config"' in line)
    commands = [(n, line) for n, line in enumerate(lines)
                if not line.lstrip().startswith("#") and not re.match(r"[A-Z_]+=", line)]   # no assignment
    writes = [n for n, line in commands if any(
        word in line for word in ("groupadd", "useradd", "usermod", "/etc/sudoers.d", '"$ETC', '"$DROPIN',
                                  '"$UNITS', '"$TMPFILES"', "systemctl"))]
    assert writes and check < min(writes)
    installed = next(n for n, line in enumerate(lines) if "vaultkeeper.yaml.tmp" in line and "install -m" in line)
    checked = next(n for n, line in enumerate(lines) if 'check-config --config "$ETC/vaultkeeper.yaml.tmp"' in line)
    moved = next(n for n, line in enumerate(lines) if line.startswith('mv -f "$ETC/vaultkeeper.yaml.tmp"'))
    assert installed < checked < moved


def test_auth_tool_is_found_in_the_install_folder(tmp_path: Path) -> None:
    script = (PROJECT / "install.sh").read_text()
    assert 'MAYA_OPT="$OPT/maya"' in script and "/opt/maya" not in script
    opt = tmp_path / "opt"
    install = opt / "gustaw_vaultkeeper"
    for folder in (install / "maya" / "tools" / "auth" / "src", opt / "maya" / "tools" / "auth" / "src"):
        folder.mkdir(parents=True)
        (folder / "credstore.py").write_text("")
    shutil.copy(PROJECT / "dependencies.txt", install / "dependencies.txt")
    # The copy in the install folder, not an old copy in /opt/maya.
    assert find("maya-agent-kit", start=install) == install / "maya"


class FakeEnrolStore:
    """credstore.Store.enrol: it writes the key file of the recipient with mode 0600 and a request."""

    def __init__(self, home: Path, recipient: str, calls: list[object]) -> None:
        self.home, self.recipient, self.calls = home, recipient, calls

    def enrol(self, name: str | None = None, provider: object = "auto") -> tuple[str, str, bool]:
        self.calls.append((self.recipient, name, provider))
        key = self.home / f"clone.{name}.key"
        key.write_text("credstore-provider: systemd-creds x\n")
        key.chmod(0o600)
        (self.home / "recipients").mkdir(exist_ok=True)
        return str(name), "SHA256:abc", False


class FakeEnrolModule:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def Store(self, vault_home: Path, *, recipient: str, access_log: bool) -> FakeEnrolStore:  # noqa: N802
        assert access_log is False
        return FakeEnrolStore(vault_home, recipient, self.calls)

    def SystemdCredsProvider(self, credential: str, *, encrypted: Path) -> object:  # noqa: N802
        return ("systemd-creds", credential, encrypted)


def test_enrol_makes_a_request_for_each_vault_without_a_key(tmp_path: Path) -> None:
    done, new = tmp_path / "vault-done", tmp_path / "vault-new"
    for home in (done, new):
        home.mkdir()
    (done / "clone.vaultkeeper-h.key").write_text("x")
    module = FakeEnrolModule()
    steps = enrol([VaultConfig("vault-done", done), VaultConfig("vault-new", new)], module, "vaultkeeper-h",
                  tmp_path / "creds")
    assert module.calls == [("vaultkeeper-h", "vaultkeeper-h",
                             ("systemd-creds", "gustaw-vaultkeeper-vault-new", tmp_path / "creds"))]
    assert (new / "clone.vaultkeeper-h.key").stat().st_mode & 0o777 == 0o644
    assert len(steps) == 1 and "approve-enrol vaultkeeper-h" in steps[0]


def unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]
    parser.read(PROJECT / "systemd" / name)
    return parser


def test_units_have_the_settings_of_the_design() -> None:
    keeper = unit("gustaw-vaultkeeper.service")["Service"]
    for key, value in {"User": "root", "CapabilityBoundingSet": "", "NoNewPrivileges": "yes",
                       "ProtectSystem": "strict", "PrivateTmp": "yes", "SystemCallFilter": "@system-service",
                       "IPAddressDeny": "any", "LimitCORE": "0", "ProtectHome": "tmpfs",
                       "LimitMEMLOCK": "infinity"}.items():
        assert keeper[key] == value, key
    assert keeper["MemoryMax"] == "1G" and VAULTKEEPER_MEMORY_MAX == 1 << 30     # mlockall locks each thread stack
    assert "BindReadOnlyPaths" not in keeper                       # only the drop-in of install.sh binds folders
    ops = unit("gustaw-hostops.service")["Service"]
    assert ops["User"] == "root" and ops["NoNewPrivileges"] == "yes" and ops["StateDirectory"] == "gustaw-hostops"
    assert ops["CapabilityBoundingSet"] == "CAP_DAC_READ_SEARCH" and ops["ProtectHome"] == "read-only"
    for name, path in (("gustaw-vaultkeeper.socket", "/run/gustaw/vaultkeeper.sock"),
                       ("gustaw-hostops.socket", "/run/gustaw/hostops.sock")):
        socket = unit(name)["Socket"]
        assert (socket["ListenStream"], socket["SocketMode"], socket["SocketGroup"]) == (path, "0660", "gustaw")
    assert (PROJECT / "systemd" / "gustaw-vaultkeeper.tmpfiles.conf").read_text().splitlines()[-1] == \
        "d /run/gustaw 0750 root gustaw -"
