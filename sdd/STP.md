# Software Test Plan (STP) — gustaw_vaultkeeper

The automatic tests use fakes from `tests/fakes.py`: a Docker Engine in memory, a peer source for the peer
credentials and `/proc`, and a runner for `systemd-run`. The vault tests use the verified fake `credstore_fake` of
maya-agent-kit with a test vault folder in `.local_assets/`.

## 1. Unit tests

| Test | Description | API |
| --- | --- | --- |
| `tests/test_peer_identification.py::test_docker_scope_gives_container_id` | Parses a cgroup line `0::/system.slice/docker-<64 hex>.scope`, with and without a line break. Expects the container ID. | Peer identification |
| `tests/test_peer_identification.py::test_other_cgroup_is_refused` | Parses the cgroup files of a host session, a system unit, a nested cgroup, an ID that is too short, a file with two lines and an empty file. Expects a refusal of the parser and of the identification for each. | Peer identification |
| `tests/test_peer_identification.py::test_stopped_peer_is_refused` | Gives a pidfd of a process that stopped after the cgroup read. Expects a refusal and a closed pidfd. | Peer identification |
| `tests/test_peer_identification.py::test_writable_rootfs_is_refused` | Gives a fake inspect result of a running container with a writable rootfs, then of a stopped container. Expects a refusal for each. | Peer identification |
| `tests/test_peer_identification.py::test_identity_is_folder_and_service` | Gives a fake inspect result with compose labels. Expects the identity (deploy folder, service, container ID) and the UID and GID of the peer. Expects a refusal for a container without compose labels and for a container with the label `gustaw.hostops.caller`. | Peer identification |
| `tests/test_peer_identification.py::test_root_peer_is_refused` | Gives a fake peer with the UID 0, then with the GID 0, in a migrated caller container. Expects a refusal and a closed pidfd each time. | Peer identification |
| `tests/test_peer_identification.py::test_container_with_root_group_is_refused` | Gives a fake inspect result with `HostConfig.GroupAdd` that contains `0` or `root`. Expects a refusal for each. | Peer identification |
| `tests/test_peer_identification.py::test_container_with_other_added_group_is_accepted` | Gives a fake inspect result with `HostConfig.GroupAdd` `44`. Expects the identity. | Peer identification |
| `tests/test_peer_identification.py::test_container_of_root_is_refused` | Gives a fake inspect result with `Config.User` empty, `0`, `root`, `0:1000`, `root:root`, `00`, `1000:0`, `1000:root` and `1000:00`. Expects a refusal for each. | Peer identification |
| `tests/test_peer_identification.py::test_container_without_privileges_is_accepted` | Gives `HostConfig.SecurityOpt` with `no-new-privileges`, `no-new-privileges:true`, `no-new-privileges=true` and `no-new-privileges=1`, and `CapDrop` `ALL` without `no-new-privileges`. Expects an identity for each. | Peer identification |
| `tests/test_peer_identification.py::test_container_that_can_get_privileges_is_refused` | Gives no security options, `no-new-privileges:false`, `no-new-privileges=no` with a partial `CapDrop`, and a lowercase `all`. Expects a refusal for each. | Peer identification |
| `tests/test_peer_identification.py::test_pidfd_is_closed_when_the_kernel_gives_no_process` | Calls the Linux peer source with a fake connection that gives the PID 0 and an open file descriptor as pidfd. Expects a refusal and a closed file descriptor. | Peer identification |
| `tests/test_peer_identification.py::test_identity_cache_lasts_until_the_container_stops` | Identifies a caller while the events stream is open. Removes the container from the fake Docker. Expects the identity from the cache. Sends a `die` event. Expects a refusal. | Peer identification |
| `tests/test_grants_loader.py::test_base_and_override_are_merged` | Writes a base file and an override file for each daemon. Expects the entries of both files for each operation, and the operations without power arguments of both files. | Grants loader |
| `tests/test_grants_loader.py::test_missing_files_give_no_grants` | Loads a deploy folder without grants files. Expects no grants. | Grants loader |
| `tests/test_grants_loader.py::test_invalid_file_is_refused` | Writes grants files with an unknown operation, an operation of the other daemon, a wrong value type, an unknown entry field, an image with a tag, a root user, a list as document and a YAML error. Expects a refusal for each. | Grants loader |
| `tests/test_grants_loader.py::test_writable_file_is_refused` | Makes a grants file group-writable with a group of other users, then writable by others. Expects a refusal each time. Makes it group-writable with a group that has only the owner. Expects no refusal. | Grants loader |
| `tests/test_grants_loader.py::test_wrong_owner_is_refused` | Gives the deploy folder an owner other than the owner of the grants file. Expects a refusal. | Grants loader |
| `tests/test_grants_loader.py::test_link_is_refused` | Replaces a grants file with a symbolic link. Expects a refusal. | Grants loader |
| `tests/test_grants_loader.py::test_writable_mount_of_folder_is_refused` | Gives a fake container list in which another container has a writable mount of the deploy folder, of a parent of it, of `/`, or of a grants file. Expects a refusal for each case. Expects no refusal for a read-only mount. | Grants loader |
| `tests/test_grants_loader.py::test_mount_of_a_sibling_is_no_refusal` | Gives writable mounts of a sibling folder with a common name prefix and of a sub-folder of the deploy folder. Expects no refusal. | Grants loader |
| `tests/test_run_container.py::test_entries_never_combine` | Grants two entries. Sends the image of entry 1 with a mount of entry 2, and the image of entry 2 with the network of entry 1. Expects a refusal for each. Expects entry 1 for a request of entry 1. | `run-container` |
| `tests/test_run_container.py::test_power_arguments_are_checked` | Sends requests with an image of another repository, a repository with a longer name, a mount source not in the entry, a read-write mount under a read-only entry, a sub-folder of a granted source, a network not in the entry, and a timeout above `max_timeout_s`. Expects a refusal for each. | `run-container` |
| `tests/test_run_container.py::test_root_is_refused` | Sends `user` 0, `user` with GID 0, and the user of another entry. Expects a refusal for each. Expects the user of the entry for a request of that entry. Parses a grants file with an entry with `user` 0. Expects an error. | `run-container` |
| `tests/test_run_container.py::test_any_tag_of_repository_is_allowed` | Sends a tag, a digest, a tag with a digest and no tag of the granted repository. Expects each to be allowed. Expects an error for a digest that is not valid. | `run-container` |
| `tests/test_run_container.py::test_fixed_constraints_are_applied` | Captures the create body for the Engine API. Expects a read-only rootfs, no capabilities, `no-new-privileges`, no privileged mode, no devices, no host namespaces, non-recursive read-only binds, an exported tar file for the image mount that is deleted after the run, no entrypoint, the memory, process and CPU limits (`NanoCpus` of `RUN_CPUS_MAX`), the log driver `none`, and only the labels of hostops. Expects the stdout and stderr frames and the exit code, and no `env` value in the audit lines. Sends labels in the request; expects that they are not used. Sends an entrypoint, the privileged mode, `network: host` and a mount source that contains the Docker socket; expects an error for each and no other create call. | `run-container` |
| `tests/test_run_container.py::test_default_user_is_caller_uid` | Sends a request without `user`. Expects the UID and the GID of the caller in the create body. | `run-container` |
| `tests/test_run_container.py::test_concurrent_limit` | Starts `RUN_CONCURRENT_MAX` (1) containers for one caller, then one more. Expects a refusal of the last one. Expects that a new request runs after the first container stops. | `run-container` |
| `tests/test_run_container.py::test_docker_counts_the_containers_of_a_caller` | Adds a stopped container with the label of the caller and a running container of another caller. Expects a run. Starts the container of the caller, as of a former hostops. Expects a refusal and no create call. | `run-container` |
| `tests/test_run_container.py::test_two_starts_of_one_caller_at_the_same_moment` | Holds a first request of a caller in the create call. Sends a second request of the caller. Expects no second create call while the first holds the lock. Then expects a refusal of the second request. | `run-container` |
| `tests/test_run_container.py::test_writable_mount_of_a_source_is_refused` | Adds a stopped container with a mount of the granted source `/srv/data`, of its parent, of a sub-folder and of a sibling with a common prefix. Expects a refusal and no create call for a writable mount of the source and of the parent. Expects a run for a read-only mount, the sub-folder and the sibling. | `run-container` |
| `tests/test_run_container.py::test_image_mount_needs_no_mount_check` | Adds a container with a writable mount of the folder of the tar files. Sends an image mount. Expects a run. | `run-container` |
| `tests/test_run_container.py::test_missing_image_is_pulled` | Sends an image that is not on the host. Expects a pull and a create call. Sends an image that the pull cannot get. Expects an error and no create call. | `run-container` |
| `tests/test_run_container.py::test_timeout_kills_the_container` | Runs a container with a timer that ends at once. Expects the timer with `timeout_s` and a kill of the container. | `run-container` |
| `tests/test_run_container.py::test_forbidden_sources_are_refused` | Grants `/run`, `/var/run/docker.sock` and `/` as mount sources. Sends each. Expects a refusal for each. | `run-container` |
| `tests/test_run_container.py::test_each_image_is_exported_once` | Sends three image mounts of one image: two ID prefixes and the full ID. Expects one export of the full ID and one tar file for the three mounts. | `run-container` |
| `tests/test_run_container.py::test_sdk_calls_remove_volumes_add_no_proxy_and_attach_without_logs` | Calls the Docker SDK implementation of the Engine API with a recording API client. Expects a create call without the proxy variables of the Docker configuration of root, a removal with `force` and the anonymous volumes, and an attach without `logs`. | `run-container` |
| `tests/test_operations.py::test_list_operations_remove_env` | Gives fake containers and images with `Env`. Expects results of `list-containers` and `list-images` without `Env` and its values. Expects a refusal of an operation that is not granted. | `list-containers`, `list-images` |
| `tests/test_operations.py::test_read_file_needs_pair` | Grants the pair (A, path 1). Expects the content for (A, path 1). Sends (A, path 2) and (B, path 1). Expects a refusal for each. Sends a path that is not normalized. Expects an error. | `read-container-file` |
| `tests/test_operations.py::test_container_name_is_not_an_id_prefix` | Grants a container name that is a prefix of the ID of another container. Expects an error and no restart. | `control-container` |
| `tests/test_operations.py::test_control_container` | Restarts a granted container. Expects the restart. Sends an unknown action and an ungranted container. Expects an error and a refusal. | `control-container` |
| `tests/test_operations.py::test_watch_needs_one_entry_for_its_containers` | Grants two containers in two entries. Sends a watch of both and a watch of an ungranted container. Expects a refusal for each. | `watch-containers` |
| `tests/test_operations.py::test_deploy_script_owner_checks` | Runs a granted `deploy.sh`. Expects a `systemd-run` command with the folder and the script, and the exit code and the output. Makes `deploy.sh`, then its folder, writable by others. Expects a refusal each time. Sends a folder that no entry gives. Expects a refusal. | `run-deploy-script` |
| `tests/test_operations.py::test_deploy_script_writable_mount_is_refused` | Gives a fake container with a writable mount of the deploy folder, of its parent and of `deploy.sh`. Expects a refusal and no command for each. Expects the job for a read-only mount of the folder. | `run-deploy-script` |
| `tests/test_operations.py::test_deploy_script_parents_are_checked` | Makes a parent of the deploy folder writable by others. Expects a refusal. | `run-deploy-script` |
| `tests/test_operations.py::test_package_names_are_checked` | Sends package names with options, spaces, shell characters, upper case, one character, an empty list and a text. Expects an error and no command for each. | `upgrade-packages` |
| `tests/test_operations.py::test_valid_package_names_are_upgraded` | Sends valid package names. Expects `apt-get install --only-upgrade` with the names in a `systemd-run` command, and `DEBIAN_FRONTEND=noninteractive`. | `upgrade-packages` |
| `tests/test_operations.py::test_update_compose_services` | Grants `*`. Gives a fake compose project. Expects the `pull` and `up --detach` commands with the project folder and its compose file. Sends a service name that is an option. Expects an error. Adds a container with a writable mount of the project folder. Expects a refusal. | `update-compose-services` |
| `tests/test_operations.py::test_compose_labels_of_a_run_container_are_ignored` | Gives a fake container with the label `gustaw.hostops.caller` and the compose labels of a project in another folder. Expects an error for that project. Adds a real project with the same name. Expects the commands of the real project only. | `update-compose-services` |
| `tests/test_operations.py::test_update_compose_services_checks_the_env_files` | Gives a project with a `.env`, an `env_file` with a variable of `.env` in another folder, and a relative `env_file`. Expects the jobs. Makes each env file writable by others, then `.env` a link. Expects a refusal each time. Adds a container with a writable mount of the other folder, then of the env file. Expects a refusal each time. Deletes the optional env file. Expects the jobs. | `update-compose-services` |
| `tests/test_operations.py::test_compose_files_that_hostops_cannot_check_are_refused` | Gives compose files with an `env_file` variable that is not set, a `:?` variable that is missing, a literal `$`, a nested variable, `include`, `extends` of another file, and a list as document. Expects a refusal and no job for each. | `update-compose-services` |
| `tests/test_operations.py::test_interpolation_of_env_file_paths` | Replaces the variables `${A}`, `$A`, `:-`, `-`, `:?` and `:+` with set, empty and missing variables. Expects the values of docker compose. Parses a `.env` with a comment, `export`, quotes, an inline comment and a line without `=`. Expects the variables. | `update-compose-services` |
| `tests/test_operations.py::test_parents_of_a_missing_env_file_are_checked` | Makes a parent of a missing env file writable by others. Expects a refusal. | `update-compose-services` |
| `tests/test_operations.py::test_exec_events_have_no_command_line` | Watches a granted container. Gives an `exec_start` event with the command in the action, in `status` and in an attribute, an `exec_die` event and a `start` event. Expects the action `exec_start`, only the allowed attributes, no command text in the frames, and the `start` event without a change. | `watch-containers` |
| `tests/test_operations.py::test_audit_line_of_a_refusal` | Sends an ungranted `control-container`. Expects an audit line with the result `refused`, the operation, the power argument and the caller. | Audit log |
| `tests/test_vaultkeeper.py::test_granted_get_returns_credential` | Uses a test vault. Grants (vault, system). Expects the URL, the authority information and the secrets. Expects a Store with the recipient of vaultkeeper. | `get` |
| `tests/test_vaultkeeper.py::test_unknown_and_ungranted_are_equal` | Sends `get` for an ungranted system, for a granted unknown system and for a granted vault that is not configured. Expects three equal error responses. | `get` |
| `tests/test_vaultkeeper.py::test_audit_line_has_no_system_name` | Sends a granted and an ungranted `get`. Expects audit lines with the vault and the entry ID, and without the system names, the secret names and the secrets. | Audit log |
| `tests/test_vaultkeeper.py::test_vault_reload_on_change` | Sends two `get` requests. Expects one Store. Changes a secret, `vault.json` of the test vault and its modification time. Expects a new Store and the new content at the next `get`. | Vault reader |
| `tests/test_vaultkeeper.py::test_vault_that_does_not_open_fails_only_for_a_grant` | Deletes `vault.json`. Expects the error `failed` for a granted system and `not-granted` for an ungranted system. | Vault reader |
| `tests/test_vaultkeeper.py::test_invalid_request` | Sends a `get` without `system`, an unknown operation and a `get` with an unknown field. Expects the error `invalid-request` for each. | `get` |
| `tests/test_install.py::test_config_lists_the_vaults` | Parses a configuration of vaultkeeper. Expects the vault list. Expects an error for a wrong structure, a bad name, a path with a space or a colon, a name twice and an unknown key. | Configuration |
| `tests/test_install.py::test_names` | Expects the recipient name from the host name and the credential name from the vault name. | Configuration |
| `tests/test_install.py::test_dropin_binds_each_vault_and_loads_its_passphrase` | Expects `BindReadOnlyPaths=` of the vault clone, `LoadCredentialEncrypted=` of its credential, and only one other `BindReadOnlyPaths=`: the deploy root at the same path. Expects an error for a deploy root with a space, with `..` and with a relative path. | Installation |
| `tests/test_install.py::test_install_binds_only_the_deploy_root_of_the_deployer` | Reads `install.sh`. Expects one `--deploy-root`, the folder `containers` of the deployer, and no deploy root of `gustaw`. | Installation |
| `tests/test_install.py::test_install_checks_the_config_before_a_change_in_etc` | Reads `install.sh`. Expects the check of the configuration source before each command that changes `/etc` or the users. Expects the copy to a temporary file, its check and then its move. | Installation |
| `tests/test_install.py::test_auth_tool_is_found_in_the_install_folder` | Reads `install.sh`. Expects the auth tool in `maya/` of the install folder and no `/opt/maya`. Makes an install layout with `dependencies.txt` and an old copy beside it. Expects that the lookup finds the copy in the install folder. | Installation |
| `tests/test_install.py::test_enrol_makes_a_request_for_each_vault_without_a_key` | Runs the enrolment with a fake credstore for a vault with a key and a vault without a key. Expects one enrolment with the systemd-creds provider, a key file of mode `0644` and one next step. | Installation |
| `tests/test_install.py::test_units_have_the_settings_of_the_design` | Reads the unit files. Expects the settings of DESIGN section 9.2, also `ProtectHome=tmpfs`, `LimitMEMLOCK=infinity`, `MemoryMax=` of `VAULTKEEPER_MEMORY_MAX` and no bind in the unit of vaultkeeper, and `CAP_DAC_READ_SEARCH` with `ProtectHome=read-only` for hostops. Expects the socket paths, mode and group, and the tmpfiles entry of `/run/gustaw`. | Units |
| `tests/test_dependencies.py::test_the_copy_is_the_reference_code` | Compares `src/gustaw_vaultkeeper/dependencies.py` with the reference code of maya-agent-kit. Skips if maya-agent-kit is not found. | Submodule lookup |

