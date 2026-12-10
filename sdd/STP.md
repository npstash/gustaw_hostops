# Software Test Plan (STP) — gustaw_hostops

The automatic tests use the fakes of `tests/fakes.py`: a Docker Engine in memory, a runner for `systemd-run` and
an audit sink. A component test runs the methods of `hostops` in a real `peercred-rpc` server on a Unix socket in
`.local_assets/`. The server has a test caller with the deploy folder of the test. It reads and checks the grants
files and the host paths as in production. The test gives the container mounts of the host to the test caller at
the start of the server.

A test with the marks `target` and `target_safe_parents` needs a test folder whose parents pass the parent check
of the path guard. `conftest.py` skips it in a clone below an unsafe parent, e.g. a folder of mode `0777`.

## 1. Unit tests

| Test | Description | API |
| --- | --- | --- |
| `tests/test_run_container.py::test_entries_never_combine` | Checks a request with the image of entry 1 and a mount of entry 2, then the image of entry 2 with the network of entry 1. Expects a refusal for each. Expects entry 1 for a request that entry 1 covers. | `containers.run` |
| `tests/test_run_container.py::test_power_arguments_are_checked` | Checks requests with another repository, a repository with the same start, a source not in the entry, `rw` under an `ro` entry, a sub-folder of a source, another network and a timeout above `max_timeout_s`. Expects a refusal for each. | `containers.run` |
| `tests/test_run_container.py::test_root_is_refused` | Checks the users `0:0`, `1000:0` and a user of another entry. Expects a refusal for each. Expects the user of the entry when the request gives it. Expects invalid parameters for a user without GID. Expects an invalid grant entry with the user `0:0`. | `containers.run` |
| `tests/test_run_container.py::test_any_tag_of_repository_is_allowed` | Checks a tag, a digest, a tag with a digest and no tag of the granted repository. Expects the entry for each. Expects invalid parameters for a short digest. | `containers.run` |
| `tests/test_run_container.py::test_sources_in_run_are_refused` | Checks the sources `/run`, `/run/x`, `/var/run`, `/var/run/docker.sock` and a link to `/run` on a fake file system. Expects a refusal "is in /run" for each. | `containers.run` |
| `tests/test_run_container.py::test_link_to_run_is_refused` | Makes a real symbolic link to `/run`. Expects a refusal of the source check with the real `realpath`. | `containers.run` |
| `tests/test_run_container.py::test_root_is_allowed_with_a_separate_run` | Gives `/` and `/run` different device IDs and sockets in `/run`. Expects `root_bind_unsafe` false and no refusal of the source `/`. | `containers.run` |
| `tests/test_run_container.py::test_root_is_refused_when_unsafe` | Gives `/` and `/run` the same device ID, then a Docker socket outside `/run`. Expects `root_bind_unsafe` true, a warning on stderr, a refusal of the source `/` and no refusal of another source. | `containers.run` |
| `tests/test_run_container.py::test_sdk_calls_remove_volumes_add_no_proxy_and_attach_without_logs` | Calls the Docker SDK implementation with a recording API object. Expects `use_config_proxy=False` at the creation, `force` and `v` at the removal, and `logs=False` at the attach. | Container runner |
| `tests/test_operations.py::test_upgrade_script_runs_update_before_the_upgrade` | Runs the command of the job with a fake `apt-get`. Expects the update with the lock option, then the upgrade with the options and the packages. With a failed update, expects its exit code and no upgrade. | `packages.upgrade` |
| `tests/test_operations.py::test_compose_up_never_starts_dependencies` | Makes the compose commands without services, with one and with two services. Expects `pull` with the services and `up --detach --no-deps` with the services. | `compose.update_services` |
| `tests/test_operations.py::test_interpolation_of_env_file_paths` | Replaces the variables `${A}`, `$A`, `:-`, `-`, `:?` and `:+`. Expects the results of docker compose. Reads a `.env` with a comment, `export`, quotes and a line that is not valid. Expects the variables. | `compose.update_services` |
| `tests/test_units.py::test_config_needs_only_the_deploy_root` | Reads a configuration with only `deploy_root`. Expects the server name `hostops`, the socket of the socket unit, the default grants folder pattern, the default limits and exports folder, and the refused label `gustaw.hostops.caller`. | Configuration, RPC server |
| `tests/test_units.py::test_config_gives_the_socket_and_the_limits` | Reads a configuration with a socket, an exports folder and two limits. Expects these values and the defaults for the other limits. | Configuration |
| `tests/test_units.py::test_invalid_config_is_refused` | Reads configurations without a deploy root, with a relative or not normalized deploy root, an unknown key, a limit of 0, an unknown limit, a boolean limit, an unknown pattern field, a list and a YAML error. Expects a configuration error for each. | Configuration |
| `tests/test_units.py::test_config_example_is_valid` | Reads `config/hostops.example.yaml`. Expects a valid configuration with the socket of the socket unit. | Configuration |
| `tests/test_units.py::test_methods_are_the_methods_of_the_protocol` | Compares the method names of `hostops` with the method names of `hostops.openrpc.json`. Expects the same names. | Methods |
| `tests/test_units.py::test_units_have_the_settings_of_the_design` | Reads the unit files. Expects the settings of DESIGN section 9.2, the start command with the configuration file, the socket path, mode and group, and the tmpfiles line of `/run/gustaw`. | Units |
| `tests/test_units.py::test_shell_scripts_have_lf_line_endings` | Reads `run.sh`, `packaging/create-user.sh` and `.gitattributes`. Expects no CR LF and the line `* text=auto eol=lf`. | Repository |
| `tests/test_create_user.py::test_user_and_group_are_made_once` | Runs the script with fakes of `getent`, `groupadd`, `useradd`, `usermod`, `id` and `install`. Expects the system group, the system user with a home folder, the locked password and the home mode `0750`. Runs it again. Expects no new group and no new user. | Packaging |
| `tests/test_create_user.py::test_missing_home_is_made` | Gives an existing user without a home folder. Expects `install -d -m 0750` with the owner `gustaw` and the mode `0750`. | Packaging |
| `tests/test_create_user.py::test_privileged_group_stops_the_script` | Puts the user into the group `docker`, `sudo` or `admin`. Expects the exit code 1 and the group in the error. Expects no error for other groups. | Packaging |
| `tests/test_client.py::test_unreachable_socket_and_time_limit` | Calls a missing socket, then a socket that never answers, with a short time limit. Expects a transport error for each. | Client |
| `tests/test_client.py::test_damaged_line_of_the_daemon` | Gives the client a response with an object in place of the list of `containers.list`. Expects a protocol error. | Client |
| `tests/test_client.py::test_async_unreachable_socket` | Calls a missing socket with the asyncio client. Expects a transport error. | Client |
| `tests/test_client.py::test_client_imports_only_the_standard_library` | Reads the imports of each module of `gustaw_hostops_client`. Expects only standard modules and the package itself: no daemon code and no `peercred-rpc`. | Client |

