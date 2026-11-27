"""QAS-004: a caller that is not a compose container, or a container of root or with privileges. 0 requests allowed."""
from __future__ import annotations

from pathlib import Path

import pytest

from daemons import hostops, vaultkeeper
from fakes import CALLER_ID, FakeDockerEngine, FakePeerSource, compose_labels, make_vault, write_grants
from gustaw_vaultkeeper.constants import CALLER_LABEL


def test_host_process_and_container_without_compose_labels_are_refused(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "vault-test"
    make_vault(home, {"API 01": {"token": "t"}})
    folder = tmp_path / "deploy"
    write_grants(folder, "vaultkeeper", "get:\n  - {vault: vault-test, system: API 01}\n")
    write_grants(folder, "hostops", "list-containers: {}\n")
    requests = [("vaultkeeper", {"op": "get", "vault": "vault-test", "system": "API 01"}),
                ("hostops", {"op": "list-containers"})]

    host = FakePeerSource(cgroup="0::/user.slice/user-1000.slice/session-2.scope\n")
    plain = FakeDockerEngine()
    plain.add_container(CALLER_ID, "plain", {})                         # no compose labels
    created = FakeDockerEngine()                                       # a container of run-container
    created.add_container(CALLER_ID, "run", {**compose_labels(str(folder), "svc"), CALLER_LABEL: "svc@/x"})
    good = FakeDockerEngine()
    good.add_caller(str(folder))
    root = FakeDockerEngine()                                           # a compose container of root
    root.add_container(CALLER_ID, "svc", compose_labels(str(folder), "svc"), user="")
    privileged = FakeDockerEngine()                                     # without no-new-privileges and CapDrop ALL
    privileged.add_container(CALLER_ID, "svc", compose_labels(str(folder), "svc"), security_opt=[])

    allowed = 0
    for engine, peer in ((good, host), (plain, FakePeerSource()), (created, FakePeerSource()),
                         (good, FakePeerSource(uid=0)), (root, FakePeerSource()), (privileged, FakePeerSource())):
        for daemon, request in requests:
            start = vaultkeeper(tmp_path, home, engine, peer) if daemon == "vaultkeeper" else hostops(tmp_path, engine, peer)
            with start as running:
                response = running.request(request)
            assert response == [{"ok": False, "error": "not-granted"}]
            allowed += response[0]["ok"] is True
    assert allowed == 0
