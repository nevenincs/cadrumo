"""A secret pipe handed to an in-process command, closed afterwards only if it is still ours.

A command selected with ``--profile-secrets-fd`` or ``--secrets-fd`` reads its descriptor and
closes it. The number is then free, and anything else in this process (a runtime socket, a
wake pipe, a database file) may take it next. Closing that number again after the command
returns would close that other object instead, which on POSIX surfaces later as a dropped
runtime connection or a bad descriptor far from its cause.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager


@contextmanager
def handed_pipe_descriptor(payload: bytes) -> Generator[int]:
    """Yield the read end of a pipe already holding ``payload``; close it afterwards only if it is still that pipe.

    A platform that reports no identity for a pipe (Windows gives pipes no inode) cannot
    prove the number still names it, so an unread descriptor there is left to process
    exit rather than risk closing a reused number.
    """
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, payload)
    finally:
        os.close(write_end)
    identity = os.fstat(read_end)
    try:
        yield read_end
    finally:
        try:
            current = os.fstat(read_end)
        except OSError:
            current = None
        if current is not None and identity.st_ino and os.path.samestat(current, identity):
            os.close(read_end)


__all__ = ["handed_pipe_descriptor"]
