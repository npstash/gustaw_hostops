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
  - Serve only the gustaw services: `gustaw_agent_broker`, `gustaw_claude_server` and `gustaw_security_scanner`.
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
    C[Service container<br/><i>gustaw_agent_broker, gustaw_claude_server, gustaw_security_scanner</i>] -->|gets credentials, JSON lines, Unix socket| S[gustaw_vaultkeeper<br/><i>this system</i>]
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
- **Vault clones:** read-only bind mounts into the `vaultkeeper` unit, at `/run/gustaw-vaultkeeper/vaults/<vault name>`.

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

- **Socket server:** accepts connections on the socket that the socket unit of the daemon makes. It reads one JSON request for each line and gives each request to the operation handler. It identifies the caller once for each connection. Its limits:
  - A request line has a maximum of `REQUEST_SIZE_MAX` (64 KiB). A longer line gets `invalid-request`, then the connection closes.
  - A request line must be complete in `CONNECTION_IDLE_TIMEOUT_S` (60 s) from its start. Else the connection closes. A time limit for each read is not sufficient: a client can send one byte in each interval.
  - A daemon serves a maximum of `CONNECTIONS_MAX` (64) connections at the same time. It closes each other connection at once.
  - One caller container has a maximum of `CALLER_CONNECTIONS_MAX` (16) connections at the same time. The daemon refuses the requests of each other connection and writes the caller into the audit line.
  - A line that is not a JSON object with a text `op` gets `invalid-request`. The connection stays open.
- **Peer identification:** finds the identity of the caller of a connection. See flow 7.1.
- **Grants loader:** finds, checks and reads the grants files of a caller. See flow 7.2.
- **Audit log:** writes one line for each request to stdout. systemd gives stdout of the unit to journald. See section 8.4.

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
- **Vault reader:** holds one `credstore` `Store` for each configured vault. It opens each `Store` at the start, with the `systemd-creds` provider and the recipient of `vaultkeeper`. It turns off the `credstore` access log.
  - It reads each vault at `/run/gustaw-vaultkeeper/vaults/<vault name>`, the read-only bind mount of the unit.
  - It makes a new `Store` when the modification time, the size or the inode of `vault.json` changes. Thus a `git pull` and a rotation of the master key take effect at the next request.
  - A vault that does not open at the start does not stop the daemon. The reader tries again at each request for it, e.g. after the approval of the enrolment.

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
  At the start of `hostops`, it removes each container with the label `gustaw.hostops.caller`: the containers of a former run.
- **Image exporter:** exports an image to a tar file of mode `0444` for a mount source `image:<id>`. It deletes the file when the container stops.
  - The file is in the state folder of the unit, `/var/lib/gustaw-hostops/exports/`, because the Docker Engine must see it. A private `/tmp` of the unit is not visible to the Docker Engine.
  - It exports each image once for each request, by its full image ID. Two mount sources with different prefixes of one ID get the same file.
  - At the start of `hostops`, it deletes each tar file of a former run.
- **Host job runner:** runs the slow operations in transient systemd units: `update-compose-services`, `run-deploy-script`, `upgrade-packages` and `autoremove-packages`.
  - It starts each job with `systemd-run --wait --pipe --collect` and stdin from `/dev/null`. The unit stops after `JOB_TIMEOUT_S` (3600 s).
  - It keeps the last `JOB_OUTPUT_MAX` (1 MiB) of stdout and stderr together. See section 8.2 for the response.
- **Event watcher:** sends the Docker events of the granted containers to a caller of `watch-containers`. It removes the command line from each `exec` event. See section 6.1.3.
- **Container control:** starts, stops and restarts a granted container. A stop and a restart wait `STOP_TIMEOUT_S` (10 s) before Docker kills the container. It reads a granted file from a container.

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
- Give each refusal the same error, `not-granted`: an unknown caller, a tampered grants file, a missing grant and an unknown system. Write the reason of the refusal only into the audit line.
- Give `invalid-request` to a request with an unknown field, a field of a wrong type or an unknown operation. `run-container` ignores the field `labels`.
- Give `failed` to a granted request that the daemon cannot do, e.g. a Docker error.

#### 6.1.2 vaultkeeper

| Container | Operation | Description |
| --- | --- | --- |
| vaultkeeper | `get` | Return the credential of one system of one vault. Power arguments: `vault` and `system`. The grant entry must give the pair (vault, system). The response has the URL, the authority information and the secrets of the system. A system that does not exist and a system that is not granted give the same error, `not-granted`. A granted vault that does not open gives `failed`. |

