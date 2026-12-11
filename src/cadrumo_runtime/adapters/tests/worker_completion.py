"""Observe owned fixture process completion without an elapsed test timeout."""

from pathlib import Path

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.windows_owned_process import WindowsOwnedProcess

from .child_markers import published_bytes


def wait_process(process: WindowsOwnedProcess) -> int:
    """Retain the native owner until its actual result is available."""

    while True:
        try:
            return process.wait(timeout=0.05)

        except RefusalError as error:
            if error.reason is not RefusalCode.TIMEOUT:
                raise


def read_published(path: Path, process: WindowsOwnedProcess) -> str:
    """Wait for the marker the owned child publishes at ``path`` and return its text, propagating an early exit."""

    while (published := published_bytes(path)) is None:
        try:
            result = process.wait(timeout=0.01)

        except RefusalError as error:
            if error.reason is not RefusalCode.TIMEOUT:
                raise

        else:
            # Anything the child published before it ended is complete now.
            published = published_bytes(path)
            assert published is not None, (path.name, result)
            break
    return published.decode("ascii")
