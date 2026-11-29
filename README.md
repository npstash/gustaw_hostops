# gustaw_vaultkeeper

Two host daemons for the gustaw services `gustaw_agent_broker`, `gustaw_claude_server` and `gustaw_security_scanner`:

- `vaultkeeper` gives each service container the vault credentials of its grants.
- `hostops` does host and Docker operations for service containers without a Docker socket.

A caller holds no secret. The kernel and Docker identify each caller. The design is in
[sdd/DESIGN.md](sdd/DESIGN.md). The test plan is in [sdd/STP.md](sdd/STP.md).

## Files

| Path | Content |
| --- | --- |
| `src/main.py` | Start of `vaultkeeper`, `hostops` and the install helper. |
| `src/gustaw_vaultkeeper/` | The code of both daemons and of their shared components. |
| `systemd/` | The service units, the socket units and the tmpfiles entry of `/run/gustaw`. |
| `install.sh` | The installation and the enrolment on the target host. |
| `run.sh` | The runtime in `.venv/` and the tests: `./run.sh test`. |
| `dependencies.txt` | The folders of maya-agent-kit. `credstore` is in `tools/auth` of it. |

## Target host

Ubuntu with systemd, Docker Engine and a TPM 2.0. Install these packages before `install.sh`:

| Package | Use |
| --- | --- |
| `libtss2-rc` | `systemd-creds` uses the TPM with it. Without it, `systemd-analyze has-tpm2` gives `partial`. |
| `python3-venv` | The venv of the daemons. |
| `sudo` | The sudoers drop-in of the user `gustaw`. |

`install.sh` installs no package. If a package is missing, it stops and gives the package name.

## Configuration

Write `config/vaultkeeper.yaml` in the deployment project of the host. List each vault that
`vaultkeeper` opens:

```yaml
vaults:
  - name: vault-example                                  # the folder name of the vault
    home: /home/<deployer>/<workspace>/vaults/vault-example   # the vault clone of the deployer
```

- Use a home path with letters, digits and `._/@+-` only.
- `hostops` has no configuration file. Its limits are constants in `src/gustaw_vaultkeeper/constants.py`.

## Installation

Run `install.sh` from a clone of this project as the deployer, with sudo:

```bash
sudo ./install.sh --config <deployment project>/config/vaultkeeper.yaml
```

`install.sh` does these steps (DESIGN flow 7.5):

1. It stops if the TPM support is not complete, or if a package is missing.
2. It copies the code to `/opt/gustaw_vaultkeeper/` and the auth tool to `/opt/gustaw_vaultkeeper/maya/tools/auth/`.
   It makes the venv in `/opt/gustaw_vaultkeeper/.venv/`. All files belong to root.
3. It checks the configuration. If it is not valid, it stops before a change in `/etc`.
4. It makes the system user `gustaw` and its group, if they do not exist.
   - The home folder has mode `0750`. The password is locked.
   - It stops if `gustaw` is in the group `docker`, `sudo` or `admin`.
   - It adds the deployer to the group `gustaw`.
   - It writes `/etc/sudoers.d/gustaw`: the deployer runs commands as `gustaw` without a password.
5. It copies the configuration to `/etc/gustaw_vaultkeeper/vaultkeeper.yaml`. It writes the drop-in `/etc/systemd/system/gustaw-vaultkeeper.service.d/vaults.conf`:
   - `BindReadOnlyPaths=` of each vault clone to `/run/gustaw-vaultkeeper/vaults/<vault name>`;
   - one `LoadCredentialEncrypted=credstore.<recipient>:/etc/credstore.encrypted/credstore.<recipient>.cred`: the key passphrase of `vaultkeeper` for each vault;
   - `BindReadOnlyPaths=` of the deploy root `<deployer home>/containers`, at the same path.
6. It installs the units and makes `/run/gustaw`.
7. It enrols `vaultkeeper` in each vault that has no key of it. See "Enrolment".
8. It enables and restarts the socket units and the service units.

Run `install.sh` again for an update of the code, of the configuration or of the units.

## Enrolment

`vaultkeeper` has its own clone key in each vault. Its recipient name is `vaultkeeper-<short host name>` in each vault.
One systemd credential `credstore.vaultkeeper-<host>` holds the key passphrase for each vault.

For each vault without a key of `vaultkeeper`, `install.sh` runs the enrol command of the vault tool:
`enrol vaultkeeper-<host> --provider systemd-creds`. The command does these steps:

1. It uses the key passphrase in `/etc/credstore.encrypted/credstore.vaultkeeper-<host>.cred`. If the file
   does not exist, it makes a random key passphrase, and `systemd-creds encrypt --with-key=host+tpm2` writes
   it to the file. The TPM of this host is necessary to read it. The command never replaces the file.
2. It makes the clone key `clone.vaultkeeper-<host>.key` in the vault clone, encrypted with the key passphrase.
3. It writes the enrolment request `recipients/vaultkeeper-<host>.pub` and `.inf`. If a clone key in the vault
   home or the passphrase that you type opens the vault, it approves the enrolment at once.

Then `install.sh` sets mode `0644` on the key file. It gives the new files to the owner of the vault clone.
It does not commit and does not push.

Then do these steps as the deployer:

1. In the vault clone on the host, commit and push `recipients/vaultkeeper-<host>.pub` and `.inf`.
2. In another clone of the vault, pull. Then approve the request with the `credentials` skill.
   Compare the fingerprint with the output of `install.sh`.
