"""The fixed values of hostops. The configuration file gives the values that depend on the host."""
from pathlib import Path
from typing import Final

# The fixed constraints of containers.run. No grant and no configuration changes them.
READ_FILE_SIZE_MAX: Final[int] = 1048576      # bytes: the largest file of containers.read_file
RUN_MEMORY_MAX: Final[int] = 2147483648       # bytes: the memory limit of a container of containers.run
RUN_PIDS_MAX: Final[int] = 256                # processes: the process limit of a container of containers.run
RUN_CPUS_MAX: Final[int] = 2                  # CPUs: the CPU limit of a container of containers.run
RUN_CONCURRENT_MAX: Final[int] = 1            # running containers of containers.run for each caller
RUN_TIMEOUT_DEFAULT: Final[int] = 900         # s: the timeout of containers.run when the request gives none

# Internal values.
COMPOSE_FILE_SIZE_MAX: Final[int] = 1048576      # bytes: a larger compose file or env file is refused
JOB_TIMEOUT_S: Final[int] = 3600                 # s: RuntimeMaxSec= of a transient unit of hostops
JOB_OUTPUT_MAX: Final[int] = 1048576             # bytes: the end of the job output that the response gives
DOCKER_TIMEOUT_S: Final[int] = 60                # s: the timeout of a Docker Engine API call that is not a stream
STREAM_TIMEOUT_S: Final[int] = 86400             # s: the read timeout of a stream, e.g. the output of a container
STOP_TIMEOUT_S: Final[int] = 10                  # s: the wait of a container stop before Docker kills it
APT_LOCK_TIMEOUT_S: Final[int] = 900             # s: the wait of apt for a lock of apt or dpkg (DPkg::Lock::Timeout)

# The name of the daemon: in the audit lines and in the names of the grants files.
DAEMON_NAME: Final[str] = "hostops"

# Paths on the target host.
CONFIG_FILE: Final[Path] = Path("/etc/gustaw-hostops/hostops.yaml")
EXPORTS_FOLDER: Final[Path] = Path("/var/lib/gustaw-hostops/exports")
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
