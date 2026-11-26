# Design — gustaw_vaultkeeper

## 1. Overview

gustaw_vaultkeeper gives the gustaw service containers their vault credentials and a limited set of host operations.
A caller holds no secret: the kernel and Docker identify each caller.

The project has two host daemons:

- `vaultkeeper` keeps the vaults open and gives each caller the credentials of its grants.
- `hostops` does host and Docker operations for containers that have no Docker socket.

## 2. Architectural drivers

- Functional requirements: the service variant has no SRS. Section 6 gives the required behaviour.
- Quality attributes: [QAS.md](QAS.md).
- Constraints:
  - Serve only the gustaw services: `agent_broker`, `claude_server` and `security_scanner`.
  - Protect against a compromised service container. The deployer is trusted and has root-equivalent access.
  - Put no secret into a container: no token, no key and no vault file.
  - Keep `hostops` independent of its clients. It knows no service name, no job and no tool of a client.
  - Keep grants out of the compose files.
  - A grant change takes effect with a normal deploy. It needs no install step.
  - Use Python. Use the `credstore` library of maya-agent-kit for the vault access.
  - Run each daemon as a host systemd unit, not as a container.

## 3. System context (C4 level 1)

System boundary: inside are `vaultkeeper`, `hostops` and their shared components.
Near but outside are the vault clones of the deployer, `credstore`, the `secrets_proxy` of each client, the grants files in the deploy folders, the Docker Engine and systemd.

```mermaid
flowchart TD
    C[Service container<br/><i>agent_broker, claude_server, security_scanner</i>] -->|gets credentials, JSON lines, Unix socket| S[gustaw_vaultkeeper<br/><i>this system</i>]
    C -->|requests host operations, JSON lines, Unix socket| S
    D[Deployer<br/><i>person or agent</i>] -->|deploys, writes grants files, approves enrolment| S
    S -->|inspects and runs containers, Engine API| E[Docker Engine<br/><i>external system</i>]
    S -->|reads encrypted vault, files| V[(Vault clones<br/><i>git repositories of the deployer</i>)]
    S -->|unseals key passphrases, credentials| Y[systemd and TPM<br/><i>external system</i>]
    S -->|upgrades packages, apt| A[APT<br/><i>external system</i>]
```

- **Service container:** a gustaw service. It calls the daemons through `secrets_proxy` and its own client code.
- **Deployer:** deploys the containers, writes the grants files through `prepare.sh`, runs `install.sh` and approves the enrolment of `vaultkeeper` in each vault.
- **Docker Engine:** gives the labels and mounts of the callers, and runs the containers that `hostops` creates.
- **Vault clones:** the vault homes of the deployer. They hold the encrypted vault, the recipients and the encrypted key of `vaultkeeper`.
- **systemd and TPM:** systemd decrypts the key passphrases with the TPM at the start of the `vaultkeeper` unit.
- **APT:** the package manager of the target host.

## 4. Containers (C4 level 2)

```mermaid
flowchart TD
    C[Service container] -->|get, JSON lines, /run/gustaw/vaultkeeper.sock| K
    C -->|operations, JSON lines, /run/gustaw/hostops.sock| H
    subgraph S[gustaw_vaultkeeper]
        K[vaultkeeper<br/><i>Python, systemd unit, root without capabilities</i>]
        H[hostops<br/><i>Python, systemd unit, root</i>]
    end
    K -->|reads read-only| V[(Vault clones)]
    K -->|reads passphrases| R[(/run/credentials of the unit)]
    K -->|inspects containers, Engine API| E[Docker Engine]
    H -->|inspects, creates, controls containers, Engine API| E
    K -->|reads| G[(Grants files in the deploy folders)]
    H -->|reads| G
    H -->|starts transient units, systemd-run| Y[systemd]
    K -->|audit lines| J[(journald)]
    H -->|audit lines| J
```