## 2. Component tests

| Test | Description | API |
| --- | --- | --- |
| `tests/test_socket_server.py::test_request_over_socket` | Starts vaultkeeper on a socket in `.local_assets/` with a fake Docker API. Sends two requests and a line that is not JSON on one connection as a fake container peer. Expects each response on the same connection and two audit lines with the result `allowed`. | Socket server |
| `tests/test_socket_server.py::test_large_request_is_refused` | Sends a line longer than `REQUEST_SIZE_MAX` (64 KiB). Expects a refusal and a closed connection. Sends a line of exactly `REQUEST_SIZE_MAX`. Expects a response and an open connection. | Socket server |
| `tests/test_socket_server.py::test_slow_request_line_is_closed` | Sends one byte of a request line in each 0.05 s, with a line time limit of 0.3 s. Expects a timeout of the line reader in less than 2 s. | Socket server |
| `tests/test_socket_server.py::test_line_reader_keeps_the_next_line` | Sends a line and a part of the next line, then the rest. Expects the two lines. Sends a line longer than the limit. Expects the limit. | Socket server |
| `tests/test_socket_server.py::test_connections_of_one_caller_are_limited` | Opens `CALLER_CONNECTIONS_MAX` (16) connections of one caller. Expects a refusal of one more connection and a refused audit line with the caller. Closes the connections. Expects a granted response on a new connection. | Socket server |
| `tests/test_socket_server.py::test_deeply_nested_request_is_invalid` | Sends a line with 65535 nested JSON arrays. Expects the error `invalid-request`, then a response to a request on the same connection. | Socket server |