`vaultkeeper` has no list operation and no write operation.

#### 6.1.3 hostops

| Container | Operation | Description |
| --- | --- | --- |
| hostops | `list-containers` | Return the containers of the host. Remove `Env` from each container. The grant entry allows the operation. |
| hostops | `list-images` | Return the images of the host. Remove `Env` from each image. The grant entry allows the operation. |
| hostops | `watch-containers` | Send the Docker events of the requested container until the caller closes the connection. Power argument: the container. The grant entry gives one container name. Thus a request gives exactly one container in `containers`. Remove the command line from each `exec` event: see "Events" below. |
| hostops | `control-container` | Start, stop or restart a container. Power argument: the container. Free argument: the action. The grant entry gives the container names. The name must be the exact container name, not an ID prefix. |
| hostops | `run-container` | Create and start a container, send its stdout and stderr, then its exit code. See flow 7.4. Power arguments: `image`, `user`, `network`, `mounts` (source and mode), `timeout_s`. Free arguments: `args`, `env`, `tmpfs` and the mount targets. |
| hostops | `read-container-file` | Return the content of one file in a container, up to `READ_FILE_SIZE_MAX` (1 MiB). Power arguments: the container and the path. The grant entry gives (container, path) pairs. The path must be absolute and normalized. Refuse a path that is not a regular file, e.g. a link. |
| hostops | `update-compose-services` | Pull the images of the services of a compose project and recreate the services from the compose files of the project. Power argument: the project. Free argument: the services. The grant entry gives a project, or `*` for all projects. Run two transient units: `docker compose pull`, then `docker compose up --detach --no-deps` if the pull succeeds. The option `--no-deps` keeps the other services of the project as they are. See "Compose projects" below. |
| hostops | `run-deploy-script` | Run `<folder>/deploy.sh` of a deploy folder. Power argument: the folder. The grant entry gives the folders. Start the script as root in a transient unit. The script runs itself again as the owner of the folder (the `deploy.sh` template of the docker-deployment rule). See "Deploy scripts" below for the refusals. |
| hostops | `upgrade-packages` | Run `apt-get update`, then `apt-get install --only-upgrade -y` for the requested packages, in one transient unit. Run the install only if the update succeeds. Use the apt options of "Package jobs" below. Free argument: the package names. Refuse a name that is not a valid Debian package name. The grant entry allows the operation. Give the exit code, the output and `reboot_required`. |
| hostops | `autoremove-packages` | Run `apt-get autoremove --purge -y` in a transient unit. It removes each package that apt marks as removable, e.g. old kernels. Use the apt options of "Package jobs" below. The operation has no arguments. The grant entry allows the operation. Give the exit code, the output and `reboot_required`. |

The fixed constraints of `run-container` apply to each container that `hostops` creates. No grant can change them:

- Make the root filesystem read-only.
- Drop all capabilities. Set `no-new-privileges`.
- Do not use `--privileged`, devices, or the host PID, IPC, UTS or network namespace. Use a private IPC and cgroup namespace.
- Refuse the network `host` and each network `container:<name>`. A request without a network gets the network `none`.
- Never run as root. Refuse UID 0 and GID 0, also from a grant entry. The default user is the UID and the GID of the caller. The container always gets an explicit `<uid>:<gid>`.
- Make each bind mount non-recursive. Mount each `image:` source read-only.
- Mount each `tmpfs` path with the options `rw,nosuid,nodev`.
- Use the entrypoint of the image.
- Set the labels only in `hostops`. Ignore labels in the request. Set the label `gustaw.hostops.caller` to the identity of the caller. Use it to count the containers of a caller and to remove the containers after a restart of `hostops`.
- Limit the memory to `RUN_MEMORY_MAX` (2 GiB) without swap. Limit the CPUs to `RUN_CPUS_MAX` (2 CPUs).
- Limit the process count to `RUN_PIDS_MAX` (256).
- Limit the containers of a caller to `RUN_CONCURRENT_MAX` (1). The Docker Engine counts them: each container with the label `gustaw.hostops.caller=<identity>` that did not stop. A lock for each caller keeps two requests of one caller from both passing the count.
- Use the log driver `none`. The output goes to the caller only through the attach to the container.
- Copy no proxy configuration of the Docker client of root into the container.
- Stop the container after `timeout_s`. The default is `RUN_TIMEOUT_DEFAULT` (900 s). Stop it also when the caller closes the connection.
- Remove the container and its anonymous volumes after the run.
- Refuse a host mount source in `/run`. Do this check after the grant check. Use the real path of the source: follow each link, e.g. `/var/run` becomes `/run`. Refuse the real path `/run` and each real path that starts with `/run/`.
- Refuse the host mount source `/` if `root_bind_unsafe` is true. `hostops` sets `root_bind_unsafe` once at its start, and logs a warning:
  - if `/` and `/run` have the same device ID, i.e. `/run` is not a separate mount;
  - if the real path of the Docker socket or of the containerd socket is not in `/run`.
  A non-recursive bind of `/` does not show the separate mounts below it. Thus it does not show the sockets and `/run/gustaw` in the tmpfs `/run`.
