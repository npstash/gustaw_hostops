#!/usr/bin/env bash
# Build the apt package gustaw-hostops. It needs no root: dpkg-deb gives each file the owner root:root.
#   packaging/build-deb.sh [OUT_DIR]    write OUT_DIR/gustaw-hostops_<VERSION>_all.deb; default OUT_DIR: dist/
# The staging tree is in .local_assets/deb/.
set -euo pipefail

PACKAGE=gustaw-hostops
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out_dir="${1:-$dir/dist}"

die() { echo "error: $*" >&2; exit 1; }

command -v dpkg-deb >/dev/null || die "dpkg-deb is not found: install the package dpkg"
version="$(tr -d '[:space:]' < "$dir/packaging/VERSION")"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "packaging/VERSION is not X.Y.Z: '$version'"

# Files get mode 0644 and folders 0755, independent of the modes in the work tree.
umask 022
stage="$dir/.local_assets/deb/${PACKAGE}_${version}_all"
rm -rf "$stage"
opt="$stage/opt/$PACKAGE"
doc="$stage/usr/share/doc/$PACKAGE"
install -d -m 0755 "$stage/DEBIAN" "$opt/src" "$opt/packaging" "$doc" \
    "$stage/usr/lib/systemd/system" "$stage/usr/lib/tmpfiles.d"

# The daemon: main.py and the package gustaw_hostops. The client package is not part of the daemon.
install -m 0644 "$dir/src/main.py" "$opt/src/main.py"
(cd "$dir/src" && find gustaw_hostops -name '*.py' -not -path '*/__pycache__/*' -print0) |
    while IFS= read -r -d '' file; do
        install -D -m 0644 "$dir/src/$file" "$opt/src/$file"
    done
install -m 0644 "$dir/requirements.txt" "$opt/requirements.txt"
install -m 0755 "$dir/packaging/create-user.sh" "$opt/packaging/create-user.sh"

install -m 0644 "$dir/systemd/gustaw-hostops.service" "$dir/systemd/gustaw-hostops.socket" \
    "$stage/usr/lib/systemd/system/"
install -m 0644 "$dir/systemd/gustaw-hostops.tmpfiles.conf" "$stage/usr/lib/tmpfiles.d/$PACKAGE.conf"
install -m 0644 "$dir/config/hostops.example.yaml" "$doc/hostops.example.yaml"
install -m 0644 "$dir/LICENSE" "$doc/copyright"

for script in postinst prerm postrm; do
    install -m 0755 "$dir/packaging/$script" "$stage/DEBIAN/$script"
done
size="$(du -sk --exclude=DEBIAN "$stage" | cut -f1)"
sed -e "s/@VERSION@/$version/" -e "s/@INSTALLED_SIZE@/$size/" "$dir/packaging/control.in" > "$stage/DEBIAN/control"
chmod 0644 "$stage/DEBIAN/control"

mkdir -p "$out_dir"
deb="$out_dir/${PACKAGE}_${version}_all.deb"
dpkg-deb --root-owner-group --build "$stage" "$deb" >/dev/null
echo "$deb"
