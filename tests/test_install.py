"""Unit tests of the install files: the configuration, the drop-in, the enrolment helper and the units (DESIGN 7.5, 9.2)."""
from __future__ import annotations

import configparser
import os
import re
import shutil
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

from gustaw_vaultkeeper.config import ConfigError, VaultConfig, parse_config
from gustaw_vaultkeeper.constants import VAULTKEEPER_MEMORY_MAX
from gustaw_vaultkeeper.dependencies import find
from gustaw_vaultkeeper.install_helper import dropin, enrol
from gustaw_vaultkeeper import install_helper, naming
from gustaw_vaultkeeper.install_helper import _credstore
from gustaw_vaultkeeper.naming import recipient_name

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
    assert not hasattr(naming, "credential_name")


def test_dropin_binds_each_vault_and_loads_the_one_passphrase() -> None:
    text = dropin([VaultConfig("vault-example", Path("/home/d/vaults/vault-example")),
                   VaultConfig("vault-ops", Path("/home/d/vaults/vault-ops"))], "/home/d/containers", "vaultkeeper-nuc")
    loads = [line for line in text.splitlines() if line.startswith("LoadCredential")]
    assert loads == ["LoadCredentialEncrypted=credstore.vaultkeeper-nuc:"
                     "/etc/credstore.encrypted/credstore.vaultkeeper-nuc.cred"]   # one credential for each vault
    binds = [line for line in text.splitlines() if line.startswith("BindReadOnlyPaths=")]
    assert binds == ["BindReadOnlyPaths=/home/d/vaults/vault-example:/run/gustaw-vaultkeeper/vaults/vault-example",
                     "BindReadOnlyPaths=/home/d/vaults/vault-ops:/run/gustaw-vaultkeeper/vaults/vault-ops",
                     "BindReadOnlyPaths=-/home/d/containers"]          # only one deploy root, at the same path
    for root in ("/home/d/my containers", "/home/d/../x", "relative"):
        with pytest.raises(ConfigError):
            dropin([], root, "vaultkeeper-nuc")


def test_install_starts_the_units_after_the_enrolment() -> None:
    lines = (PROJECT / "install.sh").read_text().splitlines()
    enrolled = next(n for n, line in enumerate(lines) if '"${HELPER[@]}" enrol' in line)
    started = [n for n, line in enumerate(lines) if line.startswith(("systemctl enable", "systemctl restart"))]
    assert started and enrolled < min(started)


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


class FakeCredstore:
    """credstore.main: the enrol command writes the key file of mode 0600, the .pub and the .inf; a request."""

    def __init__(self, code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.code = code

    def main(self, argv: list[str] | None = None) -> int:
        assert argv is not None
        self.calls.append(argv)
        if self.code:
            return self.code
        home, name = Path(argv[1]), argv[3]
        key = home / f"clone.{name}.key"
        key.write_text("credstore-provider: systemd-creds\n")
        key.chmod(0o600)
        (home / "recipients").mkdir(exist_ok=True)
        (home / "recipients" / f"{name}.pub").write_bytes(b"public key")
        (home / "recipients" / f"{name}.inf").write_text("[clone]\n")
        print(f"recipient\t{name}\nfingerprint\tSHA256:abc")
        return 0

    def fingerprint(self, public_pem: bytes) -> str:
        assert public_pem == b"public key"
        return "SHA256:abc"


def test_enrol_runs_the_enrol_command_of_the_tool_for_each_vault_without_a_key(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    done, new = tmp_path / "vault-done", tmp_path / "vault-new"
    for home in (done, new):
        home.mkdir()
    (done / "clone.vaultkeeper-h.key").write_text("x")
    owner = os.stat(new)
    chowned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: chowned.append((Path(path).name, uid, gid)))
    real_stat = Path.stat

    def stat_as_root(path: Path, follow_symlinks: bool = True) -> os.stat_result:   # files of the root process
        result = real_stat(path, follow_symlinks=follow_symlinks)
        return os.stat_result((result.st_mode, result.st_ino, result.st_dev, result.st_nlink, 0, 0,
                               *tuple(result)[6:]))
    monkeypatch.setattr(Path, "stat", stat_as_root)
    module = FakeCredstore()
    steps = enrol([VaultConfig("vault-done", done), VaultConfig("vault-new", new)], module, "vaultkeeper-h")
    assert module.calls == [["--vault-home", str(new), "enrol", "vaultkeeper-h", "--provider", "systemd-creds"]]
    monkeypatch.undo()
    assert (new / "clone.vaultkeeper-h.key").stat().st_mode & 0o777 == 0o644
    assert sorted(name for name, _, _ in chowned) == ["clone.vaultkeeper-h.key", "recipients",
                                                      "vaultkeeper-h.inf", "vaultkeeper-h.pub"]
    assert {(uid, gid) for _, uid, gid in chowned} == {(owner.st_uid, owner.st_gid)}
    assert len(steps) == 1 and "approve-enrol vaultkeeper-h" in steps[0] and "SHA256:abc" in steps[0]
    out = capsys.readouterr().out
    assert "vault-done: vaultkeeper has a key already" in out
    assert "vault-new: recipient vaultkeeper-h, fingerprint SHA256:abc, request" in out


def test_enrol_stops_when_the_enrol_command_fails(tmp_path: Path) -> None:
    home = tmp_path / "vault-new"
    home.mkdir()
    with pytest.raises(RuntimeError, match="vault-new: the enrol command of the vault tool failed .exit code 1"):
        enrol([VaultConfig("vault-new", home)], FakeCredstore(code=1), "vaultkeeper-h")


def test_enrol_with_the_vault_tool_and_a_fake_systemd_creds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    """The real enrol command of credstore, in-process; only systemd-creds and root are fakes."""
    credstore = cast(ModuleType, _credstore())
    sealed = tmp_path / "credstore.encrypted"

    def systemd_creds(argv: list[str], data: bytes) -> tuple[int, bytes]:
        if argv[1] == "decrypt":
            return 0, Path(argv[-2]).read_bytes()
        Path(argv[-1]).write_bytes(data)
        return 0, b""
    provider = credstore.SystemdCredsProvider(environ={}, encrypted=sealed, run=systemd_creds)
    monkeypatch.setattr(credstore, "PROVIDERS", [provider])
    monkeypatch.setattr(credstore.SystemdCredsProvider, "can_write", lambda self: True)
    monkeypatch.setattr(credstore, "_tty", lambda: False)
    monkeypatch.setattr(credstore, "BACKUPS", tmp_path / "backups")
    homes = [tmp_path / "vault-a", tmp_path / "vault-b"]
    for home in homes:
        credstore.Store(home, "test-passphrase").create_vault()
    steps = enrol([VaultConfig(home.name, home) for home in homes], cast(install_helper._EnrolModule, credstore),
                  "vaultkeeper-h")
    assert [p.name for p in sealed.iterdir()] == ["credstore.vaultkeeper-h.cred"]   # one credential, reused
    secret = (sealed / "credstore.vaultkeeper-h.cred").read_text()
    for home in homes:
        key = home / "clone.vaultkeeper-h.key"
        assert key.read_bytes().startswith(b"credstore-provider: systemd-creds\n")
        assert key.stat().st_mode & 0o777 == 0o644
    assert len(steps) == 2 and all("approve-enrol vaultkeeper-h" in step for step in steps)
    out = capsys.readouterr()
    assert secret not in out.out + out.err                                      # no secret is printed
    assert "key\tencrypted, key passphrase in systemd-creds" in out.out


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
