"""The identity of a caller (DESIGN 7.1)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContainerInfo:
    """The facts of a caller container that do not change while it runs."""

    container_id: str
    image_id: str
    deploy_folder: str      # the label com.docker.compose.project.working_dir
    service: str            # the label com.docker.compose.service


@dataclass(frozen=True)
class Identity:
    """The caller of one connection: its container and the UID and GID of the peer process."""

    container: ContainerInfo
    uid: int
    gid: int

    @property
    def deploy_folder(self) -> str:
        return self.container.deploy_folder

    @property
    def service(self) -> str:
        return self.container.service

    def label(self) -> str:
        """The value of the label gustaw.hostops.caller: <service>@<deploy folder>."""
        return f"{self.container.service}@{self.container.deploy_folder}"

    def audit(self) -> dict[str, object]:
        return {"deploy_folder": self.container.deploy_folder, "service": self.container.service,
                "container_id": self.container.container_id, "image_id": self.container.image_id}
