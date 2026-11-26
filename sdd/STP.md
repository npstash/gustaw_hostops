# Software Test Plan (STP) — gustaw_vaultkeeper

No test is written yet. Each automatic test has the mark **MISSING:** and a planned name.

## 1. Unit tests

| Test | Description | API |
| --- | --- | --- |
| **MISSING:** `tests/test_peer_identification.py::test_docker_scope_gives_container_id` | Parses a cgroup line `0::/system.slice/docker-<64 hex>.scope`. Expects the container ID. | Peer identification |
| **MISSING:** `tests/test_peer_identification.py::test_other_cgroup_is_refused` | Parses cgroup lines of a host session, a system unit and a nested cgroup. Expects a refusal for each. | Peer identification |
| **MISSING:** `tests/test_peer_identification.py::test_stopped_peer_is_refused` | Gives a pidfd of a process that stopped after the cgroup read. Expects a refusal. | Peer identification |
| **MISSING:** `tests/test_peer_identification.py::test_writable_rootfs_is_refused` | Gives a fake inspect result of a running container with a writable rootfs. Expects a refusal. | Peer identification |
| **MISSING:** `tests/test_peer_identification.py::test_identity_is_folder_and_service` | Gives a fake inspect result with compose labels. Expects the identity (deploy folder, service). Expects a refusal for a container without compose labels. | Peer identification |
| **MISSING:** `tests/test_grants_loader.py::test_base_and_override_are_merged` | Writes a base file and an override file. Expects the entries of both files for each operation. | Grants loader |
| **MISSING:** `tests/test_grants_loader.py::test_writable_file_is_refused` | Makes a grants file group-writable, then writable by others. Expects a refusal each time. | Grants loader |
| **MISSING:** `tests/test_grants_loader.py::test_wrong_owner_is_refused` | Gives a grants file an owner other than the owner of the deploy folder. Expects a refusal. | Grants loader |
| **MISSING:** `tests/test_grants_loader.py::test_writable_mount_of_folder_is_refused` | Gives a fake container list in which another container has a writable mount of the deploy folder, of a parent of it, or of a grants file. Expects a refusal for each case. Expects no refusal for a read-only mount. | Grants loader |
| **MISSING:** `tests/test_run_container.py::test_entries_never_combine` | Grants two entries. Sends the image of entry 1 with a mount of entry 2. Expects a refusal. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_power_arguments_are_checked` | Sends requests with an image of another repository, a mount source not in the entry, a read-write mount under a read-only entry, a network not in the entry, and a timeout above `max_timeout_s`. Expects a refusal for each. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_root_is_refused` | Sends `user` 0, and grants an entry with `user` 0. Expects a refusal in both cases. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_any_tag_of_repository_is_allowed` | Sends a tag and a digest of the granted repository. Expects both to be allowed. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_fixed_constraints_are_applied` | Captures the create body for the Engine API. Expects a read-only rootfs, no capabilities, `no-new-privileges`, no privileged mode, no devices, no host namespaces, non-recursive binds, the image entrypoint, the limits, and only the labels of hostops. Sends labels, an entrypoint and `network: host` in the request. Expects that they are not used or refused. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_default_user_is_caller_uid` | Sends a request without `user`. Expects the UID of the caller in the create body. | `run-container` |
| **MISSING:** `tests/test_run_container.py::test_concurrent_limit` | Starts `RUN_CONCURRENT_MAX` (1) containers for one caller, then one more. Expects a refusal of the last one. | `run-container` |
| **MISSING:** `tests/test_operations.py::test_list_operations_remove_env` | Gives fake containers and images with `Env`. Expects results of `list-containers` and `list-images` without `Env`. | `list-containers`, `list-images` |
| **MISSING:** `tests/test_operations.py::test_read_file_needs_pair` | Grants the pair (A, path 1). Sends (A, path 2) and (B, path 1). Expects a refusal for each. | `read-container-file` |
| **MISSING:** `tests/test_operations.py::test_deploy_script_owner_checks` | Makes `deploy.sh` or its folder writable by a user other than the folder owner. Expects a refusal. | `run-deploy-script` |
| **MISSING:** `tests/test_operations.py::test_package_names_are_checked` | Sends package names with options, spaces and shell characters. Expects a refusal. Expects `--only-upgrade` in the command for valid names. | `upgrade-packages` |
| **MISSING:** `tests/test_vaultkeeper.py::test_granted_get_returns_credential` | Uses a test vault in `.local_assets/`. Grants (vault, system). Expects the credential. | `get` |
| **MISSING:** `tests/test_vaultkeeper.py::test_unknown_and_ungranted_are_equal` | Sends `get` for an ungranted system and for an unknown system. Expects two equal error responses. | `get` |
| **MISSING:** `tests/test_vaultkeeper.py::test_audit_line_has_no_system_name` | Sends a granted `get`. Expects an audit line with the entry ID, and without the system name and the secrets. | Audit log |
| **MISSING:** `tests/test_vaultkeeper.py::test_vault_reload_on_change` | Changes `vault.json` of the test vault and its modification time. Expects the next `get` to use the new content. | Vault reader |

## 2. Component tests

| Test | Description | API |
| --- | --- | --- |
| **MISSING:** `tests/test_socket_server.py::test_request_over_socket` | Starts a daemon on a socket in `.local_assets/` with a fake Docker API. Sends a request as a fake container peer. Expects the response on the same connection. | Socket server |
| **MISSING:** `tests/test_socket_server.py::test_large_request_is_refused` | Sends a line longer than `REQUEST_SIZE_MAX` (64 KiB). Expects a refusal and a closed connection. | Socket server |

## 3. Functional tests

None. The service variant has no SRS.

## 4. Integration tests

None. The service variant has no SRS.

## 5. QAS tests

| Test | Description | QAS |
| --- | --- | --- |
| **MISSING:** `tests/qas/test_ungranted_credential.py` | Runs vaultkeeper with a test vault and a fake container peer. Sends ungranted and unknown systems. Expects no secret in each response and equal responses. | QAS-001 |
| **MISSING:** `tests/qas/test_combined_entries.py` | Runs hostops with a fake Docker API. Sends each combination of image and mount from different entries. Expects 0 create calls. | QAS-002 |
| **MISSING:** `tests/qas/test_grants_tamper.py` | Adds a fake container with a writable mount of the deploy folder. Sends requests to both daemons. Expects 0 allowed requests. | QAS-003 |
| **MISSING:** `tests/qas/test_non_compose_caller.py` | Connects as a host process and as a fake container without compose labels. Expects 0 allowed requests. | QAS-004 |
| **MISSING:** `tests/qas/test_vault_update.py` | Adds a system to the test vault while vaultkeeper runs. Expects the next granted `get` to return it. | QAS-007 |

## 6. Manual tests

| Test | Description | Requirement or QAS |
| --- | --- | --- |
| M-01 | Preconditions: target host with the units installed; a test container with a compose project and `/run/gustaw` mounted read-only. 1. Run `docker exec` in the test container to send a granted `get` through the read-only mount. Expected: the credential. 2. Run the same request from a host shell as `gustaw`. Expected: a refusal. 3. Send a request from a container that `hostops` created. Expected: a refusal. | QAS-004 |
| M-02 | Preconditions: a copy of `/etc/credstore.encrypted/` and `/var/lib/systemd/credential.secret` on another machine. 1. Run `systemd-creds decrypt` for a `.cred` file on the other machine. Expected: the decryption fails. | QAS-005 |
| M-03 | Preconditions: vaultkeeper runs on the target host. 1. Send `SIGSEGV` to the main process of vaultkeeper. Expected: the unit restarts. 2. Run `coredumpctl list` and look in `/var/lib/systemd/coredump/`. Expected: no dump of vaultkeeper. | QAS-006 |
| M-04 | Preconditions: the scanner can scan the host root as `gustaw`. 1. Scan the host root once as `gustaw`. 2. Scan it once as root, with the same hidden paths. 3. Compare the package lists. Expected: the lists differ only by packages in folders that only root can read. | n/a |
| M-05 | Preconditions: one service migrated with flow 7.6 of DESIGN. 1. Start the service. Expected: it gets its credentials through vaultkeeper. 2. Look for vault mounts in `docker inspect` of the container. Expected: none. 3. Look for the old clone key in the vault clone and in `recipients/`. Expected: none. | n/a |

## 7. Other tests

| Test | Description |
| --- | --- |
| **MISSING:** mypy | Static type check of `src/` and `tests/` in strict mode. No `Any`. |
