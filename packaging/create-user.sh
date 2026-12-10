#!/usr/bin/env bash
# Make the system user gustaw and its group, if they do not exist. The postinst of the apt package runs it as root.
#   create-user.sh
# The user has a home folder of mode 0750 and a locked password. The script stops with an error if the user is
# in the group docker, sudo or admin. Run it again: it changes nothing that is correct.
set -euo pipefail

USER_NAME=gustaw

die() { echo "error: $*" >&2; exit 1; }

getent group "$USER_NAME" >/dev/null || groupadd --system "$USER_NAME"
if ! id -u "$USER_NAME" >/dev/null 2>&1; then
    useradd --system --gid "$USER_NAME" --create-home --shell /bin/bash "$USER_NAME"
fi
home="$(getent passwd "$USER_NAME" | cut -d: -f6)"
[[ "$home" == /* ]] || die "the home folder of $USER_NAME is not found"
[[ -d "$home" ]] || install -d -m 0750 -o "$USER_NAME" -g "$USER_NAME" "$home"
chmod 0750 "$home"
usermod --lock "$USER_NAME"
for group in docker sudo admin; do
    if id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx "$group"; then
        die "the user $USER_NAME is in the group $group: remove it (gpasswd -d $USER_NAME $group), then run the script again"
    fi
done
