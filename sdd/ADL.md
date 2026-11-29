# Architecture Decision Log (ADL)

The log of the decisions that change the design. Write one line for each decision. The AI agent adds the lines.

## Log

- 20261124-01 Nestor d58fa602720b Build one project with two host daemons, vaultkeeper and hostops
- 20261124-02 Nestor d58fa602720b Run each daemon as a host systemd unit, not as a container
- 20261124-03 Nestor d58fa602720b Serve only the gustaw services agent_broker, claude_server and security_scanner
- 20261124-04 Nestor 53d83b28ab0c Implement the daemons in Python and reuse credstore for the vault access
- 20261124-05 Nestor c73cb944d8c5 Protect against compromised service containers and trust the deployer as root-equivalent
- 20261125-01 Nestor c73cb944d8c5 Run the gustaw service containers as the system user gustaw
- 20261125-02 Nestor c73cb944d8c5 Identify a caller by the compose labels of its container and require a read-only rootfs
- 20261125-03 Nestor c73cb944d8c5 Keep the approval of host changes in the client, not in hostops
- 20261125-04 Nestor c73cb944d8c5 Give container events through the hostops operation watch-containers
- 20261125-05 Nestor c73cb944d8c5 Give hostops no operation that runs a command in an existing container
- 20261125-06 Nestor c73cb944d8c5 Harden hostops with systemd and run its slow operations in transient units
- 20261125-07 Nestor c73cb944d8c5 Start deploy.sh as root and let it run again as the owner of the deploy folder
- 20261125-08 Nestor c73cb944d8c5 Limit only the power arguments of a request and require that one single grant entry covers them
- 20261125-09 Nestor c73cb944d8c5 Read the grants from grants files in the deploy folder of the caller, with an override file from the deployment project
- 20261125-10 Nestor c73cb944d8c5 Never run a container as root through hostops
- 20261126-01 Nestor c73cb944d8c5 Apply fixed constraints to each container of run-container, also no host network
- 20261126-02 Nestor c73cb944d8c5 Grant run-container images by repository and pull a missing image
- 20261126-03 Nestor c73cb944d8c5 Use one socket for each daemon in /run/gustaw with the group gustaw
- 20261126-04 Nestor c73cb944d8c5 Read the vault clones of the deployer through read-only bind mounts
- 20261126-05 Nestor c73cb944d8c5 Extend the credstore Store with optional parameters instead of a second implementation
- 20261126-06 Nestor c73cb944d8c5 Grant credentials for each pair of vault and system
- 20261126-07 Nestor c73cb944d8c5 Read the vaultkeeper grants from separate grants files with the system names only in the override file
- 20261126-08 Nestor c73cb944d8c5 Give the clients a vaultkeeper provider in secrets_proxy
- 20261126-09 Nestor c73cb944d8c5 Write one journald audit line for each request with the entry ID and without the system name
- 20261126-10 Nestor c73cb944d8c5 Give only a get operation, hold the master keys in protected memory and reload vault.json on change
- 20261126-11 Nestor c73cb944d8c5 Encrypt the key passphrases with systemd-creds host+tpm2 without a PCR binding
- 20261126-12 Nestor c73cb944d8c5 Seal the key passphrase, not the key, and read it through a systemd-creds provider of credstore
- 20261126-13 Nestor c73cb944d8c5 Run vaultkeeper as root without capabilities and read Docker directly
- 20261126-14 Nestor c73cb944d8c5 Use the deploy folder and the compose service as the identity of a caller
- 20261126-15 Nestor c73cb944d8c5 Refuse each caller that is not in a container
- 20261126-16 Nestor c73cb944d8c5 Install the code into a root-owned folder with install.sh
- 20261126-17 Nestor c73cb944d8c5 Give vaultkeeper a separate key and passphrase in each vault
- 20261126-18 Nestor c73cb944d8c5 Migrate one service at a time and unenrol its old clone key after the switch
- 20261126-19 Nestor c73cb944d8c5 Mount the folder /run/gustaw read-only into the client containers
- 20261126-20 Nestor c73cb944d8c5 Make the daemon sockets with systemd socket units and answer with JSON lines that give the same error for each refusal
- 20261126-21 Nestor c73cb944d8c5 Refuse run-container mount sources that contain the Docker socket, the containerd socket or /run/gustaw
- 20261126-22 Nestor c73cb944d8c5 Name the systemd credential of a vaultkeeper key in its credstore provider line
- 20261126-23 Nestor c73cb944d8c5 Give only vaultkeeper a configuration file and keep the hostops limits as constants in its code
- 20261127-01 Nestor b8f05caf7b31 Show vaultkeeper only the deploy root of the deployer under /home, at its real path, with ProtectHome=tmpfs
- 20261127-02 Nestor b8f05caf7b31 Refuse a run-container mount source that a container can write directly or through a parent folder
- 20261127-03 Nestor b8f05caf7b31 Refuse a caller that runs with UID 0 or GID 0, or that has neither no-new-privileges nor CapDrop ALL
- 20261127-04 Nestor b8f05caf7b31 Limit the CPUs of run-container containers and give them no Docker log
- 20261127-05 Nestor b8f05caf7b31 Count the running containers of a caller through their hostops labels in Docker
- 20261128-01 Nestor 5c6c04429168 Return reboot_required from upgrade-packages: true if /run/reboot-required exists on the host after the upgrade
- 20261128-02 Nestor 5c6c04429168 Run apt-get update before apt-get install --only-upgrade in the same transient unit of upgrade-packages
- 20261128-03 Nestor 5c6c04429168 Add the hostops operation autoremove-packages: apt-get autoremove --purge -y as a transient unit, without arguments, with a grant that only allows it, and with the exit code, the output tail and reboot_required as result
- 20261128-04 Nestor 5c6c04429168 Refuse a run-container bind mount source whose real path is /run or in /run, after the grant check; refuse the source / if /run is not a separate mount or a Docker or containerd socket is not in /run at the start of hostops
- 20261128-05 Nestor 5c6c04429168 Run upgrade-packages and autoremove-packages with DPkg::Lock::Timeout=900, NEEDRESTART_MODE=l and NEEDRESTART_SUSPEND=1
- 20261128-06 Nestor 5c6c04429168 Run docker compose up of update-compose-services always with --detach --no-deps
- 20261128-07 Opus-5.5 5c6c04429168 Give apt-get update of upgrade-packages the option DPkg::Lock::Timeout too
- 20261129-01 Nestor a28e814c49ce The recipient of vaultkeeper is vaultkeeper-<short host name> in each vault, and one systemd credential credstore.<recipient> holds its key passphrase for each vault
- 20261129-02 Nestor a28e814c49ce install.sh enrols vaultkeeper with the enrol command of the vault tool, run in-process with --provider systemd-creds, then sets mode 0644 on the key file and gives the new files to the owner of the vault clone
- 20261129-03 Nestor a28e814c49ce The drop-in has exactly one LoadCredentialEncrypted=credstore.<recipient>:/etc/credstore.encrypted/credstore.<recipient>.cred
