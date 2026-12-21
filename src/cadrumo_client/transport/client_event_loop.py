"""Run one client coroutine on a fresh event loop, reporting host socket exhaustion as unavailability.

Every asyncio event loop opens a loopback socket pair for its own wake-ups
before it runs anything. When the computer has no socket buffers or
descriptors left, that setup fails with an operating-system error before the
coroutine starts, so nothing reached the runtime. That is the host being
unable to reach the runtime right now, which a client reports as typed,
retryable unavailability rather than an internal fault.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
from typing import TYPE_CHECKING, Final

from cadrumo.core.errors.hierarchy import CadrumoError

if TYPE_CHECKING:
    from collections.abc import Coroutine

#: Windows socket codes for no buffer space (WSAENOBUFS) and too many open sockets (WSAEMFILE).
_EXHAUSTION_WINERRORS: Final = frozenset({10055, 10024})
#: POSIX codes for no buffer space and for the process or system descriptor table being full.
_EXHAUSTION_ERRNOS: Final = frozenset({errno.ENOBUFS, errno.EMFILE, errno.ENFILE})


class HostConnectionsExhaustedError(CadrumoError):
    """The computer had no sockets left to open a connection to the runtime; nothing was sent."""

    def __init__(self) -> None:
        """Carry no host diagnostics: the catalogue supplies the public words."""
        super().__init__("host connections exhausted")


def is_host_connection_exhaustion(error: OSError) -> bool:
    """Report whether ``error`` says the host ran out of socket buffers or descriptors."""
    winerror = getattr(error, "winerror", None)
    return winerror in _EXHAUSTION_WINERRORS or error.errno in _EXHAUSTION_ERRNOS


def run_client_coroutine[ResultT](coroutine: Coroutine[object, object, ResultT]) -> ResultT:
    """Run ``coroutine`` to completion on a new event loop, as :func:`asyncio.run` does.

    Raises:
        HostConnectionsExhaustedError: The event loop could not be set up
            because the host ran out of sockets, so the coroutine never ran.
    """
    try:
        return asyncio.run(coroutine)
    except OSError as error:
        # Only a coroutine that never started is known to have sent nothing.
        if inspect.getcoroutinestate(coroutine) != inspect.CORO_CREATED or not is_host_connection_exhaustion(error):
            raise
        coroutine.close()
        raise HostConnectionsExhaustedError from error


__all__ = ["HostConnectionsExhaustedError", "is_host_connection_exhaustion", "run_client_coroutine"]
