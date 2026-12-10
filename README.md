# gustaw_hostops

The host operation daemon `hostops` of the gustaw services, and its client library.

- `hostops` does host and Docker operations for service containers that have no Docker socket.
- `gustaw_hostops_client` is the typed client of the protocol, blocking and with asyncio.

The kernel and Docker identify each caller. A caller holds no secret. The protocol is JSON-RPC 2.0 over a Unix
socket: [hostops.openrpc.json](hostops.openrpc.json). The design is in [sdd/DESIGN.md](sdd/DESIGN.md). The test
plan is in [sdd/STP.md](sdd/STP.md).

## Files

| Path | Content |
| --- | --- |
| `hostops.openrpc.json` | The protocol: the methods, the notification `stream.data` and the error codes. |
| `src/main.py` | The start of the daemon. |
| `src/gustaw_hostops/` | The daemon: the methods and the operations. |
| `src/gustaw_hostops_client/` | The client. `pyproject.toml` builds only this package as the wheel `gustaw-hostops-client`. |
| `config/hostops.example.yaml` | The configuration example. |
| `systemd/` | The service unit, the socket unit and the tmpfiles entry of `/run/gustaw`. |
| `packaging/` | The apt package `gustaw-hostops`: `VERSION`, `control.in`, the maintainer scripts and `build-deb.sh`. |
| `packaging/create-user.sh` | Makes the user and the group `gustaw`. The postinst of the apt package runs it. |
| `.github/workflows/` | The tests, the release of the apt package and the release of the client wheel. |
| `run.sh` | The runtime in `.venv/` and the tests: `./run.sh test`. |

## Dependencies

The daemon uses the library `peercred-rpc`: the socket server, the peer identification, the grants loader and the
audit log. `requirements.txt` pins its wheel by the URL of its GitHub release. `run.sh` installs it into `.venv/`.

The client has no dependencies. It does not use the code of the daemon.

## Configuration

The daemon reads `/etc/gustaw-hostops/hostops.yaml`. The option `--config` gives another file. Only `deploy_root`
is required. The example with each key and its default is [config/hostops.example.yaml](config/hostops.example.yaml).

```yaml
deploy_root: /home/<deployer>/containers
```

- The grants folder of each caller must be in `deploy_root`.
- Without `socket`, the daemon takes the socket of `gustaw-hostops.socket`: `/run/gustaw/hostops.sock`.
- `limits` gives the limits of the server: request size, connections, idle time, grants file size.
- The fixed constraints of `containers.run` are constants in `src/gustaw_hostops/constants.py`. No configuration
  changes them.

## Installation

Add the apt source of the gustaw packages, then install the package:

```bash
echo 'deb [trusted=yes] https://npstash.github.io/apt stable main' | sudo tee /etc/apt/sources.list.d/npstash.list
sudo apt update
sudo apt install gustaw-hostops
```

The postinst makes the venv with pip: it needs network access to GitHub and PyPI. It makes the user `gustaw` and
`/run/gustaw`. The units stay disabled until the configuration exists. Then write the configuration and start the
units:

```bash
sudo install -D -m 0644 /usr/share/doc/gustaw-hostops/hostops.example.yaml /etc/gustaw-hostops/hostops.yaml
sudo editor /etc/gustaw-hostops/hostops.yaml        # set deploy_root
sudo systemctl enable --now gustaw-hostops.socket gustaw-hostops.service
```

An upgrade of the package restarts the units if the configuration exists. `apt remove` stops and disables the
units and deletes the venv. `apt purge` also deletes `/var/lib/gustaw-hostops`. The configuration and the user
`gustaw` stay.

## Target host

The daemon runs as the unit `gustaw-hostops.service` on a host with systemd and Docker Engine. The socket unit
makes the socket `/run/gustaw/hostops.sock` with the group `gustaw` and the mode `0660`. The tmpfiles entry makes
the folder `/run/gustaw` with the owner `root:gustaw` and the mode `0750`. This project owns this folder. Other
daemons of the host put their sockets into it through their configuration.

The apt package `gustaw-hostops` does these steps. Step 4 and step 5 need the administrator:

1. Run `packaging/create-user.sh` as root. It makes the system user `gustaw` and its group, if they do not
   exist: a locked password and a home folder of mode `0750`. It stops if `gustaw` is in the group `docker`,
   `sudo` or `admin`.
2. Put the code into `/opt/gustaw-hostops/src/`, and a venv with the packages of `requirements.txt` into
   `/opt/gustaw-hostops/.venv/`. All files belong to root.
3. Install the units into `/usr/lib/systemd/system/` and the tmpfiles entry as
   `/usr/lib/tmpfiles.d/gustaw-hostops.conf`. Make `/run/gustaw`.
4. Write `/etc/gustaw-hostops/hostops.yaml` from the example, with the deploy root of the host.
5. Enable and start `gustaw-hostops.socket` and `gustaw-hostops.service`.

## Grants files

A client service has two grants files in its deploy folder, beside `compose.yaml`:

| File | Source |
| --- | --- |
| `hostops-grants.yaml` | The client project. A host path is an `.env` variable. |
| `hostops-grants.override.yaml` | The deployment project. The grants that depend on the host. |

Each key is a method name. The format is in DESIGN section 8.1. A changed grants file takes effect at the next
request. `peercred-rpc` refuses each request of a caller in these cases:

- The grants folder is not in `deploy_root`, is a link, or another user can write it.
- A grants file is a link, belongs to a user other than the owner of the folder, or another user can write it.
- A grants file is not valid, e.g. it has an unknown method.
- A container has a writable mount of a grants file, of the grants folder or of a parent of it.

## Clients

Do these steps for each client service:

1. Run the container as `gustaw`, with `security_opt: [no-new-privileges:true]` and a read-only root filesystem.
   The daemon refuses a container that runs as root.
2. Mount `/run/gustaw` read-only at `/run/gustaw`.
3. Write the grants files. Deploy the service.

### Client library

Install the wheel `gustaw-hostops-client` from its GitHub release. Put this line into the `requirements.txt` of the
client project:

```text
gustaw-hostops-client @ https://github.com/npstash/gustaw_hostops/releases/download/gustaw-hostops-client-v1.0.0/gustaw_hostops_client-1.0.0-py3-none-any.whl
```

Make a client with a preset:

```python
from gustaw_hostops_client import RunSpec, hostops_client

client = hostops_client("/run/gustaw/hostops.sock")
containers = client.containers_list()
with client.containers_watch("app") as events:
    for event in events:
        print(event["Action"])
output = client.containers_run_output(RunSpec("ghcr.io/example/scanner:1", network="none"))
```

`async_hostops_client()` gives the same methods for asyncio. Each error is a `HostOpsError`: `NotGrantedError`,
`FailedError`, `InvalidParamsError`, `TransportError` or `ProtocolError`. For the tests of a client project, use
the verified fake: `gustaw_hostops_client.fake.fake_hostops(FakeHost(...))`.

### Protocol

- Each call has its own connection. A stream method closes the connection at its end.
- `containers.run` and `containers.watch` send the notification `stream.data` for each part of the output.
- Keep the connection open during a stream. The daemon stops the container when the client closes the connection.
- Send each request line completely in the idle time limit (60 s). Else the daemon closes the connection.
- Open at most 16 connections from one container at the same time. The daemon refuses more.
- `containers.watch` takes exactly one container: one grant entry gives one container.
- `packages.upgrade` runs `apt-get update`, then the upgrade, in one job. `packages.autoremove` runs
  `apt-get autoremove --purge -y`. Both wait up to `APT_LOCK_TIMEOUT_S` (900 s) for a lock of apt or `dpkg`.
- `compose.update_services` runs `docker compose up --detach --no-deps`: it does not recreate the other services.
- A host job gives `exit_code` and `output`: the end of the job output, at most `JOB_OUTPUT_MAX` (1 MiB). The
  apt jobs also give `reboot_required`.

## Operation

```bash
systemctl status gustaw-hostops.service
journalctl -u gustaw-hostops.service | grep AUDIT
```

- Each request writes one audit line: `AUDIT {"time", "daemon", "op", "caller", "details", "result"}`.
- The audit line has no `env` value.
- At the start, `hostops` removes the containers and the image tar files of a former run.
- At the start, `hostops` logs a warning if `/run` is not a separate mount or a socket is not in `/run`.
  Then `containers.run` refuses the mount source `/`.

## Development

```bash
./run.sh test        # all tests, mypy in strict mode and the lint of explicit Any
./run.sh --config <file>
packaging/build-deb.sh [OUT_DIR]   # the apt package into OUT_DIR, default dist/; needs no root
```

## Releases

The releases are immutable. Each tag starts a workflow:

| Tag | Workflow | Release files |
| --- | --- | --- |
| `gustaw-hostops-vX.Y.Z` | `release-deb.yml` | `gustaw-hostops_X.Y.Z_all.deb`, `SHA256SUMS` |
| `gustaw-hostops-client-vX.Y.Z` | `release-client.yml` | `gustaw_hostops_client-X.Y.Z-py3-none-any.whl`, `SHA256SUMS` |

- The version of the tag must be the version in `packaging/VERSION` or `pyproject.toml`.
- Both workflows run the tests on Python 3.12 and 3.14 first.
- `release-deb.yml` installs the package in `ubuntu:24.04` and `ubuntu:26.04` containers, checks it and purges it.
  It creates the release only after these checks.

The tests use a fake Docker Engine and a fake runner of `systemd-run`. They run the methods in a real
`peercred-rpc` server with a test caller. They need no Docker.

`deploy.run_script` and `compose.update_services` check each parent folder of their files up to `/`. Their tests
have the mark `target_safe_parents`. `conftest.py` skips them if a parent of the clone is a link, has another
owner than root or the user, or is writable by other users, e.g. a folder of mode `0777`.