- Refuse a host mount source if a container can write it, or a parent of it, through a mount. Use the mount check of flow 7.2. Such a container can put a link in place of the source after the check, before Docker resolves the source. Do the check, the creation and the start under one lock of `hostops`.

A container that `hostops` creates has the label `gustaw.hostops.caller`. Thus it cannot call `hostops` or `vaultkeeper` (flow 7.1).

Read each `run-container` grant entry as "can run any code with this image, user, network and mounts". A client can pass any arguments to the image.

##### Events

Docker writes the command line of `docker exec` into the action of each `exec` event, e.g. `exec_start: <command>`. A command line can contain a secret. Thus `watch-containers` changes each `exec` event:

- Keep only the part of the action before the `:`, e.g. `exec_start`. Do the same for the old field `status`.
- Keep only the attributes `name`, `image`, `execID` and `exitCode`. Remove each attribute value that contains the command line.

##### Package jobs

`upgrade-packages` and `autoremove-packages` run apt with these options:

- the environment `DEBIAN_FRONTEND=noninteractive`;
- the environment `NEEDRESTART_MODE=l` and `NEEDRESTART_SUSPEND=1`: `needrestart` only lists the services to restart, and does not run during the job;
- the apt option `-o DPkg::Lock::Timeout=<APT_LOCK_TIMEOUT_S>`: wait `APT_LOCK_TIMEOUT_S` (900 s) for a lock of apt or `dpkg`, e.g. of `unattended-upgrades`. `apt-get update` gets this option too;
- the `dpkg` options `--force-confdef` and `--force-confold`: keep a changed configuration file of the host.

The package names of `upgrade-packages` are arguments of the command, not shell text.

After the unit stops, `reboot_required` is `true` if the file `/run/reboot-required` exists on the host. apt writes this file when an installed package needs a reboot. The operation never reboots the host.

##### Compose projects

`update-compose-services` finds the folder and the compose files of a project in the labels of its containers. It ignores each container with the label `gustaw.hostops.caller`: the image of such a container can give compose labels. The containers of the project must agree on the folder and the files.

The operation refuses the request in these cases:

- The checks of flow 7.2 fail for the project folder: owner, write bits, link, writable container mounts. The mount check covers the compose files too.
- A compose file fails one of these checks:
  - It is a regular file, not a link.
  - Its owner is the owner of the folder.
  - No other user can write it.
- A compose file has `include`, or a service with `extends` of another file. `hostops` does not check the files that they name.
- An env file fails the checks of a compose file. The env files are the `.env` of the folder and each `env_file` of a service.
- A container has a writable mount of an env file or of a parent of it.
- An existing parent folder of an env file fails one of these checks:
  - Its owner is root or the owner of the project folder.
  - No other user can write it.
- A variable of an `env_file` path cannot be resolved from the `.env` of the folder. A literal `$` in the path is refused too.

A missing env file is no refusal. A relative `env_file` path is relative to the project folder. Also check the path relative to the folder of its compose file, if that file exists. A compose file or an env file has a maximum of `COMPOSE_FILE_SIZE_MAX` (1 MiB).

##### Deploy scripts

`run-deploy-script` refuses the request in these cases:

- The checks of flow 7.2 fail for the folder: owner, write bits, link, writable container mounts. The mount check covers `deploy.sh` too.
- `deploy.sh` fails one of these checks:
  - It is a regular file, not a link.
  - Its owner is the owner of the folder.
  - No other user can write it.
  - Its owner can execute it.
