"""QAS-001: combined grant entries. hostops with a fake Docker API creates no container for them."""
from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from daemons import hostops
from fakes import FakeDockerEngine, write_grants
from gustaw_hostops_client import Mount, NotGrantedError, RunSpec

GRANTS = """\
containers.run:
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
MOUNTS = {"one": Mount("/srv/one", "/m", "rw"), "two": Mount("/srv/two", "/m", "ro")}


def test_no_container_for_arguments_of_different_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    write_grants(tmp_path / "deploy", "hostops", GRANTS)
    engine = FakeDockerEngine()
    for image in IMAGES.values():
        engine.images[image] = {"Id": image}
    # Each combination of image, network and mount that takes a value of each entry. The timeout fits both entries.
    combinations = [c for c in itertools.product(("one", "two"), repeat=3) if len(set(c)) > 1]
    with hostops(tmp_path, engine) as daemon:
        client = daemon.client()
        for image, network, mount in combinations:
            spec = RunSpec(IMAGES[image], network=NETWORKS[network], mounts=[MOUNTS[mount]], timeout_s=50)
            with pytest.raises(NotGrantedError):
                client.containers_run_output(spec)
        assert len(combinations) == 6 and engine.created == []
        for entry in ("one", "two"):          # the same daemon runs the arguments of one single entry
            spec = RunSpec(IMAGES[entry], network=NETWORKS[entry], mounts=[MOUNTS[entry]], timeout_s=50)
            assert client.containers_run_output(spec).exit_code == 0
    assert len(engine.created) == 2
