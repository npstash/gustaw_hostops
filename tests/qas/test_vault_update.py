"""QAS-007: a vault update. vaultkeeper uses the new vault.json without a restart."""
from __future__ import annotations

from pathlib import Path

import pytest

from daemons import vaultkeeper
from fakes import FakeDockerEngine, make_vault, touch_vault, write_grants


def test_new_system_after_a_pull_without_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "vault-test"
    store = make_vault(home, {"API 01": {"token": "t"}})
    folder = tmp_path / "deploy"
    write_grants(folder, "vaultkeeper", "get:\n  - {vault: vault-test, system: API 01}\n"
                                        "  - {vault: vault-test, system: New 01}\n")
    engine = FakeDockerEngine()
    engine.add_caller(str(folder))
    new = {"op": "get", "vault": "vault-test", "system": "New 01"}
    with vaultkeeper(tmp_path, home, engine) as daemon:
        assert daemon.request(new) == [{"ok": False, "error": "not-granted"}]
        store.set_system("New 01", secrets={"token": "new"})      # the deployer pulls the vault clone
        touch_vault(home)
        response = daemon.request(new)
    result = response[0]["result"]
    assert response[0]["ok"] is True and isinstance(result, dict) and result["secrets"] == {"token": "new"}