- **vaultkeeper:** opens each configured vault at the start. It identifies each caller and gives the credentials that the grants of the caller allow. It runs as root with an empty capability set, so that it can read the Docker API.
- **hostops:** identifies each caller and does the operations that the grants of the caller allow. It runs as root, because the operations need Docker and APT.
- **Grants files:** `hostops-grants.yaml`, `vaultkeeper-grants.yaml` and their `.override.yaml` files in the deploy folder of each client. See section 8.1.
- **Vault clones:** read-only bind mounts into the `vaultkeeper` unit.

`vaultkeeper` does not depend on `hostops`. Each daemon reads Docker itself.

## 5. Components (C4 level 3)

### 5.1 Shared components

Both daemons use these components. Each daemon has its own copy in its process.

```mermaid
flowchart TD
    subgraph D[vaultkeeper or hostops]
        SS[Socket server] --> PI[Peer identification]
        SS --> GL[Grants loader]
        SS --> OP[Operation handlers<br/><i>see 5.2 and 5.3</i>]
        OP --> AU[Audit log]
    end
    PI -->|inspect, Engine API| E[Docker Engine]
    PI -->|reads| P[(/proc/pid/cgroup)]
    GL -->|reads| G[(Grants files)]
    GL -->|lists mounts, Engine API| E
```

- **Socket server:** accepts connections on the socket that the socket unit of the daemon makes. It reads one JSON request for each line and limits the request size to `REQUEST_SIZE_MAX` (64 KiB). It gives each request to the operation handler.
- **Peer identification:** finds the identity of the caller of a connection. See flow 7.1.
- **Grants loader:** finds, checks and reads the grants files of a caller. See flow 7.2.
- **Audit log:** writes one line for each request to journald. See section 8.4.

### 5.2 vaultkeeper

```mermaid
flowchart TD
    subgraph K[vaultkeeper]
        CH[Credential handler] --> VR[Vault reader]
    end
    VR -->|Store, systemd-creds provider| CS[credstore]
    CS -->|reads| V[(Vault clones)]
    CS -->|reads| R[(/run/credentials of the unit)]
```

- **Credential handler:** checks the request against the grants of the caller and returns the credential. See flow 7.3.
- **Vault reader:** holds one `credstore` `Store` for each configured vault. It opens each `Store` at the start, with the `systemd-creds` provider and the recipient of `vaultkeeper`. It turns off the `credstore` access log. It reads `vault.json` again when its modification time changes.

### 5.3 hostops

```mermaid
flowchart TD
    subgraph H[hostops]
        DI[Operation dispatcher] --> CR[Container runner]
        DI --> IE[Image exporter]
        DI --> HJ[Host job runner]
        DI --> EW[Event watcher]
        DI --> CC[Container control]
    end
    CR -->|create, start, logs, Engine API| E[Docker Engine]
    IE -->|export image, Engine API| E
    EW -->|events, Engine API| E
    CC -->|start, stop, restart, copy file, Engine API| E
    HJ -->|transient units, systemd-run| Y[systemd]
```

- **Operation dispatcher:** finds the handler of the operation and checks the request against the grant entries of the operation. See flow 7.2.
- **Container runner:** creates the containers of `run-container`. It applies the fixed constraints of section 6.1.3. It pulls a missing image of a granted repository. See flow 7.4.
- **Image exporter:** exports an image to a tar file for a mount source `image:<id>`. It deletes the file when the container stops.
  The file is in the state folder of the unit, `/var/lib/gustaw-hostops/exports/`, because the Docker Engine must see it. A private `/tmp` of the unit is not visible to the Docker Engine.
- **Host job runner:** runs the slow operations in transient systemd units: `update-compose-services`, `run-deploy-script` and `upgrade-packages`.
- **Event watcher:** sends the Docker events of the granted containers to a caller of `watch-containers`.
- **Container control:** starts, stops and restarts a granted container. It reads a granted file from a container.

## 6. Interfaces

### 6.1 Container interfaces

#### 6.1.1 Common behaviour

These rules apply to each operation of both daemons:

- Identify the caller with flow 7.1. Refuse each caller that is not a container of a compose project.
- Read the grants of the caller with flow 7.2.
- Allow a request only if one single grant entry of the operation covers all its power arguments. Entries never combine.
- Free arguments are not in the grants. A client can change them without a grant change.
- Write one audit line for each request. See section 8.4.
- Answer each request with one JSON object on one line. A stream operation sends more lines. See section 8.2.
- Give each refusal the same error, `not-granted`: an unknown caller, a tampered grants file, a missing grant and an unknown system.

#### 6.1.2 vaultkeeper

| Container | Operation | Description |
| --- | --- | --- |
| vaultkeeper | `get` | Return the credential of one system of one vault. Power arguments: `vault` and `system`. The grant entry must give the pair (vault, system). The response has the URL, the authority information and the secrets of the system. A system that does not exist and a system that is not granted give the same error, "not granted". |

`vaultkeeper` has no list operation and no write operation.

#### 6.1.3 hostops

| Container | Operation | Description |
| --- | --- | --- |
| hostops | `list-containers` | Return the containers of the host. Remove `Env` from each container. The grant entry allows the operation. |
| hostops | `list-images` | Return the images of the host. Remove `Env` from each image. The grant entry allows the operation. |
| hostops | `watch-containers` | Send the Docker events of the requested containers until the caller closes the connection. Power argument: the containers. The grant entry gives the container names. |
| hostops | `control-container` | Start, stop or restart a container. Power argument: the container. Free argument: the action. The grant entry gives the container names. |
| hostops | `run-container` | Create and start a container, send its stdout and stderr, then its exit code. See flow 7.4. Power arguments: `image`, `user`, `network`, `mounts` (source and mode), `timeout_s`. Free arguments: `args`, `env`, `tmpfs` and the mount targets. |
| hostops | `read-container-file` | Return the content of one file in a container, up to `READ_FILE_SIZE_MAX` (1 MiB). Power arguments: the container and the path. The grant entry gives (container, path) pairs. |
| hostops | `update-compose-services` | Pull the images of the services of a compose project and recreate the services from the compose files of the project. Power argument: the project. Free argument: the services. The grant entry gives a project, or `*` for all projects. Run as a transient unit. |
| hostops | `run-deploy-script` | Run `<folder>/deploy.sh` of a deploy folder. Power argument: the folder. The grant entry gives the folders. Start the script as root in a transient unit. The script runs itself again as the owner of the folder (the `deploy.sh` template of the docker-deployment rule). Refuse the request if the script or the folder is writable by a user other than the owner of the folder. |
| hostops | `upgrade-packages` | Run `apt-get install --only-upgrade` for the requested packages. Free argument: the package names. Refuse a name that is not a valid Debian package name. The grant entry allows the operation. Run as a transient unit. |

The fixed constraints of `run-container` apply to each container that `hostops` creates. No grant can change them:

- Make the root filesystem read-only.
- Drop all capabilities. Set `no-new-privileges`.
- Do not use `--privileged`, devices, or the host PID, IPC, UTS or network namespace.
- Never run as root. The default user is the UID of the caller.
- Make each bind mount non-recursive.
- Use the entrypoint of the image.
- Set the labels only in `hostops`. Ignore labels in the request. Set the label `gustaw.hostops.caller` to the identity of the caller. Use it to count the running containers of a caller and to remove the containers after a restart of `hostops`.
- Limit the memory to `RUN_MEMORY_MAX` (2 GiB), the process count to `RUN_PIDS_MAX` (256) and the running containers of a caller to `RUN_CONCURRENT_MAX` (1).
- Stop the container after `timeout_s`. The default is `RUN_TIMEOUT_DEFAULT` (900 s).
- Refuse a mount source that is, or contains, the Docker socket, the containerd socket or `/run/gustaw`.

A container that `hostops` creates has no compose labels. Thus it cannot call `hostops` or `vaultkeeper`.

Read each `run-container` grant entry as "can run any code with this image, user, network and mounts". A client can pass any arguments to the image.

### 6.2 Component interfaces