- A parent folder of the folder fails one of these checks:
  - Its owner is root or the owner of the folder.
  - No other user can write it.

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
    E-->>P: state, rootfs mode, user, security options, labels
    P-->>S: identity or refusal
```

1. Get the PID, the UID, the GID and a pidfd of the peer from the kernel. Refuse a peer with the UID 0 or the GID 0.
2. Read `/proc/<pid>/cgroup`. The line must be `0::/system.slice/docker-<64 hex>.scope`. Refuse each other caller, also a host process.
3. Check the pidfd again. If the process stopped, refuse the request. This prevents PID reuse during step 2.
4. Find the container in the cache. If it is not there, inspect it. Refuse the container in these cases:
   - It does not run, or its rootfs is writable.
   - It runs as root: its `Config.User` is empty, or its user or its group is `0` or `root`. Its `HostConfig.GroupAdd` contains `0` or `root`.
   - It has neither `no-new-privileges` in `HostConfig.SecurityOpt` nor `ALL` in `HostConfig.CapDrop`. Each form that Docker reads as true counts, e.g. `no-new-privileges`, `no-new-privileges:true` and `no-new-privileges=true`.
   - It has the label `gustaw.hostops.caller`: `hostops` created it.
5. Read the labels `com.docker.compose.project.working_dir` and `com.docker.compose.service`. The identity is the pair (deploy folder, service). Refuse a container without these labels, or with a folder that is not absolute.
6. Keep the identity in the cache until the container stops. Docker labels do not change during the life of a container. Use the cache only while the stream of the Docker events is open. If the stream stops, open it again after `EVENTS_RETRY_S` (5 s).
7. Close the pidfd after each result, also after a refusal.

A process that `docker exec` starts in a container gets the identity of that container. Thus a caller needs `no-new-privileges` or no capabilities: a process that gets root in the container is refused in step 1.

### 7.2 Grant lookup and check

1. Find the grants files of the daemon in the deploy folder of the identity:
   `hostops-grants.yaml` and `hostops-grants.override.yaml`, or `vaultkeeper-grants.yaml` and `vaultkeeper-grants.override.yaml`.
   A missing grants file gives no grants.
2. Refuse the request if the deploy folder is a link or is not a folder. Refuse it if another user can write it.
3. Refuse the request if a grants file:
   - is a link or is not a regular file;
   - has an owner other than the owner of the deploy folder;
   - is writable by a user other than its owner;
   - is larger than `GRANTS_FILE_SIZE_MAX` (1 MiB), or is not valid.
4. Refuse the request if a container has a writable mount of a grants file, of the deploy folder or of a parent of the deploy folder.
   - Check the mounts of all containers, also of the stopped containers: a stopped container can start again.
   - Check the paths as given and with each link resolved.
   - A mount with an unknown mode counts as writable.
   - Keep the mount list in a cache. Each container event clears it.
5. Add the entries of the override file to the entries of the base file.
6. Find one entry of the operation that covers each power argument of the request. If there is no such entry, refuse the request.

A changed grants file takes effect at the next request.

"Writable by a user other than the owner" means one of these:

- The write bit for others is set.
- The write bit for the group is set, and another user is in the group.

A user is in the group as a member or with it as primary group. Thus a private group of the owner, e.g. with the umask `0002`, is no refusal. An unknown group counts as a group with other users.

The checks use the mode bits only. See section 11 for POSIX ACLs.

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
        V-->>C: error "not-granted"
    else granted, but the vault does not open
        V-->>C: error "failed"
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

Before the match, apply the fixed constraints of section 6.1.3 that the request shows: the network and the user. After the match, check the host mount sources against `/run` (section 6.1.3).

The grant entry matches the request when all these are true:

- The repository of `image` is exactly the repository of the entry. Each tag and each digest of it is allowed. A longer repository name with the same start is another repository.
- `user` matches:
  - no `user`, or the UID of the caller with no GID or the GID of the caller: the container gets the UID and the GID of the caller;
  - else exactly the `user` of the entry: the container gets that UID, and the GID of the entry or of the caller.
- `network` is in the networks of the entry.
- Each mount source is a source of the entry. A sub-folder of a source is another source. The mode is the mode of the entry, or read-only under a read-write entry.
- A mount source `image:<id>` needs a source `image:*` in the entry, and the mode `ro`. `<id>` is an image ID or a prefix of it with at least 12 hex digits. It must be an existing image.
- `timeout_s` is not more than the `max_timeout_s` of the entry.

The first matching entry gives the user. Then the container runner pulls a missing image and exports the image mounts. Then it does these steps under its locks:

1. Count the containers of the caller.
2. Do the mount check of the sources.
3. Create the container, attach to it and start it.

### 7.5 Installation and enrolment

1. The deployer runs `sudo ./install.sh --config <deployment project>/config/vaultkeeper.yaml` from the project.
   `install.sh` stops if it does not run through `sudo`: `SUDO_USER` is the deployer.
2. `install.sh` checks `systemd-analyze has-tpm2`. If the result is not complete, it stops and gives the package to install. It installs no package.
   It also stops if `systemd-creds`, `visudo`, `python3`, the Python venv module or `docker` is missing.
3. `install.sh` copies the code into the root-owned folder `/opt/gustaw_vaultkeeper/` and makes its venv there.
   It copies the auth tool of maya-agent-kit to `/opt/gustaw_vaultkeeper/maya/tools/auth/src/`. The submodule lookup finds it through the first line `./maya` of `dependencies.txt`.
4. `install.sh` checks the configuration source and each vault clone in it. If the check fails, it stops before a change in `/etc`.
5. `install.sh` makes the system user `gustaw` and its group, if they do not exist:
   - with a home folder of mode `0750`, a locked password, and no `docker`, `sudo` or `admin` group. If `gustaw` is in one of these groups, `install.sh` stops and gives the command that removes it;
   - with the deployer in the group `gustaw`, so that the deployer can read the files of `gustaw`;
   - with the sudoers drop-in `/etc/sudoers.d/gustaw` and the line `<deployer> ALL=(gustaw) NOPASSWD: ALL`. Check the file with `visudo -c` before it replaces the old file.

   The deployer adds an SSH key for `gustaw` by hand, e.g. for VS Code. The README gives the steps.
6. `install.sh` copies the configuration to `/etc/gustaw_vaultkeeper/vaultkeeper.yaml`. It checks the copy again before it replaces the old file.
   It writes a unit drop-in for the vaults of the configuration and for the deploy root. See section 9.2.
7. `install.sh` installs the systemd units and the folder `/run/gustaw`.
8. For each configured vault that has no key of `vaultkeeper`, run the enrol command of the vault tool in-process:
   `enrol <recipient> --provider systemd-creds --vault-home <vault home>`. Do not reimplement the enrolment.
   1. The command uses the systemd credential `credstore.<recipient>` in `/etc/credstore.encrypted/credstore.<recipient>.cred`.
      If the file exists, the command decrypts it and uses its key passphrase. Else it makes a random key passphrase and encrypts it
      with `systemd-creds encrypt --with-key=host+tpm2` and an explicit empty PCR list (`--tpm2-pcrs=`). It never replaces the file.
   2. The command writes a new clone key, encrypted with the key passphrase. Its provider line is `credstore-provider: systemd-creds`.
   3. The command writes the enrolment request `recipients/<recipient>.pub` and `.inf`.
   4. `install.sh` sets mode `0644` on the key file. A root process without capabilities cannot read a file of mode `0600` of the deployer.
      It gives the new files of root in the vault clone to the owner of the vault clone.
   5. Do not commit or push in the vault clone. Give the deployer the next steps and the fingerprint.

   The recipient comes from the host: `vaultkeeper-<short host name>`, the same in each vault. Thus one systemd credential serves each vault.
9. The deployer approves each enrolment from another clone, with the `credentials` skill.
10. `install.sh` enables and restarts the socket units and the service units.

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
   Set `security_opt: [no-new-privileges:true]` and `read_only: true` in its compose file (flow 7.1).
2. Set the `vaultkeeper` provider in its `secrets_proxy` configuration: the key `credentials.vaultkeeper` gives the socket path.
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
autoremove-packages: {}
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

The other `hostops` requests have the field `op` and the arguments of section 6.1.3:

```json
{"op": "list-containers"}
{"op": "watch-containers", "containers": ["<name>"]}
{"op": "control-container", "container": "<name>", "action": "start | stop | restart"}
{"op": "read-container-file", "container": "<name>", "path": "<path>"}
{"op": "update-compose-services", "project": "<project>", "services": ["<service>"]}
{"op": "run-deploy-script", "folder": "<deploy folder>"}
{"op": "upgrade-packages", "packages": ["<package>"]}
{"op": "autoremove-packages"}
```

A request with another field gets `invalid-request`.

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

`watch-containers` has no last line: it ends when the caller closes the connection, or with `failed` if the Docker events stop. The connection closes after a stream.

A host job (`update-compose-services`, `run-deploy-script`, `upgrade-packages`, `autoremove-packages`) gives the exit code and the end of the output of its last unit:

```json
{"ok": true, "result": {"exit_code": 0, "output": "<the last JOB_OUTPUT_MAX bytes of stdout and stderr>"}}
```

`upgrade-packages` and `autoremove-packages` also give `reboot_required` (see "Package jobs" in section 6.1.3):

```json
{"ok": true, "result": {"exit_code": 0, "output": "<...>", "reboot_required": false}}
```

`read-container-file` gives `{"ok": true, "result": {"data": "<base64>"}}`.

### 8.3 Files on the target host

| Path | Owner, mode | Content |
| --- | --- | --- |
| `/opt/gustaw_vaultkeeper/` | root, not writable by others | Code and venv of both daemons. Readable by all users, so that a host scan covers it. |
| `/opt/gustaw_vaultkeeper/maya/tools/auth/src/` | root, not writable by others | The auth tool of maya-agent-kit with `credstore`. |
| `/etc/systemd/system/gustaw-vaultkeeper.service`, `gustaw-hostops.service` | root | The units. |
| `/etc/systemd/system/gustaw-vaultkeeper.service.d/vaults.conf` | root | The drop-in of `install.sh`: the vault mounts, the key passphrases and the deploy root. |
| `/etc/gustaw_vaultkeeper/vaultkeeper.yaml` | root | The vault list of vaultkeeper. See flow 7.5. |
| `/run/gustaw/` | root:gustaw, `0750` | The sockets `vaultkeeper.sock` and `hostops.sock`, mode `0660`, group `gustaw`. The socket units make them. A tmpfiles entry makes the folder. |
| `/run/gustaw-vaultkeeper/vaults/<vault name>` | in the `vaultkeeper` unit only | The read-only bind mount of each vault clone. |
| `/var/lib/gustaw-hostops/exports/` | root, `0700` | The image tar files of `run-container`. |
| `/etc/sudoers.d/gustaw` | root, `0440` | The deployer can run commands as `gustaw`. |
| `/etc/credstore.encrypted/credstore.<recipient>.cred` | root, `0600` | The key passphrase of the recipient of `vaultkeeper`, encrypted with `host+tpm2`. It opens the clone key of `vaultkeeper` in each vault. |
| `<vault home>/clone.<recipient>.key` | deployer, `0644` | The clone key of `vaultkeeper`, encrypted with the passphrase. Gitignored in the vault. |
| `<deploy folder>/<daemon>-grants*.yaml` | deployer | The grants of a client. `vaultkeeper` reads them through the mode bits for others: give the deploy root and each deploy folder `o+x`, and each grants file `o+r`. |

The `.cred` files are useless without the TPM of the target host. Do not back them up. To recover, enrol `vaultkeeper` again.

### 8.4 Audit line

One journald line for each request: `AUDIT <JSON object>` on stdout of the daemon. The object has these keys:

- `time`: the UTC time, e.g. `2026-11-27T10:00:00.000000Z`;
- `daemon` and `op`;
- `caller`: deploy folder, service, container ID and image ID, or `null` for a caller that is not identified;
- `details`:
  - for `get`: the vault and the entry ID. Do not write the system name;
  - for `hostops`: the power arguments, the free arguments that are not secret, and the exit code of a job or a container;
  - for a refusal or a failure: the reason;
- `result`: `allowed`, `refused` or `failed`.

The line never contains a secret, an `env` value or a system name.

## 9. Deployment

Deployment and configuration: [README.md](../README.md).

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
| `gustaw-vaultkeeper.service` | root | `CapabilityBoundingSet=` (empty), `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=tmpfs`, `PrivateTmp=yes`, `SystemCallFilter=@system-service`, `IPAddressDeny=any`, `LimitCORE=0`, `LimitMEMLOCK=infinity`, `MemoryMax=` of `VAULTKEEPER_MEMORY_MAX` (1 GiB). The drop-in of `install.sh` adds `BindReadOnlyPaths=` of each vault clone to a path outside `/home`. It adds one `LoadCredentialEncrypted=credstore.<recipient>:/etc/credstore.encrypted/credstore.<recipient>.cred`. It adds `BindReadOnlyPaths=` of `<deployer home>/containers` at the same path. |
| `gustaw-hostops.service` | root | `CapabilityBoundingSet=CAP_DAC_READ_SEARCH`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=read-only`, `StateDirectory=gustaw-hostops` with mode `0700`, `PrivateTmp=yes`, `SystemCallFilter=@system-service`, `IPAddressDeny=any`, `LimitCORE=0`. The slow operations run in transient units without this hardening. |
| `gustaw-vaultkeeper.socket`, `gustaw-hostops.socket` | — | Make the socket of each daemon: `SocketMode=0660`, `SocketGroup=gustaw`. The socket stays when its daemon restarts. |

