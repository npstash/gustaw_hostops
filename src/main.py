"""Start of gustaw_vaultkeeper: main.py vaultkeeper | hostops | install-helper [args]."""
from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("vaultkeeper", "hostops", "install-helper"):
        print("usage: main.py vaultkeeper | hostops | install-helper [args]", file=sys.stderr)
        return 2
    if argv[0] == "vaultkeeper":
        from gustaw_vaultkeeper.vaultkeeper.daemon import main as run
    elif argv[0] == "hostops":
        from gustaw_vaultkeeper.hostops.daemon import main as run
    else:
        from gustaw_vaultkeeper.install_helper import main as run
    return run(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