## 3. Functional tests

None. The service variant has no SRS.

## 4. Integration tests

None. The service variant has no SRS.

## 5. QAS tests

| Test | Description | QAS |
| --- | --- | --- |
| `tests/qas/test_ungranted_credential.py` | Runs vaultkeeper with a test vault and a fake container peer. Sends ungranted, unknown and other-vault systems. Expects equal `not-granted` responses without a secret, four refused audit lines, and the credential for the granted system. | QAS-001 |
| `tests/qas/test_combined_entries.py` | Runs hostops with a fake Docker API. Sends each combination of image, network and mount from different entries. Expects 0 create calls. Expects a container for the arguments of each single entry. | QAS-002 |
| `tests/qas/test_grants_tamper.py` | Adds a fake container with a writable mount of the deploy folder, of its parent and of each grants file. Sends requests to both daemons. Expects 0 allowed requests for the folder mounts. Expects that a mount of the grants file of one daemon refuses only that daemon. | QAS-003 |
| `tests/qas/test_non_compose_caller.py` | Connects as a host process, as a fake container without compose labels, as a fake container of `run-container`, as a peer with the UID 0, as a compose container of root, and as a compose container without `no-new-privileges` and `CapDrop` `ALL`. Expects 0 allowed requests of both daemons. | QAS-004 |
| `tests/qas/test_vault_update.py` | Adds a system to the test vault while vaultkeeper runs. Expects the next granted `get` to return it. | QAS-007 |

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
| `tests/test_types.py::test_mypy_strict` | Static type check of `src/`, `tests/` and `conftest.py` with mypy in strict mode. No explicit `Any`. |