3. Commit and push the approval. Then pull the vault clone on the host.
4. `vaultkeeper` opens the vault at the next request. A restart is not necessary.

Do not back up the `.cred` file. It is useless without the TPM of this host. To recover, delete the key
file of `vaultkeeper` in each vault and the `.cred` file, then run `install.sh` again. Enrol again in each vault.

## SSH key for gustaw

`install.sh` gives `gustaw` no SSH key. To log in as `gustaw`, e.g. with VS Code, add a key by hand:

```bash
sudo -u gustaw mkdir -p -m 0700 ~gustaw/.ssh
sudo -u gustaw tee -a ~gustaw/.ssh/authorized_keys < <public key file>
sudo -u gustaw chmod 0600 ~gustaw/.ssh/authorized_keys
```

The password of `gustaw` is locked. The SSH server must use PAM (`UsePAM yes`, the Ubuntu default) for a key login.

## Grants files

A client service has two grants files for each daemon in its deploy folder, beside `compose.yaml`:

| File | Source |
| --- | --- |
| `<daemon>-grants.yaml` | The client project. A host path is an `.env` variable. |
| `<daemon>-grants.override.yaml` | The deployment project. The grants that depend on the host. |

`<daemon>` is `vaultkeeper` or `hostops`. `prepare.sh` copies the files. The format is in DESIGN section 8.1.
A changed grants file takes effect at the next request.

The daemons refuse each request of a deploy folder in these cases:

- A grants file belongs to a user other than the owner of the deploy folder.
- A user other than its owner can write a grants file or the deploy folder.
- A grants file or the deploy folder is a symbolic link.
- A grants file is not valid, e.g. it has an unknown operation.
- A container has a writable mount of a grants file, of the deploy folder or of a parent of it.

`vaultkeeper` runs as root without capabilities. Thus it reads the grants only through the mode bits for others:

- Give `<deployer home>/containers` and each deploy folder `o+x`.
- Give each grants file `o+r`.

## Clients

Do these steps for each service (DESIGN flow 7.6):

1. Run the container as `gustaw`, with `security_opt: [no-new-privileges:true]` and a read-only rootfs.
   Mount `/run/gustaw` read-only into the container. The daemons refuse a container that runs as root.
2. Remove the vault mounts and `VAULT_TOOL_DIR` from the compose file.
3. Set the `vaultkeeper` socket in the `credentials` section of its `secrets_proxy` configuration:

   ```yaml
   credentials:
     vault: vault-example
     vaultkeeper: /run/gustaw/vaultkeeper.sock
     secrets:
       api_token: {entry: "<system name>", key: "token"}
   ```

4. Write its grants files. Deploy the service. Make sure that it works.
5. Unenrol the old clone key of the service from its vault. Delete the key file.

### Protocol

Each request is one JSON object on one line. Each response is one JSON object on one line.
An error is `{"ok": false, "error": "not-granted | invalid-request | failed"}`.

- `run-container` and `watch-containers` send frames `{"stream": "stdout | stderr | event", "data": "<base64>"}`.
- Keep the connection open during a stream. `hostops` stops the container when the caller closes the connection.
- Send each request line completely in `CONNECTION_IDLE_TIMEOUT_S` (60 s). Else the daemon closes the connection.
- Open at most `CALLER_CONNECTIONS_MAX` (16) connections from one container at the same time. The daemon refuses more.
- After a stream, the daemon closes the connection.
- `watch-containers` takes one container in each request: one grant entry gives one container.
- `upgrade-packages` takes `{"packages": [<name>, ...]}`. It runs `apt-get update`, then the upgrade, in one job.
- `autoremove-packages` takes no arguments. It runs `apt-get autoremove --purge -y`.
- `upgrade-packages` and `autoremove-packages` wait up to `APT_LOCK_TIMEOUT_S` (900 s) for a lock of apt or `dpkg`
  (`-o DPkg::Lock::Timeout`). They set `NEEDRESTART_MODE=l` and `NEEDRESTART_SUSPEND=1`: `needrestart` restarts no service.
- `update-compose-services` runs `docker compose up --detach --no-deps`: it does not recreate the other services.
- `update-compose-services`, `run-deploy-script`, `upgrade-packages` and `autoremove-packages` give
  `{"exit_code", "output"}`. The output is the end of the job output, at most `JOB_OUTPUT_MAX` (1 MiB).
- `upgrade-packages` and `autoremove-packages` also give `reboot_required`: true if `/run/reboot-required` exists
  after the job.

## Operation

```bash
systemctl status gustaw-vaultkeeper.service gustaw-hostops.service
journalctl -u gustaw-vaultkeeper.service -u gustaw-hostops.service | grep AUDIT
```

- Each request writes one audit line: `AUDIT {"time", "daemon", "op", "caller", "details", "result"}`.
- The audit line has no secret, no `env` value and no system name. A `get` line has the entry ID.
- At the start, `hostops` removes the containers and the image tar files of a former run.
- At the start, `hostops` logs a warning if `/run` is not a separate mount or a socket is not in `/run`.
  Then `run-container` refuses the mount source `/`.

## Development

```bash
./run.sh test        # mypy in strict mode and all tests
```

The tests use fakes for Docker, `/proc`, the peer credentials and systemd. They need no Docker and no TPM.
They use the verified fake of `credstore` of maya-agent-kit. Run `setup.sh` of the workspace if it is missing.