## 2. Component tests

| Test | Description | API |
| --- | --- | --- |
| `tests/test_operations.py::test_list_methods_remove_env` | Calls `containers.list` and `images.list` with fake objects that have `Env`. Expects no `Env` and no env value. Expects one container. Expects `-32001` without the grant. | `containers.list`, `images.list` |
| `tests/test_operations.py::test_read_file_needs_pair` | Reads a granted (container, path) pair. Expects the base64 content. Expects `-32001` for another path and for another container. Expects `-32602` for a path that is not normalized or not absolute. | `containers.read_file` |
| `tests/test_operations.py::test_container_name_is_not_an_id_prefix` | Grants a name that is a prefix of the ID of a container. Expects `-32002` with "does not exist" in the audit line, and no restart. | `containers.control` |
| `tests/test_operations.py::test_control_container` | Restarts a granted container. Expects an empty result and a restart call. Expects `-32602` for the action `remove` and for an unknown parameter. Expects `-32001` for a container that no entry gives. | `containers.control` |
| `tests/test_operations.py::test_watch_takes_exactly_one_container` | Sends `containers.watch` with two containers and with none. Expects `-32602`. Expects `-32001` for a container that no entry gives. | `containers.watch` |
| `tests/test_operations.py::test_watch_fails_when_the_docker_events_stop` | Watches a granted container. Expects a notification `stream.data` with the stream `event`. Stops the fake Docker events. Expects `-32002`, then the end of the connection, and the audit result `allowed`. | `containers.watch` |
| `tests/test_operations.py::test_exec_events_have_no_command_line` | Watches a container with an `exec_start` event that has a token in its command line, an event of another container, an `exec_die` event and a `start` event. Expects three notifications without the token, `exec_start` without the command, only the kept attributes, no event of the other container, and the other events as they are. Closes the connection. Expects that the daemon closes the Docker events stream. | `containers.watch` |
| `tests/test_operations.py::test_deploy_script_owner_checks` | Runs `deploy.sh` of a granted folder. Expects the result of the fake job and a `systemd-run` command with the working folder and the script. Makes the script writable by others, the folder writable by others and the script not executable. Expects `-32001` and the reason in the audit line for each. Expects `-32001` for a folder that no entry gives, and `-32602` for a path that is not normalized. Expects one job only. Marks: `target`, `target_safe_parents`. | `deploy.run_script` |
| `tests/test_operations.py::test_deploy_script_writable_mount_is_refused` | Starts the server with a writable mount of the folder, of its parent and of `deploy.sh`. Expects `-32001` with "writable mount" and no job for each. Expects a result with a read-only mount of the folder. Marks: `target`, `target_safe_parents`. | `deploy.run_script` |
| `tests/test_operations.py::test_deploy_script_parents_are_checked` | Makes a parent folder of the deploy folder writable by others. Expects `-32001` with "parent" in the audit line and no job. Restores the mode. Expects a result. Marks: `target`, `target_safe_parents`. | `deploy.run_script` |
| `tests/test_operations.py::test_package_names_are_checked` | Sends `packages.upgrade` with an option, shell text, a space, a command substitution, an upper-case name, a one-letter name, an empty list and a text. Expects `-32602` and no job for each. | `packages.upgrade` |
| `tests/test_operations.py::test_valid_package_names_are_upgraded` | Upgrades three valid names. Expects the result with `reboot_required` false, one job, the environment, the update and upgrade script, the apt options and the package names as arguments. | `packages.upgrade` |
| `tests/test_operations.py::test_package_jobs_wait_for_the_lock_and_skip_needrestart` | Runs each apt method. Expects the `needrestart` variables, `DEBIAN_FRONTEND` and the lock option. | `packages.upgrade`, `packages.autoremove` |
| `tests/test_operations.py::test_package_jobs_report_the_reboot_marker` | Runs each apt method without and with the reboot marker file. Expects `reboot_required` false, then true, also in the audit line. | `packages.upgrade`, `packages.autoremove` |
| `tests/test_operations.py::test_autoremove_packages` | Runs `packages.autoremove` with the exit code 100. Expects that code in the result, the unit name and the apt command. Expects `-32602` for a parameter. Expects `-32001` without the grant. | `packages.autoremove` |
| `tests/test_operations.py::test_update_compose_services` | Updates a project with the grant `*`. Expects the pull and the up commands with the project, the folder, the file and the service. Expects `-32602` for an option as service and for a project name with an upper-case letter. Starts the server with a writable mount of the project folder, then of the compose file. Expects `-32001` with "writable mount". Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_update_compose_services_needs_the_project_or_any` | Grants one project. Expects a result for it and `-32001` for another project. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_compose_up_runs_only_after_a_successful_pull` | Runs the update with a pull exit code of 0, then 1. Expects two jobs, then one job with the exit code of the pull. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_compose_labels_of_a_run_container_are_ignored` | Adds a container with the label `gustaw.hostops.caller` and the compose labels of a project in another folder. Expects `-32002` "no containers" for that project. Adds a real project with the same name. Expects the commands of the real project only. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_update_compose_services_checks_the_env_files` | Makes `.env`, an env file in another folder and an env file in the project writable by others. Expects `-32001` for each. Replaces `.env` with a link, then makes the folder of an env file writable by others. Expects `-32001` with the reason. Starts the server with writable mounts of the env file and of its folder. Expects `-32001`. Deletes the optional env file, then its folder. Expects a result each time. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_compose_files_that_hostops_cannot_check_are_refused` | Gives compose files with an `env_file` variable that is not set, a `:?` variable that is missing, a literal `$`, a nested variable, `include`, `extends` of another file, and a list as document. Expects `-32001` and no job for each. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_parents_of_a_missing_env_file_are_checked` | Gives an env file path below a missing folder, in a folder that others can write. Expects `-32001` with the write access in the audit line. Marks: `target`, `target_safe_parents`. | `compose.update_services` |
| `tests/test_operations.py::test_audit_line_of_a_refusal` | Sends a refused `containers.control`. Expects the audit line with the result `refused`, the method, the daemon, the container and the caller. | Methods, RPC server |
| `tests/test_operations.py::test_invalid_grant_entry_refuses_each_request` | Writes a grants file with an entry with an unknown field, then a grants file with an old operation name. Expects `-32001` for a granted flag method each time. | Methods, RPC server |
| `tests/test_run_container.py::test_fixed_constraints_are_applied` | Runs a container with env, tmpfs, args, a host mount and an image mount. Expects two notifications and the exit code. Expects each fixed constraint in the create body: read-only rootfs, no capabilities, `no-new-privileges`, no privileged mode, no devices, no host namespaces, the network, the memory, process and CPU limits, the log driver `none`, non-recursive read-only binds, a deleted tar file of the image, no entrypoint, only the caller label, the args and the env. Expects the removal of the container and no env value in the audit lines. Expects `-32602` for `entrypoint`, `privileged` and `labels`, and `-32001` for the network `host`, a network `container:`, and a source in `/run`. | `containers.run` |
| `tests/test_run_container.py::test_default_user_is_caller_uid` | Runs a container without a user. Expects the UID and the GID of the caller. | `containers.run` |
| `tests/test_run_container.py::test_concurrent_limit` | Starts `RUN_CONCURRENT_MAX` (1) blocked runs, then one more. Expects `-32001` with "RUN_CONCURRENT_MAX" and no create call. Ends the runs. Expects a new run. | `containers.run` |
| `tests/test_run_container.py::test_docker_counts_the_containers_of_a_caller` | Adds a stopped container of the caller and a running container of another caller. Expects a run. Starts the container of the caller, as of a former hostops. Expects `-32001` and no create call. | `containers.run` |
| `tests/test_run_container.py::test_two_starts_of_one_caller_at_the_same_moment` | Blocks the first run in the create call, then starts a second run. Expects `-32001` for the second and one create call. | `containers.run` |
| `tests/test_run_container.py::test_writable_mount_of_a_source_is_refused` | Starts the server with a mount of a parent of the source, of the source, a read-only mount, a mount of a sub-folder and of a sibling. Expects `-32001` for the writable parent and source, and a run for the others. | `containers.run` |
| `tests/test_run_container.py::test_source_that_others_can_write_is_refused` | Grants a source folder of mode `0777`. Expects `-32001` with the write access in the audit line. Sets the mode `0755`. Expects a run. | `containers.run` |
| `tests/test_run_container.py::test_image_mount_needs_no_mount_check` | Starts the server with a writable mount of the exports folder. Runs a container with an image mount. Expects a run. | `containers.run` |
| `tests/test_run_container.py::test_missing_image_is_pulled` | Runs a missing image that the fake can pull. Expects a pull and a run. Runs an image that the pull does not give. Expects `-32002` and no run. | `containers.run` |
| `tests/test_run_container.py::test_timeout_kills_the_container` | Runs a blocked container with a timer that ends at once. Expects the timer with `timeout_s` and a kill. | `containers.run` |
| `tests/test_run_container.py::test_close_of_the_client_kills_the_container` | Reads the first notification of a blocked run, then closes the connection. Expects a kill, the removal and the audit result `allowed`. | `containers.run` |
| `tests/test_run_container.py::test_source_check_follows_the_grant_check` | Runs a granted source `/run`, then a source `/run/x` that no entry gives. Expects `-32001` for each, the reasons in this order and no create call. | `containers.run` |
| `tests/test_run_container.py::test_root_is_allowed_by_the_method` | Runs a granted source `/`. Expects a non-recursive bind of `/`. | `containers.run` |
| `tests/test_run_container.py::test_each_image_is_exported_once` | Gives three image mounts with two prefixes and the full ID of one image. Expects one export and one tar file for the three mounts. | `containers.run` |
| `tests/test_client.py::test_request_methods` | Calls each request method of the blocking client that the grants allow. Expects the containers without `Env`, the images, the control, the file content and the apt results. | Client |
| `tests/test_client.py::test_errors_of_the_daemon` | Calls refused methods, a granted file that does not exist and a path that is not absolute. Expects `NotGrantedError` with the code and the method, `FailedError` and `InvalidParamsError`. | Client |
| `tests/test_client.py::test_run_streams_the_output_then_the_exit_code` | Runs a container through the stream, through the collected output, and with only `exit_code()`. Expects the parts in order, the exit code, the args and env of the container. Expects `NotGrantedError` for another image and `InvalidParamsError` for a user without GID. | Client |
| `tests/test_client.py::test_close_of_a_run_stops_the_container` | Reads the first part of a blocked run, then closes the stream. Expects a kill and the removal. | Client |
| `tests/test_client.py::test_watch_gives_the_events_until_the_close` | Reads two events, then closes the stream. Expects the actions and the close of the Docker events stream. Expects `NotGrantedError` for a container that no entry gives. | Client |
| `tests/test_client.py::test_watch_fails_when_the_docker_events_stop` | Reads one event, then stops the fake Docker events. Expects `FailedError` at the next event. | Client |
| `tests/test_client.py::test_async_client` | Calls each method of the asyncio client, the stream of a run and the watch with a break after two events. Expects the results of the blocking client, and the errors for a refused and an invalid request. | Client |
| `tests/test_client.py::test_async_watch_ends_on_cancel` | Cancels a task that watches a container. Expects the cancellation and the close of the Docker events stream. | Client |
| `tests/test_client_contract.py::test_lists_have_no_env` | Runs with the real client and with the fake. Expects the container and the image without `Env`. | Client, fake |
| `tests/test_client_contract.py::test_control` | Runs with the real client and with the fake. Expects a control, `FailedError` for a granted container that does not exist, and `InvalidParamsError` for a wrong action and a wrong name. | Client, fake |
| `tests/test_client_contract.py::test_read_file` | Runs with the real client and with the fake. Expects the content, `FailedError` for a missing file and `InvalidParamsError` for a path that is not normalized. | Client, fake |
| `tests/test_client_contract.py::test_run` | Runs with the real client and with the fake. Expects the collected output and the exit code, the stream parts, and `InvalidParamsError` for a user that is not `<uid>:<gid>`. | Client, fake |
| `tests/test_client_contract.py::test_watch` | Runs with the real client and with the fake. Expects the two events in order. | Client, fake |
| `tests/test_client_contract.py::test_jobs` | Runs with the real client and with the fake. Expects the apt result, `InvalidParamsError` for an empty package list, and `NotGrantedError` for the methods without a grant. | Client, fake |
| `tests/test_client_contract.py::test_async` | Runs the asyncio client and the asyncio fake. Expects the same list, file, run, event, error and job results. | Client, fake |