Both service units also set `PrivateDevices=yes`, `ProtectKernelTunables=yes`, `ProtectKernelModules=yes`, `ProtectKernelLogs=yes`, `ProtectControlGroups=yes`, `ProtectClock=yes`, `ProtectHostname=yes`, `RestrictNamespaces=yes`, `RestrictRealtime=yes`, `RestrictSUIDSGID=yes`, `LockPersonality=yes`, `UMask=0077`, `RestrictAddressFamilies=AF_UNIX` and `SystemCallArchitectures=native`.

`vaultkeeper`:

- `ProtectHome=tmpfs` gives the unit an empty `/home`. The unit sees only the bind of `<deployer home>/containers`, at the same path. The grants files are at the paths of the compose labels, thus the path must not change. The user `gustaw` never deploys: its home has no deploy root.
- The unit has no capabilities. Thus it reads the grants only through the mode bits for others: `o+x` on the deploy root and on each deploy folder, `o+r` on each grants file. The umask `0002` of the deployer gives these bits.
- The daemon calls `prctl(PR_SET_DUMPABLE, 0)` and `mlockall(MCL_CURRENT | MCL_FUTURE)` at the start, before it reads a secret. If a call fails, the daemon stops. `mlockall` needs `LimitMEMLOCK=infinity`.
- `mlockall` locks the complete stack of each thread. `VAULTKEEPER_MEMORY_MAX` (1 GiB) fits `CONNECTIONS_MAX` (64) connection threads with a margin.

