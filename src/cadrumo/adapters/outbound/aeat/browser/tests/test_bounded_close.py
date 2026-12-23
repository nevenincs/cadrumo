"""A browser that will not close is ended by its exact process, and the next context reuses a live one."""

from __future__ import annotations

import asyncio
import logging
import time

import psutil
import pytest

from ......core.config import Settings
from ......core.errors.hierarchy import InternalInvariantError
from ...tests.process_support import playwright_driver_pid, wait_for_process_exit
from ..errors import BrowserError, BrowserFailureMode
from ..factory import BrowserRuntimeResourceScope, DefaultBrowserSession, create_browser_session
from ..owned_process import hold_browser_process
from ..profile import Profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]

#: Well below the thirty seconds Playwright's driver allows a browser before it gives up on it.
_BOUNDED_SECONDS = 14.0


async def _open(name: str) -> tuple[DefaultBrowserSession, psutil.Process]:
    """Return a session with one open page, and the browser process the driver started for it."""
    session = await create_browser_session(Settings(), Profile(name=name))
    driver_pid = playwright_driver_pid(session._playwright)
    context = await session.create_context()
    page = await context.new_page()
    await page.goto(f"data:text/html,<title>{name}</title>")
    held = session.session._browser_process
    assert held is not None
    browser = psutil.Process(held._pid)
    assert browser.ppid() == driver_pid
    return session, browser


async def _close_whatever_is_left(session: DefaultBrowserSession, *processes: psutil.Process) -> None:
    for process in processes:
        try:
            process.resume()
        except psutil.NoSuchProcess:
            continue
    if not session.cleanup_complete:
        await session.close()


@pytest.mark.asyncio
async def test_a_browser_that_does_not_answer_is_ended_and_its_profile_removed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session, browser = await _open("frozen-browser")
    driver_pid = playwright_driver_pid(session._playwright)
    other, bystander = await _open("bystander-browser")
    working_directory = session.session._working_directory
    assert working_directory is not None
    browser.suspend()
    try:
        began = time.monotonic()
        with caplog.at_level(logging.WARNING):
            await session.close()

        assert time.monotonic() - began < _BOUNDED_SECONDS
        assert session.cleanup_complete
        assert session.session._working_directory is None
        await wait_for_process_exit(browser.pid, after="a close that ended it")
        await wait_for_process_exit(driver_pid, after="a close that ended its browser")
        assert "browser process ended because it did not close in time" in caplog.text
        assert bystander.is_running()
    finally:
        await _close_whatever_is_left(session, browser)
        await other.close()


@pytest.mark.asyncio
async def test_a_driver_that_does_not_answer_is_ended_too(caplog: pytest.LogCaptureFixture) -> None:
    session, _browser = await _open("frozen-driver")
    driver = psutil.Process(playwright_driver_pid(session._playwright))
    driver.suspend()
    try:
        began = time.monotonic()
        with caplog.at_level(logging.WARNING):
            await session.close()

        assert time.monotonic() - began < _BOUNDED_SECONDS
        assert session.cleanup_complete
        await wait_for_process_exit(driver.pid, after="a close that ended it")
        assert "driver process ended" in caplog.text
    finally:
        await _close_whatever_is_left(session, driver)


@pytest.mark.asyncio
async def test_a_browser_that_closes_when_asked_is_not_ended(caplog: pytest.LogCaptureFixture) -> None:
    session, browser = await _open("willing-browser")

    with caplog.at_level(logging.WARNING):
        await session.close()

    assert session.cleanup_complete
    assert "ended because" not in caplog.text
    await wait_for_process_exit(browser.pid, after="an ordinary close")


@pytest.mark.asyncio
async def test_a_held_process_that_is_already_gone_is_reported_as_gone() -> None:
    session, browser = await _open("already-gone")
    try:
        live = session.session._browser
        assert live is not None
        held = await hold_browser_process(live)
        assert held is not None
        assert held.end()
        await asyncio.to_thread(browser.wait, 10)
        assert not held.end()
        held.release()
        held.release()
    finally:
        await _close_whatever_is_left(session)


@pytest.mark.asyncio
async def test_a_stop_whose_wait_was_cancelled_can_still_be_finished() -> None:
    session, _browser = await _open("cancelled-stop")
    driver = psutil.Process(playwright_driver_pid(session._playwright))
    await session.session.close()
    driver.suspend()
    try:
        closing = asyncio.create_task(session.close())
        await asyncio.sleep(0.3)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert not session.cleanup_complete

        driver.resume()
        await session.close()
        assert session.cleanup_complete
        await wait_for_process_exit(driver.pid, after="the finished stop")
    finally:
        await _close_whatever_is_left(session, driver)


@pytest.mark.asyncio
async def test_the_next_context_uses_the_same_browser_and_none_of_the_last_ones_cookies() -> None:
    session = await create_browser_session(Settings(), Profile(name="second-context"))
    try:
        cookie = {"name": "REFUSED", "value": "1", "domain": "example.test", "path": "/"}
        first = await session.create_context(storage_state={"cookies": [cookie], "origins": []})
        browser = session.session._browser
        assert [held.get("name") for held in await first.cookies()] == ["REFUSED"]
        with pytest.raises(BrowserError) as busy:
            await session.create_context()
        assert busy.value.failure_mode == BrowserFailureMode.SESSION_BUSY

        await first.close()
        second = await session.create_context()

        assert session.session._browser is browser
        assert await second.cookies() == []
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a_close_handed_to_the_operation_runs_at_once_and_is_finished_by_it() -> None:
    scope = BrowserRuntimeResourceScope()
    with scope.activate():
        session, browser = await _open("handed-over")
    driver_pid = playwright_driver_pid(session._playwright)
    browser.suspend()
    try:
        began = time.monotonic()
        assert session.close_in_background()
        assert time.monotonic() - began < 0.5
        assert not session.cleanup_complete

        await scope.close()

        assert session.cleanup_complete
        await wait_for_process_exit(driver_pid, after="operation settlement")
        with pytest.raises(InternalInvariantError):
            session.close_in_background()
    finally:
        await _close_whatever_is_left(session, browser)


@pytest.mark.asyncio
async def test_a_session_outside_any_operation_keeps_its_own_close() -> None:
    session = await create_browser_session(Settings(), Profile(name="no-operation"))
    try:
        assert not session.close_in_background()
    finally:
        await session.close()
