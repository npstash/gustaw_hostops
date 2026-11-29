#!/usr/bin/env bash
# Install the daemons vaultkeeper and hostops on the target host (DESIGN 7.5). Run it again for an update.
#   sudo ./install.sh --config <deployment project>/config/vaultkeeper.yaml
# It installs no OS package. If a package is missing, it stops and names the package.
# It does not commit or push in a vault clone.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPT=/opt/gustaw_vaultkeeper
MAYA_OPT="$OPT/maya"            # the auth tool of maya-agent-kit; dependencies.txt names ./maya first
ETC=/etc/gustaw_vaultkeeper
UNITS=/etc/systemd/system
DROPIN="$UNITS/gustaw-vaultkeeper.service.d/vaults.conf"
TMPFILES=/etc/tmpfiles.d/gustaw-vaultkeeper.conf
SUDOERS=/etc/sudoers.d/gustaw
USER_NAME=gustaw

die() { echo "error: $*" >&2; exit 1; }
step() { echo "== $*"; }

config=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --config) [[ $# -ge 2 ]] || die "--config needs a file"; config="$2"; shift 2 ;;
        *) echo "usage: sudo ./install.sh --config <deployment project>/config/vaultkeeper.yaml" >&2; exit 2 ;;
    esac
done
[[ -n "$config" ]] || die "give --config <deployment project>/config/vaultkeeper.yaml"
[[ -f "$config" ]] || die "$config does not exist"

# 1. Root through sudo: SUDO_USER is the deployer.
[[ $EUID -eq 0 ]] || die "run install.sh with sudo"
DEPLOYER="${SUDO_USER:-}"
[[ -n "$DEPLOYER" && "$DEPLOYER" != root ]] || die "run install.sh with sudo as the deployer, not as root"
[[ "$DEPLOYER" =~ ^[a-z_][a-z0-9_-]*$ ]] || die "the user name $DEPLOYER is not supported"
DEPLOYER_HOME="$(getent passwd "$DEPLOYER" | cut -d: -f6)"
[[ "$DEPLOYER_HOME" == /* ]] || die "the home folder of $DEPLOYER is not found"

# 2. TPM and the other host checks. No package is installed.
step "Check the host"
tpm_status=0
tpm="$(systemd-analyze has-tpm2 2>&1)" || tpm_status=$?
if [[ $tpm_status -ne 0 || "$(head -n 1 <<<"$tpm")" != "yes" ]]; then
    echo "$tpm" >&2
    die "the TPM2 support is not complete. Install the package libtss2-rc (sudo apt install libtss2-rc), then run install.sh again"
fi
command -v systemd-creds >/dev/null || die "systemd-creds is missing: install the package systemd"
command -v visudo >/dev/null || die "visudo is missing: install the package sudo"
command -v python3 >/dev/null || die "python3 is missing: install the package python3"
python3 -c 'import ensurepip' 2>/dev/null || die "the Python venv module is missing: install the package python3-venv"
command -v docker >/dev/null || die "docker is missing: install Docker Engine"

# 3. The code and its venv in the root-owned folder /opt/gustaw_vaultkeeper, the auth tool in $OPT/maya.
#    Nothing goes into /etc before the check of the configuration.
step "Copy the code to $OPT"
MAYA_SRC="$(python3 "$HERE/src/gustaw_vaultkeeper/dependencies.py" maya-agent-kit "$HERE")" \
    || die "maya-agent-kit is not found: run setup.sh of the workspace"
[[ -f "$MAYA_SRC/tools/auth/src/credstore.py" ]] || die "credstore is not found in $MAYA_SRC/tools/auth/src"
install -d -m 0755 -o root -g root "$OPT" "$MAYA_OPT" "$MAYA_OPT/tools" "$MAYA_OPT/tools/auth"
rm -rf "$OPT/src" "$MAYA_OPT/tools/auth/src"
tar -C "$HERE" --exclude='__pycache__' -cf - src requirements.txt dependencies.txt | tar -C "$OPT" --no-same-owner -xf -
tar -C "$MAYA_SRC/tools/auth" --exclude='__pycache__' -cf - src | tar -C "$MAYA_OPT/tools/auth" --no-same-owner -xf -
if ! cmp -s "$OPT/requirements.txt" "$OPT/.venv/requirements.txt" 2>/dev/null; then
    [[ -x "$OPT/.venv/bin/python" ]] || python3 -m venv "$OPT/.venv"
    "$OPT/.venv/bin/python" -m pip install --quiet --no-cache-dir -r "$OPT/requirements.txt"
    cp "$OPT/requirements.txt" "$OPT/.venv/requirements.txt"
fi
chown -R root:root "$OPT"
chmod -R u+rwX,go+rX,go-w "$OPT"
PY="$OPT/.venv/bin/python"
HELPER=("$PY" "$OPT/src/main.py" install-helper)

step "Check the configuration $config"
"${HELPER[@]}" check-config --config "$config" || die "the configuration $config is not valid"

# 4. The system user gustaw and its group.
step "Make the user $USER_NAME"
getent group "$USER_NAME" >/dev/null || groupadd --system "$USER_NAME"
if ! id -u "$USER_NAME" >/dev/null 2>&1; then
    useradd --system --gid "$USER_NAME" --create-home --shell /bin/bash "$USER_NAME"
fi
GUSTAW_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"
[[ -d "$GUSTAW_HOME" ]] || install -d -m 0750 -o "$USER_NAME" -g "$USER_NAME" "$GUSTAW_HOME"
chmod 0750 "$GUSTAW_HOME"
usermod --lock "$USER_NAME"
for group in docker sudo admin; do
    if id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx "$group"; then
        die "the user $USER_NAME is in the group $group: remove it (sudo gpasswd -d $USER_NAME $group), then run install.sh again"
    fi
done
id -nG "$DEPLOYER" | tr ' ' '\n' | grep -qx "$USER_NAME" || usermod --append --groups "$USER_NAME" "$DEPLOYER"
sudoers_tmp="$(mktemp /etc/sudoers.d/.gustaw.XXXXXX)"
printf '# Written by install.sh of gustaw_vaultkeeper: the deployer runs commands as %s.\n%s ALL=(%s) NOPASSWD: ALL\n' \
    "$USER_NAME" "$DEPLOYER" "$USER_NAME" >"$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
if ! visudo -cf "$sudoers_tmp" >/dev/null; then
    rm -f "$sudoers_tmp"
    die "the sudoers drop-in is not valid"
fi
mv -f "$sudoers_tmp" "$SUDOERS"

# 5. The configuration and the drop-in of the vaults.
step "Write the configuration"
install -d -m 0755 -o root -g root "$ETC"
install -m 0644 -o root -g root "$config" "$ETC/vaultkeeper.yaml.tmp"
if ! "${HELPER[@]}" check-config --config "$ETC/vaultkeeper.yaml.tmp"; then   # the source can change after the check
    rm -f "$ETC/vaultkeeper.yaml.tmp"
    die "the configuration $config is not valid"
fi
mv -f "$ETC/vaultkeeper.yaml.tmp" "$ETC/vaultkeeper.yaml"
install -d -m 0755 -o root -g root "$(dirname "$DROPIN")"
# Only <deployer home>/containers: the user gustaw never deploys (DESIGN 9.2).
"${HELPER[@]}" dropin --config "$ETC/vaultkeeper.yaml" --deploy-root "$DEPLOYER_HOME/containers" >"$DROPIN.tmp"
chmod 0644 "$DROPIN.tmp"
mv -f "$DROPIN.tmp" "$DROPIN"

# 6. The units and the folder /run/gustaw.
step "Install the units"
for unit in gustaw-vaultkeeper.service gustaw-vaultkeeper.socket gustaw-hostops.service gustaw-hostops.socket; do
    install -m 0644 -o root -g root "$HERE/systemd/$unit" "$UNITS/$unit"
done
install -m 0644 -o root -g root "$HERE/systemd/gustaw-vaultkeeper.tmpfiles.conf" "$TMPFILES"
systemd-tmpfiles --create "$TMPFILES"
systemctl daemon-reload

# 7. A key of vaultkeeper in each vault that has none, through the enrol command of the vault tool. It writes
#    /etc/credstore.encrypted/credstore.<recipient>.cred before the start of the units. No commit, no push.
step "Enrol vaultkeeper in the vaults"
"${HELPER[@]}" enrol --config "$ETC/vaultkeeper.yaml"

# 8. Start or restart the units.
step "Start the units"
systemctl enable gustaw-vaultkeeper.socket gustaw-hostops.socket gustaw-vaultkeeper.service gustaw-hostops.service
systemctl restart gustaw-vaultkeeper.socket gustaw-hostops.socket
systemctl restart gustaw-vaultkeeper.service gustaw-hostops.service
systemctl --no-pager --lines=5 status gustaw-vaultkeeper.service gustaw-hostops.service || true

cat <<EOF
Done. Next steps for the deployer:
  - For each vault request above: commit and push the files in the vault clone, then approve the
    enrolment in another clone with the credentials skill. Then pull the vault clone on this host.
  - Log out and log in again: $DEPLOYER is in the group $USER_NAME now.
  - Add an SSH key for $USER_NAME by hand, if necessary: see README.md, section "SSH key for gustaw".
EOF