| Component | Interface | Used by |
| --- | --- | --- |
| Socket server | Accept a connection, read a request, send the response | systemd socket |
| Peer identification | Give the identity (deploy folder, service, container ID) of the peer of a connection, or a refusal | Socket server |
| Grants loader | Give the grant entries of an identity for one daemon, or a refusal | Socket server |
| Audit log | Write one audit line | Operation handlers |
| Credential handler | Do a `get` request | Socket server |
| Vault reader | Give the credential of (vault, system) | Credential handler |
| Operation dispatcher | Check a `hostops` request against the grant entries and give it to its handler | Socket server |
| Container runner | Run a checked `run-container` request | Operation dispatcher |
| Image exporter | Give a read-only tar file of an image, and delete it | Container runner |
| Host job runner | Run a command in a transient systemd unit and give its output and exit code | Operation dispatcher |
| Event watcher | Send the events of a set of containers | Operation dispatcher |
| Container control | Start, stop or restart a container. Read a file from a container | Operation dispatcher |

## 7. Key flows

### 7.1 Caller identification

```mermaid
sequenceDiagram
    participant C as Caller process
    participant S as Socket server
    participant P as Peer identification
    participant K as Kernel
    participant E as Docker Engine
    C->>S: connect
    S->>P: identify connection
    P->>K: SO_PEERCRED, SO_PEERPIDFD
    K-->>P: PID, UID, pidfd
    P->>K: read /proc/PID/cgroup
    P->>K: check pidfd
    P->>E: inspect container ID (on a cache miss)
    E-->>P: state, rootfs mode, labels
    P-->>S: identity or refusal
```

1. Get the PID, the UID and a pidfd of the peer from the kernel.
2. Read `/proc/<pid>/cgroup`. The line must be `0::/system.slice/docker-<64 hex>.scope`. Refuse each other caller, also a host process.
3. Check the pidfd again. If the process stopped, refuse the request. This prevents PID reuse during step 2.
4. Find the container in the cache. If it is not there, inspect it. The container must run and have a read-only rootfs.
5. Read the labels `com.docker.compose.project.working_dir` and `com.docker.compose.service`. The identity is the pair (deploy folder, service).
6. Keep the identity in the cache until the container stops. Docker labels do not change during the life of a container.

A process that `docker exec` starts in a container gets the identity of that container.

### 7.2 Grant lookup and check

1. Find the grants files of the daemon in the deploy folder of the identity:
   `hostops-grants.yaml` and `hostops-grants.override.yaml`, or `vaultkeeper-grants.yaml` and `vaultkeeper-grants.override.yaml`.
2. Refuse the request if a grants file:
   - has an owner other than the owner of the deploy folder;
   - is writable by a user other than its owner.
3. Refuse the request if a container has a writable mount of a grants file, of the deploy folder or of a parent of the deploy folder.
   Check the mounts of all containers, not only the mounts of the caller.
   Keep the mount list in a cache that the Docker events update.
4. Add the entries of the override file to the entries of the base file.
5. Find one entry of the operation that covers each power argument of the request. If there is no such entry, refuse the request.

A changed grants file takes effect at the next request.

### 7.3 vaultkeeper get

```mermaid
sequenceDiagram
    participant C as secrets_proxy in the container
    participant V as vaultkeeper
    participant R as Vault reader
    C->>V: {"op": "get", "vault": "...", "system": "..."}
    V->>V: identify caller (7.1), read grants (7.2)
    alt (vault, system) is granted
        V->>R: get credential
        R-->>V: credential
        V-->>C: credential
    else not granted or not known
        V-->>C: error "not granted"
    end
    V->>V: write audit line
```

### 7.4 run-container

```mermaid
sequenceDiagram
    participant C as Client container
    participant H as hostops
    participant E as Docker Engine
    C->>H: run-container request
    H->>H: identify caller (7.1), check one grant entry (7.2)
    H->>E: pull image (if missing)
    H->>E: export image for each image: mount source
    H->>E: create container with the fixed constraints
    H->>E: start container
    E-->>H: stdout, stderr
    H-->>C: stdout, stderr
    E-->>H: exit code
    H-->>C: exit code
    H->>E: remove container, delete tar files
```

The grant entry matches the request when all these are true:

- The repository of `image` is the repository of the entry. Each tag and each digest of it is allowed.
- `user` is the UID of the caller, or a non-root user of the entry.
- `network` is in the networks of the entry.
- Each mount source is a source of the entry. The mode is the mode of the entry, or read-only under a read-write entry.
- A mount source `image:<id>` needs a source `image:*` in the entry. `<id>` must be an existing image.
- `timeout_s` is not more than the `max_timeout_s` of the entry.

### 7.5 Installation and enrolment

1. The deployer runs `sudo ./install.sh` from the project.
2. `install.sh` checks `systemd-analyze has-tpm2`. If the result is not complete, it stops and gives the package to install. It installs no package.
3. `install.sh` makes the system user `gustaw` and its group, if they do not exist:
   - with a home folder of mode `0750`, a locked password, and no `docker` or `sudo` group;
   - with the deployer (`SUDO_USER`) in the group `gustaw`, so that the deployer can read the files of `gustaw`;
   - with the sudoers drop-in `/etc/sudoers.d/gustaw`: the deployer can run commands as `gustaw` without a password. Check the file with `visudo -c`.

   The deployer adds an SSH key for `gustaw` by hand, e.g. for VS Code. The README gives the steps.
4. `install.sh` copies the code into the root-owned folder `/opt/gustaw_vaultkeeper/` and makes its venv there.
5. `install.sh` copies `config/vaultkeeper.yaml` of the deployment project to `/etc/gustaw_vaultkeeper/vaultkeeper.yaml`.
   From its vault list, it writes a unit drop-in with the `BindReadOnlyPaths=` and the `LoadCredentialEncrypted=` of each vault.
6. `install.sh` installs the systemd units and the folder `/run/gustaw`.
7. For each configured vault that has no key of `vaultkeeper`:
   1. Make a random key passphrase. Encrypt it with `systemd-creds encrypt --with-key=host+tpm2` into `/etc/credstore.encrypted/`.
   2. Make a new clone key, encrypted with the passphrase. Write it into the vault clone, mode `0644`, owned by the owner of the vault clone.
      A root process without capabilities cannot read a file of mode `0600` of the deployer.
      Its provider line names the credential: `credstore-provider: systemd-creds <credential name>`.
   3. Request the enrolment of the recipient of `vaultkeeper`. Do not commit or push in the vault clone. Give the deployer the next steps.
8. The deployer approves each enrolment from another clone, with the `credentials` skill.
9. `install.sh` starts or restarts the units.

The configuration of vaultkeeper lists the vaults:

```yaml
vaults:
  - name: <vault name>
    home: <path of the vault clone>
```

hostops has no configuration file. Its limits are constants in its code.

### 7.6 Migration of a service

Migrate one service at a time:

1. Run the container as `gustaw`. Move its data into the XDG folders of `gustaw`.
2. Set the `vaultkeeper` provider in its `secrets_proxy` configuration.
3. Remove the vault mounts and `VAULT_TOOL_DIR` from its compose file.
4. Mount `/run/gustaw` read-only into the container.
5. Write its grants files. Deploy the service.
6. Make sure that the service works.
7. Unenrol the old clone key of the service from its vault and delete the key file.

## 8. Data model

### 8.1 Grants files

Each client has two levels of grants files for each daemon:

| File | Place | Content |
| --- | --- | --- |
| `<daemon>-grants.yaml` | Client project, beside `compose.yaml` | Grants that do not depend on the host. A host path is an `.env` variable. |
| `<daemon>-grants.override.yaml` | Deployment project, beside `compose.override.yaml` | Grants that depend on the host. |

`prepare.sh` copies both files into the deploy folder and replaces the variables with the values of `.env`.

`hostops-grants.yaml`: one key for each operation. The value is a list of entries, or `{}` for an operation without power arguments.

```yaml
run-container:
  - image: <repository>            # each tag and digest is allowed
    user: <uid>[:<gid>]            # optional; default: the UID of the caller; never 0
    networks: [<network>]
    mounts:
      - {source: <host path>, mode: ro | rw}
      - {source: "image:*", mode: ro}
    max_timeout_s: <seconds>
list-containers: {}
list-images: {}
watch-containers:
  - {container: <name>}
control-container:
  - {container: <name>}
read-container-file:
  - {container: <name>, path: <path in the container>}
update-compose-services:
  - {project: <project name> | "*"}
run-deploy-script:
  - {folder: <deploy folder>}
upgrade-packages: {}
```

