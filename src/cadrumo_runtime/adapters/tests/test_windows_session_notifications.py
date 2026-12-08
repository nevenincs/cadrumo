"""A Windows logon or logoff reaches the runtime as a callback, with no timer behind it; a screen lock does not."""

from __future__ import annotations

import sys
from threading import Event

import pytest

from ..windows_session_notifications import WindowsSessionNotifications

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_outbound_adapter,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires Windows session notifications"),
]

# The message and reason codes Windows sends to a window registered for session changes.
_WM_WTSSESSION_CHANGE = 0x02B1
_WTS_SESSION_LOGON = 0x5
_WTS_SESSION_LOGOFF = 0x6
_WTS_SESSION_LOCK = 0x7
_WTS_SESSION_UNLOCK = 0x8


@pytest.mark.parametrize("reason", [_WTS_SESSION_LOGON, _WTS_SESSION_LOGOFF], ids=["logon", "logoff"])
def test_a_logon_or_logoff_calls_back_and_closing_ends_the_loop(reason: int) -> None:
    import win32gui

    heard = Event()
    notifications = WindowsSessionNotifications(heard.set)
    assert notifications.start(), "this logon refused session notifications"
    try:
        assert not heard.wait(0.3), "nothing is reported before a change"
        win32gui.PostMessage(notifications._window, _WM_WTSSESSION_CHANGE, reason, 1)
        assert heard.wait(2)
    finally:
        notifications.close()
    thread = notifications._thread
    assert thread is not None and not thread.is_alive()


def test_a_screen_lock_and_unlock_wake_nothing_and_a_later_logoff_still_does() -> None:
    import win32gui

    heard = Event()
    notifications = WindowsSessionNotifications(heard.set)
    assert notifications.start(), "this logon refused session notifications"
    try:
        win32gui.PostMessage(notifications._window, _WM_WTSSESSION_CHANGE, _WTS_SESSION_LOCK, 1)
        win32gui.PostMessage(notifications._window, _WM_WTSSESSION_CHANGE, _WTS_SESSION_UNLOCK, 1)
        assert not heard.wait(0.5), "a screen lock or unlock woke the lifecycle pass"
        # The loop is still alive and handles messages in order: the logoff after them is heard.
        win32gui.PostMessage(notifications._window, _WM_WTSSESSION_CHANGE, _WTS_SESSION_LOGOFF, 1)
        assert heard.wait(2)
    finally:
        notifications.close()
