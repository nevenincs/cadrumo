"""The one browser process a session started, held so that ending it can never reach another.

The browser names its own process over its debugging connection right after
launch, while it is certainly running. From then on the process is held by the
strongest reference the platform gives: a process handle on Windows and a
process descriptor on Linux both keep naming that process after it ends, so a
process number the system has given to something else is never acted on. Where
neither exists, the number is used only while the browser is still connected.
Nothing here searches for a process by its name.
"""

from __future__ import annotations

import os
import signal
import sys
from typing import TYPE_CHECKING, Final

from .....core.logging import get_logger
from ....persistence.storage.custody.process_pidfd import open_process_pidfd
from ..playwright import PlaywrightError

if TYPE_CHECKING:
    import ctypes

    from playwright.async_api import Browser

logger = get_logger(__name__)

_ENDED_EXIT_CODE: Final = 1
_BROWSER_PROCESS_TYPE: Final = "browser"


class OwnedBrowserProcess:
    """Exact reference to the main process of one launched browser."""

    def __init__(self, browser: Browser, pid: int) -> None:
        """Hold process ``pid`` of the still connected ``browser``."""
        self._browser = browser
        self._pid = pid
        self._reference = _open_reference(pid)

    def end(self) -> bool:
        """End the process, and return whether it was still there to be ended."""
        try:
            if self._reference is None:
                if sys.platform == "win32" or not self._browser.is_connected():
                    return False
                os.kill(self._pid, signal.SIGKILL)
                return True
            return _end_reference(self._reference)
        except ProcessLookupError:
            return False
        except OSError as exc:
            logger.warning("the browser process could not be ended failure=%s", type(exc).__name__)
            return False

    def release(self) -> None:
        """Let go of the reference once the browser has closed. Safe to repeat."""
        reference, self._reference = self._reference, None
        if reference is not None:
            _close_reference(reference)


async def hold_browser_process(browser: Browser) -> OwnedBrowserProcess | None:
    """Return the exact process of ``browser``, or ``None`` when the browser does not name it."""
    try:
        session = await browser.new_browser_cdp_session()
        try:
            answer = await session.send("SystemInfo.getProcessInfo")
        finally:
            await session.detach()
        for process in answer["processInfo"]:
            if process["type"] == _BROWSER_PROCESS_TYPE:
                return OwnedBrowserProcess(browser, int(process["id"]))
    except (PlaywrightError, KeyError, TypeError, ValueError, OSError) as exc:
        logger.warning("the browser did not name its own process failure=%s", type(exc).__name__)
    return None


def _open_reference(pid: int) -> int | None:
    """Open the platform's lasting reference to ``pid``, or ``None`` where there is none."""
    if sys.platform == "win32":
        import ctypes

        process_terminate = 0x0001
        handle = _kernel32().OpenProcess(process_terminate, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return int(handle)
    if sys.platform == "linux":
        if not hasattr(signal, "pidfd_send_signal"):
            # Some CPython builds leave the descriptor calls out.
            return None
        try:
            return open_process_pidfd(pid)
        except ProcessLookupError:
            raise
        except OSError:
            return None
    return None


def _end_reference(reference: int) -> bool:
    """End the referenced process, and return whether it was still running."""
    if sys.platform == "win32":
        import ctypes

        if _kernel32().TerminateProcess(reference, _ENDED_EXIT_CODE):
            return True
        error_access_denied = 5
        error = ctypes.get_last_error()
        if error == error_access_denied:
            # What Windows answers for a process that has already ended.
            return False
        raise ctypes.WinError(error)
    if sys.platform == "linux":
        signal.pidfd_send_signal(reference, signal.SIGKILL)
        return True
    return False


def _close_reference(reference: int) -> None:
    if sys.platform == "win32":
        _kernel32().CloseHandle(reference)
    else:
        os.close(reference)


if sys.platform == "win32":

    def _kernel32() -> ctypes.WinDLL:
        """Return the Windows process functions, typed for whole handles."""
        import ctypes
        from ctypes import wintypes

        library = ctypes.WinDLL("kernel32", use_last_error=True)
        library.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        library.OpenProcess.restype = wintypes.HANDLE
        library.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        library.TerminateProcess.restype = wintypes.BOOL
        library.CloseHandle.argtypes = (wintypes.HANDLE,)
        library.CloseHandle.restype = wintypes.BOOL
        return library


__all__ = ["OwnedBrowserProcess", "hold_browser_process"]