`hostops`:

- `CAP_DAC_READ_SEARCH` lets it read the grants files, the compose files, the env files and `deploy.sh` of other users. `ProtectHome=read-only` lets it see them.

The containers mount `/run/gustaw` read-only. A read-only mount does not prevent a connection to a socket.

### 9.3 Dependencies

| Dependency | Container | Use |
| --- | --- | --- |
| Python 3, own venv | both | Runtime |
| `credstore` of maya-agent-kit, with the `systemd-creds` provider | vaultkeeper | Vault access |
| `systemd-creds`, TPM2 library (`libtss2-rc`) | vaultkeeper | Decryption of the key passphrases |
| Docker Engine API | both | Peer identification, grants check, operations |
| PyYAML (`safe_load` only) | both | Grants files, compose files, configuration |
| `cryptography` | vaultkeeper | The cryptography of `credstore` |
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

- The enrol command of the vault tool approves at once if a clone key in the vault home or a typed passphrase opens the vault. Step 8 of flow 7.5 then gives an approved enrolment, not a request. Not decided: keep this, or make the step give only a request.

- Changes outside this project:
  - `credstore`:
    - the `systemd-creds` provider, the selection of the recipient, and an optional "no access log";
    - the method `open` of `Store`: open the vault now, not at the first read;
    - the method `entry_id` of `Store`: the entry ID of a system;
    - the function `automatic_providers`: the providers that `enrol` can select without a provider argument. `systemd-creds` is never automatic.
  - The reference `secrets_proxy.py` and its copies: the `vaultkeeper` provider, with the configuration key `credentials.vaultkeeper` for the socket path.
  - The docker-deployment rule: the service user variant, the secrets section, and the copy of the grants files in `prepare.sh`.
  - The `deploy.sh` template: accept root and run again with `runuser` as the owner of the deploy folder (from `stat`). Stop if a user other than root and the owner runs it.
  - `gustaw_security_scanner`: replace the privileged executor with `hostops` operations.
  - `gustaw_security_scanner`: move the Trivy cache to a folder that the scanner container does not mount, e.g. `${HOST_CACHE_HOME}/gustaw_security_scanner-trivy`. `run-container` refuses a source that a container can write (section 6.1.3).
  - Each client: set `security_opt: [no-new-privileges:true]` (flow 7.6).
  - `gustaw_agent_broker`: replace the Docker socket with `hostops` operations.
  - The deployment project: `config/vaultkeeper.yaml` for the target host.
  - Install the TPM2 library on the target host (`libtss2-rc`). `systemd-analyze has-tpm2` gives `partial` without it.