## 3. Functional tests

None. The project has no SRS.

## 4. Integration tests

None. The project has no SRS.

## 5. QAS tests

| Test | Description | QAS |
| --- | --- | --- |
| `tests/qas/test_combined_entries.py::test_no_container_for_arguments_of_different_entries` | Runs hostops with a fake Docker API and calls it through the client. Sends each combination of image, network and mount from different entries. Expects `NotGrantedError` and 0 create calls. Expects a container for the arguments of each single entry. | QAS-001 |

## 6. Manual tests

| Test | Description | Requirement or QAS |
| --- | --- | --- |
| M-01 | Preconditions: target host with the units installed; a test container of a compose project with `/run/gustaw` mounted read-only and the grant `containers.list: {}`. 1. Run `docker exec` in the test container to send `containers.list` through the read-only mount. Expected: the container list. 2. Send the same request from a host shell as `gustaw`. Expected: `-32001`. 3. Send the request from a container that `hostops` created. Expected: `-32001`. | QAS-003 |
| M-02 | Preconditions: target host with the units installed; a test container of a compose project with `/run/gustaw` mounted read-only and the grants `packages.upgrade: {}` and `packages.autoremove: {}`. 1. Send `packages.upgrade` with one installed package. Expected: the journal of the transient unit shows `apt-get update`, then the upgrade; the result has `exit_code` 0 and `reboot_required`. 2. Compare `reboot_required` with `test -e /run/reboot-required` on the host. Expected: the same value. 3. Send `packages.autoremove`. Expected: `exit_code` 0, and `apt-get autoremove --dry-run` on the host lists no package. | n/a |
| M-03 | Preconditions: the scanner can scan the host root as `gustaw` through `containers.run`. 1. Scan the host root one time as `gustaw`. 2. Scan it one time as root, with the same hidden paths. 3. Compare the package lists. Expected: the lists differ only by packages in folders that only root can read. | n/a |

## 7. Other tests

| Test | Description |
| --- | --- |
| `tests/test_types.py::test_mypy_strict` | Static type check of `src/`, `tests/` and `conftest.py` with mypy in strict mode. `disallow_any_explicit` refuses each explicit `Any`. |
