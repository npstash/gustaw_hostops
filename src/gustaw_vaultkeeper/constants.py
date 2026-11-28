"""The values of DESIGN section 12, and the internal values of the implementation."""
from pathlib import Path
from typing import Final

# DESIGN section 12.
REQUEST_SIZE_MAX: Final[int] = 65536          # bytes: the largest request line of both daemons
READ_FILE_SIZE_MAX: Final[int] = 1048576      # bytes: the largest file of read-container-file
RUN_MEMORY_MAX: Final[int] = 2147483648       # bytes: the memory limit of a container of run-container
RUN_PIDS_MAX: Final[int] = 256                # processes: the process limit of a container of run-container
RUN_CPUS_MAX: Final[int] = 2                  # CPUs: the CPU limit of a container of run-container
RUN_CONCURRENT_MAX: Final[int] = 1            # running containers of run-container for each caller
RUN_TIMEOUT_DEFAULT: Final[int] = 900         # s: the timeout of run-container when the request gives none
VAULTKEEPER_MEMORY_MAX: Final[int] = 1073741824   # bytes: MemoryMax= of the vaultkeeper unit (mlockall locks each stack)

# Internal values. DESIGN section 12 gives the values that a reader of DESIGN needs.
CONNECTION_IDLE_TIMEOUT_S: Final[float] = 60.0   # a connection that sends no complete request line in this time closes
CONNECTIONS_MAX: Final[int] = 64                 # more connections at the same time are closed at once
CALLER_CONNECTIONS_MAX: Final[int] = 16          # connections of one caller container at the same time; more are refused
GRANTS_FILE_SIZE_MAX: Final[int] = 1048576       # bytes: a larger grants file is refused
COMPOSE_FILE_SIZE_MAX: Final[int] = 1048576      # bytes: a larger compose file or env file is refused
JOB_TIMEOUT_S: Final[int] = 3600                 # s: RuntimeMaxSec= of a transient unit of hostops
JOB_OUTPUT_MAX: Final[int] = 1048576             # bytes: the end of the job output that the response gives
EVENTS_RETRY_S: Final[float] = 5.0               # s: the wait before the Docker events stream opens again
DOCKER_TIMEOUT_S: Final[int] = 60                # s: the timeout of a Docker Engine API call that is not a stream
STREAM_TIMEOUT_S: Final[int] = 86400             # s: the read timeout of a stream, e.g. the output of a container
STOP_TIMEOUT_S: Final[int] = 10                  # s: the wait of a container stop before Docker kills it
APT_LOCK_TIMEOUT_S: Final[int] = 900             # s: the wait of apt for a lock of apt or dpkg (DPkg::Lock::Timeout)

# Paths on the target host (DESIGN 8.3).
SOCKET_FOLDER: Final[Path] = Path("/run/gustaw")
EXPORTS_FOLDER: Final[Path] = Path("/var/lib/gustaw-hostops/exports")
CONFIG_FILE: Final[Path] = Path("/etc/gustaw_vaultkeeper/vaultkeeper.yaml")
VAULT_MOUNT_ROOT: Final[Path] = Path("/run/gustaw-vaultkeeper/vaults")   # BindReadOnlyPaths= target of each vault
DOCKER_SOCKET: Final[str] = "/run/docker.sock"
DOCKER_URL: Final[str] = "unix://" + DOCKER_SOCKET
CONTAINERD_SOCKET: Final[str] = "/run/containerd/containerd.sock"
REBOOT_REQUIRED_FILE: Final[Path] = Path("/run/reboot-required")   # apt writes it when a package needs a reboot

# Labels.
CALLER_LABEL: Final[str] = "gustaw.hostops.caller"
COMPOSE_FOLDER_LABEL: Final[str] = "com.docker.compose.project.working_dir"
COMPOSE_SERVICE_LABEL: Final[str] = "com.docker.compose.service"
COMPOSE_PROJECT_LABEL: Final[str] = "com.docker.compose.project"
COMPOSE_FILES_LABEL: Final[str] = "com.docker.compose.project.config_files"