- Verified on the target host:
  - A connection to a socket through a read-only bind mount works, from a systemd unit and from a container.
  - A unit with root, an empty capability set, `ProtectHome=yes`, `ProtectSystem=strict`, `SystemCallFilter=@system-service` and `IPAddressDeny=any` reads a `BindReadOnlyPaths=` of a vault clone under `/home`. It reads files of mode `0664`, but not of mode `0600`. It cannot see `/home`. It can use the Docker API.
  - `docker update` cannot change the labels of a container.
- Verify after the installation:
  - A host scan as `gustaw` finds almost the same packages as a scan as root (STP M-04).
  - `vaultkeeper` with `ProtectHome=tmpfs` reads the grants files through the bind of `<deployer home>/containers`.
  - The memory of `vaultkeeper` stays below `VAULTKEEPER_MEMORY_MAX` (1 GiB) with `CONNECTIONS_MAX` (64) connections.
  - The output of `run-container` reaches the caller with the log driver `none`.
  - `hostops` logs no warning about `root_bind_unsafe` at its start: `/run` is a separate mount in its unit, and the sockets are in `/run`.
  - `apt-get update` waits for the lock of the package lists with `DPkg::Lock::Timeout`.
- Known limits:
  - The checks of the owner and the write bits do not read POSIX ACLs. An ACL can give write access to another user. Do not set ACLs on the deploy folders, the grants files, the compose files, the env files and `deploy.sh`.

