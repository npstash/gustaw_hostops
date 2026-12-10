#!/usr/bin/env bash
# Launcher. Makes or updates the runtime in .venv/.
#   run.sh test [pytest args]   install the test dependencies and run the tests
#   run.sh [args]               run the daemon: src/main.py [--config <file>]
set -euo pipefail
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! cmp -s "$dir/requirements.txt" "$dir/.venv/requirements.txt" 2>/dev/null; then
    [[ -x "$dir/.venv/bin/python" ]] || python3 -m venv "$dir/.venv"
    "$dir/.venv/bin/python" -m pip install --quiet -r "$dir/requirements.txt"
    cp "$dir/requirements.txt" "$dir/.venv/requirements.txt"
fi
# The library peercred-rpc from the folder of the workspace. Install it again when a file of it changes.
peercred="$dir/../../peercred-rpc"
stamp="$dir/.venv/peercred-rpc.stamp"
if [[ -f "$peercred/pyproject.toml" ]]; then
    if [[ ! -f "$stamp" ]] || [[ -n "$(find "$peercred/pyproject.toml" "$peercred/src" -newer "$stamp" -print -quit)" ]]; then
        # Build from a copy: a build writes metadata into its source folder.
        copy="$dir/.local_assets/peercred-rpc"
        rm -rf "$copy"
        mkdir -p "$copy"
        cp -R "$peercred/pyproject.toml" "$peercred/README.md" "$peercred/src" "$copy/"
        "$dir/.venv/bin/python" -m pip install --quiet --no-deps --force-reinstall "$copy"
        touch "$stamp"
    fi
elif ! "$dir/.venv/bin/python" -c 'import peercred_rpc' 2>/dev/null; then
    echo "error: peercred-rpc is not installed, and $peercred does not exist: run setup.sh of the workspace" >&2
    exit 1
fi
# The bytecode caches of each Python of the runtime go into .local_assets/.
"$dir/.venv/bin/python" -c 'import pathlib, sys, sysconfig; pathlib.Path(sysconfig.get_paths()["purelib"], "local-assets-pycache.pth").write_text(f"import sys; sys.pycache_prefix = {sys.argv[1]!r}\n")' "$dir/.local_assets/pycache"
if [[ "${1:-}" == "test" ]]; then
    shift
    "$dir/.venv/bin/python" -m pip install --quiet -r "$dir/requirements-dev.txt"
    exec "$dir/.venv/bin/python" -m pytest "$dir/tests" "$@"
fi
exec "$dir/.venv/bin/python" "$dir/src/main.py" "$@"
