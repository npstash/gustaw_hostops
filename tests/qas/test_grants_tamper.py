"""QAS-003: a change of the own grants. A writable mount of the deploy folder refuses each request of both daemons."""
from __future__ import annotations

from pathlib import Path

import pytest

from daemons import hostops, vaultkeeper
from fakes import OTHER_ID, FakeDockerEngine, make_vault, write_grants


def test_writable_mount_of_the_deploy_folder_refuses_both_daemons(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "vault-test"
    make_vault(home, {"API 01": {"token": "t"}})
    folder = tmp_path / "deploy"
    write_grants(folder, "vaultkeeper", "get:\n  - {vault: vault-test, system: API 01}\n")
    write_grants(folder, "hostops", "list-containers: {}\nlist-images: {}\n")
    engine = FakeDockerEngine()
    engine.add_caller(str(folder))
    get = {"op": "get", "vault": "vault-test", "system": "API 01"}
    with vaultkeeper(tmp_path, home, engine) as keeper:
        assert keeper.request(get)[0]["ok"] is True                    # before the tamper
    with hostops(tmp_path, engine) as ops:
        assert ops.request({"op": "list-images"})[0]["ok"] is True

    for source in (folder, tmp_path, folder / "vaultkeeper-grants.yaml", folder / "hostops-grants.yaml"):
        engine.add_container(OTHER_ID, "tamper", {}, mounts=[{"Type": "bind", "Source": str(source), "RW": True}])
        allowed = 0
        with vaultkeeper(tmp_path, home, engine) as keeper:
            allowed += sum(keeper.request(get)[0]["ok"] is True for _ in range(3))
        with hostops(tmp_path, engine) as ops:
            allowed += sum(ops.request({"op": op})[0]["ok"] is True for op in ("list-images", "list-containers"))
        if source.name == "hostops-grants.yaml":
            assert allowed == 3       # only hostops reads this file: vaultkeeper still allows its requests
        elif source.name == "vaultkeeper-grants.yaml":
            assert allowed == 2
        else:
            assert allowed == 0, source