`vaultkeeper-grants.yaml`: the system names are only in the override file.

```yaml
get:
  - {vault: <vault name>, system: <system name>}
```

### 8.2 Requests and responses

Each request is one JSON object on one line.

```json
{"op": "get", "vault": "<vault name>", "system": "<system name>"}
```

```json
{"op": "run-container",
 "image": "<repository>:<tag>@<digest>",
 "user": "<uid>:<gid>",
 "network": "<network>",
 "env": {"<name>": "<value>"},
 "tmpfs": ["<path>"],
 "mounts": [{"source": "<host path or image:<id>>", "target": "<path>", "mode": "ro"}],
 "args": ["<arg>"],
 "timeout_s": 900}
```

The other `hostops` requests have the field `op` and the arguments of section 6.1.3.

Each response is one JSON object on one line:

```json
{"ok": true, "result": {}}
{"ok": false, "error": "not-granted | invalid-request | failed"}
```

A stream operation (`run-container`, `watch-containers`) sends one frame for each part of the output, then a last line:

```json
{"stream": "stdout | stderr | event", "data": "<base64>"}
{"ok": true, "exit_code": 0}
```

### 8.3 Files on the target host

| Path | Owner, mode | Content |
| --- | --- | --- |
| `/opt/gustaw_vaultkeeper/` | root, not writable by others | Code and venv of both daemons. Readable by all users, so that a host scan covers it. |
| `/etc/systemd/system/gustaw-vaultkeeper.service`, `gustaw-hostops.service` | root | The units. |
| `/etc/gustaw_vaultkeeper/vaultkeeper.yaml` | root | The vault list of vaultkeeper. See flow 7.5. |
| `/run/gustaw/` | root:gustaw | The sockets `vaultkeeper.sock` and `hostops.sock`, mode `0660`, group `gustaw`. The socket units make them. |
| `/var/lib/gustaw-hostops/exports/` | root, `0700` | The image tar files of `run-container`. |
| `/etc/sudoers.d/gustaw` | root, `0440` | The deployer can run commands as `gustaw`. |
| `/etc/credstore.encrypted/<credential>.cred` | root, `0600` | One key passphrase for each vault, encrypted with `host+tpm2`. |
| `<vault home>/clone.<recipient>.key` | deployer, `0644` | The clone key of `vaultkeeper`, encrypted with the passphrase. Gitignored in the vault. |
| `<deploy folder>/<daemon>-grants*.yaml` | deployer | The grants of a client. |

The `.cred` files are useless without the TPM of the target host. Do not back them up. To recover, enrol `vaultkeeper` again.

### 8.4 Audit line

One journald line for each request, with these fields:

- the time;
- the daemon and the operation;
- the caller: deploy folder, service, container ID and image ID;
- for `get`: the vault and the entry ID. Do not write the system name;
- for `hostops`: the power arguments;
- the result: allowed, refused, or failed.

The line never contains a secret, an `env` value or a system name.

## 9. Deployment

Deployment and configuration: [README.md](../README.md). **MISSING:** the README.

### 9.1 Target environment

| Item | Value |
| --- | --- |
| Hardware | ASUS NUC 15 (NUC15CRSU5), Intel Core Ultra 5 225H, 30 GiB RAM, TPM 2.0 (`/dev/tpm0`, `/dev/tpmrm0`) |
| Firmware | UEFI with Secure Boot on |
| OS | Ubuntu 26.04.1 LTS, kernel 7.0 |
| systemd | 259 |
| Container runtime | Docker 29.1.3, containerd image store, cgroup v2 with the systemd driver |
| Disk | No full-disk encryption. Unencrypted swap file. |
| `/proc` | Mounted without `hidepid` |

### 9.2 Units