## 12. Default values

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| `REQUEST_SIZE_MAX` | 65536 | bytes | n/a (constant) | Largest request line of both daemons |
| `READ_FILE_SIZE_MAX` | 1048576 | bytes | n/a (constant) | Largest file of `read-container-file` |
| `RUN_MEMORY_MAX` | 2147483648 | bytes | n/a (constant) | Memory limit of a container of `run-container` |
| `RUN_PIDS_MAX` | 256 | processes | n/a (constant) | Process limit of a container of `run-container` |
| `RUN_CPUS_MAX` | 2 | CPUs | n/a (constant) | CPU limit of a container of `run-container` (`NanoCpus`) |
| `RUN_CONCURRENT_MAX` | 1 | containers | n/a (constant) | Running containers of `run-container` for each caller |
| `RUN_TIMEOUT_DEFAULT` | 900 | s | n/a (constant) | Timeout of `run-container` when the request gives none |
| `VAULTKEEPER_MEMORY_MAX` | 1073741824 | bytes | `MemoryMax=` of the unit | Memory limit of the `vaultkeeper` unit |
| `CONNECTION_IDLE_TIMEOUT_S` | 60 | s | n/a (constant) | Time limit of one request line, from its start |
| `CONNECTIONS_MAX` | 64 | connections | n/a (constant) | Connections of one daemon at the same time |
| `CALLER_CONNECTIONS_MAX` | 16 | connections | n/a (constant) | Connections of one caller container at the same time |
| `GRANTS_FILE_SIZE_MAX` | 1048576 | bytes | n/a (constant) | Largest grants file |
| `COMPOSE_FILE_SIZE_MAX` | 1048576 | bytes | n/a (constant) | Largest compose file or env file of `update-compose-services` |
| `JOB_TIMEOUT_S` | 3600 | s | n/a (constant) | `RuntimeMaxSec=` of a transient unit of `hostops` |
| `JOB_OUTPUT_MAX` | 1048576 | bytes | n/a (constant) | End of the job output in the response of a host job |
| `STOP_TIMEOUT_S` | 10 | s | n/a (constant) | Wait of a stop or restart of `control-container` before Docker kills the container |
| `EVENTS_RETRY_S` | 5 | s | n/a (constant) | Wait before the daemon opens the Docker events stream again |
| `APT_LOCK_TIMEOUT_S` | 900 | s | n/a (constant) | Wait of apt for a lock of apt or `dpkg` in `upgrade-packages` and `autoremove-packages` (`DPkg::Lock::Timeout`) |
