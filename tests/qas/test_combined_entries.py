"""QAS-002: combined grant entries. hostops with a fake Docker API creates no container for them."""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from daemons import hostops
from fakes import FakeDockerEngine, write_grants

GRANTS = """\
run-container:
  - image: ghcr.io/x/one
    networks: [net-one]
    mounts: [{source: /srv/one, mode: rw}]
    max_timeout_s: 100
  - image: ghcr.io/x/two
    networks: [net-two]
    mounts: [{source: /srv/two, mode: ro}]
    max_timeout_s: 1000
"""
IMAGES = {"one": "ghcr.io/x/one:1", "two": "ghcr.io/x/two:1"}
NETWORKS = {"one": "net-one", "two": "net-two"}
MOUNTS = {"one": {"source": "/srv/one", "target": "/m", "mode": "rw"},
          "two": {"source": "/srv/two", "target": "/m", "mode": "ro"}}


def test_no_container_for_arguments_of_different_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "deploy"
    write_grants(folder, "hostops", GRANTS)
    engine = FakeDockerEngine()
    engine.add_caller(str(folder))
    for image in IMAGES.values():
        engine.images[image] = {"Id": image}
    # Each combination of image, network and mount that takes a value of each entry. The timeout fits both entries.
    combinations = [c for c in itertools.product(("one", "two"), repeat=3) if len(set(c)) > 1]
    with hostops(tmp_path, engine) as daemon:
        for image, network, mount in combinations:
            response = daemon.request({"op": "run-container", "image": IMAGES[image], "network": NETWORKS[network],
                                       "mounts": [MOUNTS[mount]], "timeout_s": 50})
            assert response == [{"ok": False, "error": "not-granted"}], (image, network, mount)
        assert len(combinations) == 6 and engine.created == []
        for entry in ("one", "two"):          # the same daemon runs the arguments of one single entry
            response = daemon.request({"op": "run-container", "image": IMAGES[entry], "network": NETWORKS[entry],
                                       "mounts": [MOUNTS[entry]], "timeout_s": 50})
            assert response[-1] == {"ok": True, "exit_code": 0}
    assert len(engine.created) == 2
