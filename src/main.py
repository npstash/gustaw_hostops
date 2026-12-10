"""Start of the daemon hostops: main.py [--config <file>]."""
from __future__ import annotations

import sys

from gustaw_hostops.daemon import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
