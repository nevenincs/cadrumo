"""Run the door ladder from ``python -m dev.mcp_eval.door_ladder``; see :mod:`.command`."""

from __future__ import annotations

import sys

from .command import main

if __name__ == "__main__":
    sys.exit(main())
