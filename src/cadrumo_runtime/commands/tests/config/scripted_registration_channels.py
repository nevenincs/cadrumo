"""The bounded recovery-code channel `cadrumo-runtime config profile recovery enable` uses headlessly.

The verb hands the minted recovery code over exactly once and requires the
exact code back as proof of possession before the wrapper is installed. At a
terminal the operator reads the code and types it back; on a host with no
controlling terminal the same exchange runs over two explicit descriptors, a
writable handoff and a readable verification.

Playing the operator's part is a relay: read the one bounded document the verb
writes, hand the identical document back. It has to run on its own thread
because the verb writes the handoff and then BLOCKS reading the verification
within one call, so a caller that tried both in sequence on one thread would
deadlock against itself.

This module knows nothing about how the verb is reached. An
in-process caller passes the yielded descriptors straight to the command; a
caller that spawns the CLI as a child process has them inherited. Both need the
same two pipes and the same relay.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from typing import Final

from cadrumo.tests.handed_pipe import handed_descriptor

_HANDOFF_CHUNK: Final[int] = 4096
_RELAY_JOIN_SECONDS: Final[float] = 5.0


def _relay_the_code(handoff_read: int, verification_write: int) -> None:
    """Read the handed-out code and return it as the possession proof.

    Both directions carry the same ``{"recovery_code": ...}`` document, so
    the operator's part is an echo. Neither side depends on end-of-file: the
    document is newline-framed, and reading stops at the frame.
    """
    payload = bytearray()
    try:
        while not payload.endswith(b"\n"):
            chunk = os.read(handoff_read, _HANDOFF_CHUNK)
            if not chunk:
                break
            payload.extend(chunk)
        with suppress(OSError):
            os.write(verification_write, bytes(payload))
    finally:
        with suppress(OSError):
            os.close(verification_write)


@contextmanager
def scripted_registration_descriptors() -> Generator[tuple[int, int]]:
    """Yield the ``(handoff_write, verification_read)`` descriptors for one enrolment.

    The two yielded descriptors are the verb's ends of the exchange. The
    relay closes its verification end itself, and its handoff end is released
    here only once it has stopped, so no descriptor is ever closed underneath a
    blocked reader. Closing a verb's end the verb left open is what releases
    that reader when the verb refused before writing anything at all.
    """
    handoff_read, handoff_write = os.pipe()
    verification_read, verification_write = os.pipe()
    relay = threading.Thread(
        target=_relay_the_code,
        args=(handoff_read, verification_write),
        daemon=True,
    )
    relay.start()
    try:
        # The verb closes both of its ends on every exit past its preflight, so only an end it never
        # took is still ours: closing a number it released could close whatever the in-process
        # runtime has opened on it since.
        with handed_descriptor(handoff_write), handed_descriptor(verification_read):
            yield handoff_write, verification_read
    finally:
        relay.join(timeout=_RELAY_JOIN_SECONDS)
        with suppress(OSError):
            os.close(handoff_read)


__all__ = ["scripted_registration_descriptors"]
