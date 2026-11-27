"""Image exporter: a read-only tar file of an image for a mount source image:<id> (DESIGN 5.3)."""
from __future__ import annotations

import uuid
from pathlib import Path

from gustaw_vaultkeeper.constants import EXPORTS_FOLDER
from gustaw_vaultkeeper.docker_engine import DockerEngine


class ImageExporter:
    def __init__(self, engine: DockerEngine, folder: Path = EXPORTS_FOLDER) -> None:
        self._engine = engine
        self.folder = folder

    def export(self, image_id: str) -> Path:
        """Write the image into a new tar file of mode 0444. The Docker Engine mounts it into a container."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.folder / f"{uuid.uuid4().hex}.tar"
        try:
            self._engine.export_image(image_id, target)
            target.chmod(0o444)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target

    def delete(self, path: Path) -> None:
        path.unlink(missing_ok=True)

    def clean(self) -> None:
        """Delete each tar file that a former run left, e.g. after a crash."""
        if self.folder.is_dir():
            for path in self.folder.glob("*.tar"):
                path.unlink(missing_ok=True)
