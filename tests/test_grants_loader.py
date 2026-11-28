"""Unit tests of the grants loader (DESIGN 7.2 and 8.1)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import OTHER_ID, FakeDockerEngine, write_grants
from gustaw_vaultkeeper import grants as grants_module
from gustaw_vaultkeeper.docker_state import DockerState
from gustaw_vaultkeeper.grants import HOSTOPS_SCHEMA, VAULTKEEPER_SCHEMA, GrantsLoader
from gustaw_vaultkeeper.protocol import Refused

BASE = """\
list-containers: {}
watch-containers:
  - {container: app}
run-container:
  - image: ghcr.io/x/scanner
    networks: [none]
    mounts:
      - {source: /srv/data, mode: ro}
    max_timeout_s: 600
"""
OVERRIDE = """\
watch-containers:
  - {container: db}
upgrade-packages: {}
autoremove-packages: {}
"""


def loader(engine: FakeDockerEngine, daemon: str = "hostops") -> GrantsLoader:
    return GrantsLoader(daemon, HOSTOPS_SCHEMA if daemon == "hostops" else VAULTKEEPER_SCHEMA, DockerState(engine))


def test_base_and_override_are_merged(tmp_path: Path) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE, OVERRIDE)
    found = loader(FakeDockerEngine()).load(str(folder))
    assert found.of("watch-containers") == [{"container": "app"}, {"container": "db"}]
    assert found.allows("list-containers") and found.allows("upgrade-packages") and found.allows("autoremove-packages")
    assert not found.allows("list-images")
    assert [r.image for r in found.runs] == ["ghcr.io/x/scanner"]

    write_grants(folder, "vaultkeeper", "get: []\n", "get:\n  - {vault: vault-a, system: API 01}\n")
    assert loader(FakeDockerEngine(), "vaultkeeper").load(str(folder)).of("get") == [{"vault": "vault-a", "system": "API 01"}]


def test_missing_files_give_no_grants(tmp_path: Path) -> None:
    folder = tmp_path / "deploy"
    folder.mkdir()
    folder.chmod(0o755)
    found = loader(FakeDockerEngine()).load(str(folder))
    assert not found.flags and not found.entries and not found.runs


@pytest.mark.parametrize("text", [
    "unknown-op: {}\n",                                     # an operation of no daemon
    "get:\n  - {vault: v, system: s}\n",                    # an operation of the other daemon
    "list-containers: []\n",
    "watch-containers:\n  - {container: app, extra: x}\n",
    "run-container:\n  - {image: 'x:1', networks: [none], max_timeout_s: 1}\n",   # a tag in the repository
    "run-container:\n  - {image: x, user: 0, networks: [none], max_timeout_s: 1}\n",
    "- not a mapping\n",
    "list-containers: {\n",                                 # not YAML
])
def test_invalid_file_is_refused(tmp_path: Path, text: str) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", text)
    with pytest.raises(Refused, match="not valid"):
        loader(FakeDockerEngine()).load(str(folder))


def test_writable_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE)
    path = folder / "hostops-grants.yaml"
    monkeypatch.setattr(grants_module, "group_has_other_users", lambda gid, owner: True)
    path.chmod(0o664)                                         # writable by the group
    with pytest.raises(Refused, match="writable by a user other than its owner"):
        loader(FakeDockerEngine()).load(str(folder))
    path.chmod(0o646)                                         # writable by others
    with pytest.raises(Refused, match="writable by a user other than its owner"):
        loader(FakeDockerEngine()).load(str(folder))
    # A group without other users, e.g. the private group of the owner, cannot write as another user.
    monkeypatch.setattr(grants_module, "group_has_other_users", lambda gid, owner: False)
    path.chmod(0o664)
    loader(FakeDockerEngine()).load(str(folder))


def test_wrong_owner_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE)
    real = grants_module.check_folder

    def other_owner(path: str) -> os.stat_result:
        info = real(path)
        values = list(info[:10])
        values[4] = info.st_uid + 1                          # st_uid: the folder belongs to another user
        return os.stat_result(values)

    monkeypatch.setattr(grants_module, "check_folder", other_owner)
    with pytest.raises(Refused, match="owner other than the owner of the deploy folder"):
        loader(FakeDockerEngine()).load(str(folder))


def test_link_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE)
    (tmp_path / "elsewhere.yaml").write_text(BASE)
    (folder / "hostops-grants.yaml").unlink()
    (folder / "hostops-grants.yaml").symlink_to(tmp_path / "elsewhere.yaml")
    with pytest.raises(Refused):
        loader(FakeDockerEngine()).load(str(folder))


@pytest.mark.parametrize("source", ["{folder}", "{parent}", "/", "{folder}/hostops-grants.override.yaml"])
def test_writable_mount_of_folder_is_refused(tmp_path: Path, source: str) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE, OVERRIDE)
    mount_source = source.format(folder=folder, parent=tmp_path)
    engine = FakeDockerEngine()
    engine.add_container(OTHER_ID, "other", {}, mounts=[{"Type": "bind", "Source": mount_source, "RW": True}])
    with pytest.raises(Refused, match="writable mount"):
        loader(engine).load(str(folder))
    engine.add_container(OTHER_ID, "other", {}, mounts=[{"Type": "bind", "Source": mount_source, "RW": False}])
    loader(engine).load(str(folder))                         # a read-only mount is no refusal


def test_mount_of_a_sibling_is_no_refusal(tmp_path: Path) -> None:
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", BASE)
    engine = FakeDockerEngine()
    engine.add_container(OTHER_ID, "other", {}, mounts=[
        {"Type": "bind", "Source": str(tmp_path / "deploy-data"), "RW": True},
        {"Type": "bind", "Source": str(folder / "data"), "RW": True}])
    loader(engine).load(str(folder))
