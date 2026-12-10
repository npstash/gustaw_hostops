"""The contract suite of the client: the same behaviour of the real client with hostops and of the verified fake.

A client project uses the fake gustaw_hostops_client.fake in its own tests. This suite verifies the fake.
"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from daemons import Daemon, hostops
from fakes import FakeDockerEngine, FakeJobs, write_grants
from gustaw_hostops_client import (AsyncHostOps, FailedError, HostOps, InvalidParamsError, JobResult, JsonValue,
                                   NotGrantedError, PackageJobResult, RunOutput, RunSpec, StreamData)
from gustaw_hostops_client.fake import FakeHost, async_fake_hostops, fake_hostops

APP_ID = "a" * 64
GRANTS = """\
containers.list: {}
images.list: {}
containers.watch:
  - {container: app}
containers.control:
  - {container: app}
  - {container: gone}
containers.read_file:
  - {container: app, path: /etc/one}
  - {container: app, path: /etc/missing}
containers.run:
  - {image: ghcr.io/x/scanner, networks: [none], max_timeout_s: 900}
packages.upgrade: {}
"""


def events() -> list[dict[str, JsonValue]]:
    return [{"Type": "container", "Action": action, "Actor": {"ID": APP_ID, "Attributes": {"name": "app"}}}
            for action in ("start", "die")]


class Backend(ABC):
    """A host with the container app, the file /etc/one, two events, and an output of containers.run."""

    @abstractmethod
    def client(self) -> HostOps: ...

    @abstractmethod
    def async_client(self) -> AsyncHostOps: ...


class RealBackend(Backend):
    def __init__(self, daemon: Daemon) -> None:
        self._daemon = daemon

    def client(self) -> HostOps:
        return self._daemon.client()

    def async_client(self) -> AsyncHostOps:
        return self._daemon.async_client()


class FakeBackend(Backend):
    def __init__(self) -> None:
        self.host = FakeHost(
            containers=[{"Id": APP_ID, "Names": ["/app"], "Config": {"Env": ["SECRET=1"]}}],
            images=[{"Id": "sha256:" + "2" * 64, "RepoTags": ["alpine:3"], "Config": {"Env": ["PATH=/bin"]}}],
            files={("app", "/etc/one"): b"content one"},
            run_output=[StreamData("stdout", b"hello\n"), StreamData("stderr", b"warn\n")], run_exit_code=3,
            events={"app": [event for event in events()]}, package_job=PackageJobResult(0, "done\n", False),
            not_granted={"deploy.run_script", "compose.update_services", "packages.autoremove"})

    def client(self) -> HostOps:
        return fake_hostops(self.host)

    def async_client(self) -> AsyncHostOps:
        return async_fake_hostops(self.host)


@pytest.fixture(params=["real", "fake"])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    if request.param == "fake":
        yield FakeBackend()
        return
    write_grants(tmp_path / "deploy", "hostops", GRANTS)
    engine = FakeDockerEngine()
    engine.add_container(APP_ID, "app", {}, env=["SECRET=1"])
    engine.files[(APP_ID, "/etc/one")] = b"content one"
    engine.images["ghcr.io/x/scanner:1"] = {"Id": "sha256:" + "4" * 64}
    engine.output = [("stdout", b"hello\n"), ("stderr", b"warn\n")]
    engine.exit_code = 3
    engine.events = [dict[str, object](event) for event in events()]
    with hostops(tmp_path, engine, jobs=FakeJobs()) as daemon:
        yield RealBackend(daemon)


SPEC = RunSpec("ghcr.io/x/scanner:1", network="none")


def test_lists_have_no_env(backend: Backend) -> None:
    client = backend.client()
    containers, images = client.containers_list(), client.images_list()
    assert [c["Id"] for c in containers] == [APP_ID]
    configs = [c.get("Config") for c in containers]
    assert all(isinstance(config, Mapping) and "Env" not in config for config in configs)
    assert images[0]["RepoTags"] == ["alpine:3"] and "Env" not in str(images)


def test_control(backend: Backend) -> None:
    client = backend.client()
    assert client.containers_control("app", "restart") is None
    with pytest.raises(FailedError):                 # a granted container that does not exist
        client.containers_control("gone", "start")
    with pytest.raises(InvalidParamsError):
        client.containers_control("app", "remove")    # type: ignore[arg-type]
    with pytest.raises(InvalidParamsError):
        client.containers_control("-app", "start")


def test_read_file(backend: Backend) -> None:
    client = backend.client()
    assert client.containers_read_file("app", "/etc/one") == b"content one"
    with pytest.raises(FailedError):
        client.containers_read_file("app", "/etc/missing")
    with pytest.raises(InvalidParamsError):
        client.containers_read_file("app", "/etc/./one")


def test_run(backend: Backend) -> None:
    client = backend.client()
    assert client.containers_run_output(SPEC) == RunOutput(3, b"hello\n", b"warn\n")
    with client.containers_run(SPEC) as run:
        assert [part.stream for part in run] == ["stdout", "stderr"] and run.exit_code() == 3
    with pytest.raises(InvalidParamsError):
        client.containers_run_output(RunSpec("ghcr.io/x/scanner:1", user="root"))


def test_watch(backend: Backend) -> None:
    with backend.client().containers_watch("app") as events:
        found = iter(events)
        assert [next(found)["Action"], next(found)["Action"]] == ["start", "die"]


def test_jobs(backend: Backend) -> None:
    client = backend.client()
    assert client.packages_upgrade(["vim"]) == PackageJobResult(0, "done\n", False)
    with pytest.raises(InvalidParamsError):
        client.packages_upgrade([])
    with pytest.raises(NotGrantedError):
        client.packages_autoremove()
    with pytest.raises(NotGrantedError):
        client.deploy_run_script("/srv/deploy/app")
    with pytest.raises(NotGrantedError):
        client.compose_update_services("web", ["web"])


def test_async(backend: Backend) -> None:
    async def scenario() -> None:
        client = backend.async_client()
        assert [c["Id"] for c in await client.containers_list()] == [APP_ID]
        assert await client.containers_read_file("app", "/etc/one") == b"content one"
        assert await client.containers_run_output(SPEC) == RunOutput(3, b"hello\n", b"warn\n")
        async with client.containers_watch("app") as events:
            async for event in events:
                assert event["Action"] == "start"
                break
        with pytest.raises(FailedError):
            await client.containers_control("gone", "stop")
        assert isinstance(await client.packages_upgrade(["vim"]), JobResult)

    asyncio.run(scenario())