| Unit | User | Main settings |
| --- | --- | --- |
| `gustaw-vaultkeeper.service` | root | `CapabilityBoundingSet=` (empty), `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `SystemCallFilter=@system-service`, `IPAddressDeny=any`, `LimitCORE=0`, `BindReadOnlyPaths=` of each vault clone to a path outside `/home`, `LoadCredentialEncrypted=` of each key passphrase. |
| `gustaw-hostops.service` | root | The hardening that its operations allow. The slow operations run in transient units. |
| `gustaw-vaultkeeper.socket`, `gustaw-hostops.socket` | — | Make the socket of each daemon: `SocketMode=0660`, `SocketGroup=gustaw`. The socket stays when its daemon restarts. |

`vaultkeeper` also sets `prctl(PR_SET_DUMPABLE, 0)` and calls `mlockall` at the start.

The containers mount `/run/gustaw` read-only. A read-only mount does not prevent a connection to a socket.

### 9.3 Dependencies

| Dependency | Container | Use |
| --- | --- | --- |
| Python 3, own venv | both | Runtime |
| `credstore` of maya-agent-kit, with the `systemd-creds` provider | vaultkeeper | Vault access |
| `systemd-creds`, TPM2 library (`libtss2-rc`) | vaultkeeper | Decryption of the key passphrases |
| Docker Engine API | both | Peer identification, grants check, operations |
| PyYAML (`safe_load` only) | both | Grants files, configuration |
| Docker SDK for Python | both | Engine API |
| `systemd-run` | hostops | Transient units |

### 9.4 Test phases

| Phase | Folder or tool |
| --- | --- |
| Static analysis | mypy on `src/` and `tests/` |
| Unit and component tests | `tests/` |
| QAS tests | `tests/qas/` |
| Manual tests | [STP.md](STP.md), section 6 |

## 10. Architecture decisions

The project has no ADRs. The decisions are in [ADL.md](ADL.md).

## 11. Open issues

- Changes outside this project:
  - `credstore`: the `systemd-creds` provider, the selection of the recipient, and an optional "no access log".
  - The reference `secrets_proxy.py` and its copies: the `vaultkeeper` provider.
  - The docker-deployment rule: the service user variant, the secrets section, and the copy of the grants files in `prepare.sh`.
  - The `deploy.sh` template: accept root and run again with `runuser` as the owner of the deploy folder (from `stat`). Stop if a user other than root and the owner runs it.
  - `security_scanner`: replace the privileged executor with `hostops` operations.
  - `agent_broker`: replace the Docker socket with `hostops` operations.
  - The deployment project: `config/vaultkeeper.yaml` for the target host.
  - Install the TPM2 library on the target host (`libtss2-rc`). `systemd-analyze has-tpm2` gives `partial` without it.
- Verified on the target host:
  - A connection to a socket through a read-only bind mount works, from a systemd unit and from a container.
  - A unit with root, an empty capability set, `ProtectHome=yes`, `ProtectSystem=strict`, `SystemCallFilter=@system-service` and `IPAddressDeny=any` reads a `BindReadOnlyPaths=` of a vault clone under `/home`. It reads files of mode `0664`, but not of mode `0600`. It cannot see `/home`. It can use the Docker API.
  - `docker update` cannot change the labels of a container.
- Verify after the installation: a host scan as `gustaw` finds almost the same packages as a scan as root (STP M-04).

## 12. Default values

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| `REQUEST_SIZE_MAX` | 65536 | bytes | n/a (constant) | Largest request line of both daemons |
| `READ_FILE_SIZE_MAX` | 1048576 | bytes | n/a (constant) | Largest file of `read-container-file` |
| `RUN_MEMORY_MAX` | 2147483648 | bytes | n/a (constant) | Memory limit of a container of `run-container` |
| `RUN_PIDS_MAX` | 256 | processes | n/a (constant) | Process limit of a container of `run-container` |
| `RUN_CONCURRENT_MAX` | 1 | containers | n/a (constant) | Running containers of `run-container` for each caller |
| `RUN_TIMEOUT_DEFAULT` | 900 | s | n/a (constant) | Timeout of `run-container` when the request gives none |
