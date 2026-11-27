"""QAS-001: an ungranted credential. vaultkeeper with a test vault and a fake container peer."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from daemons import vaultkeeper
from fakes import FakeDockerEngine, make_vault, write_grants

SECRETS = {"API 01": {"token": "secret-token-1"}, "DB 01": {"password": "secret-password-1"},
           "Other 01": {"key": "secret-key-1"}}


def test_ungranted_and_unknown_systems_give_equal_responses_without_secrets(tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "vault-test"
    make_vault(home, SECRETS)
    folder = tmp_path / "deploy"
    write_grants(folder, "vaultkeeper", "get: []\n", "get:\n  - {vault: vault-test, system: API 01}\n")
    engine = FakeDockerEngine()
    engine.add_caller(str(folder))
    with vaultkeeper(tmp_path, home, engine) as daemon:
        responses = [daemon.request({"op": "get", "vault": vault, "system": system})
                     for vault, system in [("vault-test", "DB 01"), ("vault-test", "Other 01"),
                                           ("vault-test", "Unknown 01"), ("vault-other", "API 01")]]
        granted = daemon.request({"op": "get", "vault": "vault-test", "system": "API 01"})
    assert all(r == [{"ok": False, "error": "not-granted"}] for r in responses)
    text = json.dumps(responses)
    assert not any(value in text for secrets in SECRETS.values() for value in secrets.values())
    assert granted[0]["ok"] is True                    # the same daemon gives the granted system
    refused = [line for line in daemon.audit.lines if '"result":"refused"' in line]
    assert len(refused) == 4
