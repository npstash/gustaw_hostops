"""Container control: start, stop and restart a container, and read a file of it (DESIGN 5.3)."""
from __future__ import annotations

import io
import re
import tarfile

from gustaw_vaultkeeper.constants import READ_FILE_SIZE_MAX, STOP_TIMEOUT_S
from gustaw_vaultkeeper.docker_engine import DockerEngine
from gustaw_vaultkeeper.protocol import Failed, InvalidRequest

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
ACTIONS = ("start", "stop", "restart")
TAR_OVERHEAD_MAX = 65536          # bytes: the tar headers around one file
GO_MODE_TYPE = (1 << 31) | (1 << 27) | (1 << 26) | (1 << 25) | (1 << 24) | (1 << 21) | (1 << 19)   # os.ModeType


def container_name(value: object) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise InvalidRequest("container must be a container name")
    return value


class ContainerControl:
    def __init__(self, engine: DockerEngine) -> None:
        self._engine = engine

    def resolve(self, name: str) -> str:
        """The ID of the container with exactly this name. An ID prefix is not a name."""
        found = self._engine.inspect_container(name)
        if found is None or found.get("Name") != f"/{name}" or not isinstance(found.get("Id"), str):
            raise Failed("the container does not exist")
        return str(found["Id"])

    def control(self, name: str, action: str) -> None:
        if action not in ACTIONS:
            raise InvalidRequest("action must be start, stop or restart")
        container_id = self.resolve(name)
        if action == "start":
            self._engine.start_container(container_id)
        elif action == "stop":
            self._engine.stop_container(container_id, STOP_TIMEOUT_S)
        else:
            self._engine.restart_container(container_id, STOP_TIMEOUT_S)

    def read_file(self, name: str, path: str) -> bytes:
        """The content of a regular file of at most READ_FILE_SIZE_MAX bytes. A link is not followed."""
        info, chunks = self._engine.get_archive(self.resolve(name), path)
        mode, size = info.get("mode"), info.get("size")
        if not isinstance(mode, int) or mode & GO_MODE_TYPE or not isinstance(size, int):
            raise Failed("the path is not a regular file")
        if size > READ_FILE_SIZE_MAX:
            raise Failed("the file is larger than READ_FILE_SIZE_MAX")
        data = b""
        for chunk in chunks:
            data += chunk
            if len(data) > READ_FILE_SIZE_MAX + TAR_OVERHEAD_MAX:
                raise Failed("the archive is too large")
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
                member = archive.next()
                if member is None or not member.isreg() or member.size > READ_FILE_SIZE_MAX:
                    raise Failed("the archive holds no regular file")
                content = archive.extractfile(member)
                if content is None:
                    raise Failed("the archive holds no regular file")
                return content.read(READ_FILE_SIZE_MAX + 1)[:READ_FILE_SIZE_MAX]
        except tarfile.TarError as exc:
            raise Failed(f"the archive is not valid: {exc}") from None
