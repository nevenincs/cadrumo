"""Read the marker files a fixture child publishes to tell its parent test where it has got to."""

from __future__ import annotations

import sys
import time
from pathlib import Path


def _ended(process_handle: int | None) -> bool:
    if process_handle is None or sys.platform != "win32":
        return False
    import win32event

    return win32event.WaitForSingleObject(process_handle, 0) == win32event.WAIT_OBJECT_0


def published_bytes(path: Path) -> bytes | None:
    """Return what a child published at ``path``, or ``None`` while it has published nothing complete there."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except PermissionError:
        # The child publishes a marker by renaming a finished file onto its name. On Windows an open
        # can meet that file while the rename still holds it; the rename completes a moment later.
        return None


def read_marker(path: Path, process_handle: int | None = None, timeout: float = 120.0) -> str:
    """Wait for the marker at ``path`` and return its text, noticing a child that ended without writing it.

    ``process_handle`` is the child's, when the test holds one: once it has
    ended, a marker it never published will not come.
    """
    deadline = time.monotonic() + timeout
    while True:
        published = published_bytes(path)
        if published is not None:
            return published.decode("ascii")
        if _ended(process_handle):
            # Anything the child published before it ended is complete now.
            published = published_bytes(path)
            assert published is not None, f"child ended before {path.name}"
            return published.decode("ascii")
        assert time.monotonic() < deadline, f"no {path.name}"
        time.sleep(0.01)
