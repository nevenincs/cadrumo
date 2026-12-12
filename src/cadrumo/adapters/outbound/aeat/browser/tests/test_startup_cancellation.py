"""Cancellation at real subprocess acquisition must finish resource release."""

from __future__ import annotations

import asyncio

import playwright.async_api
import pytest
from playwright.async_api import BrowserType, Playwright, async_playwright

from cadrumo.core.config import Settings

from ...tests.process_support import playwright_driver_pid, wait_for_process_exit, wait_for_task_readiness
from ..factory import create_browser_session
from ..profile import Profile
from . import real_http_boundary
from .real_http_boundary import open_real_browser_session, opened_http_boundary

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter]


class _HeldStart:
    """The public ``async_playwright()`` manager, holding its started runtime until released.

    The real manager starts the real driver; the runtime is recorded before the
    hold, so a cancellation during the hold lands after the driver exists.
    """

    def __init__(self, runtimes: list[Playwright], ready: asyncio.Event, release: asyncio.Event) -> None:
        self._manager = async_playwright()
        self._runtimes, self._ready, self._release = runtimes, ready, release

    async def start(self) -> Playwright:
        runtime = await self._manager.start()
        self._runtimes.append(runtime)
        self._ready.set()
        await self._release.wait()
        return runtime


@pytest.mark.asyncio
async def test_cancelled_runtime_start_reaps_real_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    ready, release = asyncio.Event(), asyncio.Event()
    runtimes: list[Playwright] = []
    # The factory looks the public name up when it starts its runtime.
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: _HeldStart(runtimes, ready, release))
    task = asyncio.create_task(create_browser_session(Settings(), Profile(name="cancel-start")))
    try:
        await wait_for_task_readiness(ready.wait(), task, after="real driver startup", timeout_seconds=15)
        pid = playwright_driver_pid(runtimes[0])
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await wait_for_process_exit(pid, after="cancelled runtime startup")
    finally:
        if not task.done():
            task.cancel()
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        for runtime in runtimes:
            await runtime.stop()


@pytest.mark.asyncio
async def test_cancelled_boundary_runtime_start_reaps_real_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    ready, release = asyncio.Event(), asyncio.Event()
    runtimes: list[Playwright] = []
    # The boundary helper starts its runtime through the public name it imported.
    monkeypatch.setattr(real_http_boundary, "async_playwright", lambda: _HeldStart(runtimes, ready, release))
    async with opened_http_boundary() as boundary:
        task = asyncio.create_task(
            open_real_browser_session(boundary=boundary, settings=Settings(), profile_name="cancel-boundary-start")
        )
        try:
            await wait_for_task_readiness(ready.wait(), task, after="real boundary driver startup", timeout_seconds=15)
            pid = playwright_driver_pid(runtimes[0])
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await wait_for_process_exit(pid, after="cancelled boundary runtime startup")
        finally:
            if not task.done():
                task.cancel()
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            for runtime in runtimes:
                await runtime.stop()


@pytest.mark.asyncio
async def test_cancelled_chromium_launch_reaps_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    ready, release = asyncio.Event(), asyncio.Event()
    original = BrowserType.launch_persistent_context
    browsers = []
    session = await create_browser_session(Settings(), Profile(name="cancel-launch"))

    async def delayed_launch(browser_type, **kwargs):
        context = await original(browser_type, **kwargs)
        browser = context.browser
        assert browser is not None
        browsers.append(browser)
        ready.set()
        await release.wait()
        return context

    monkeypatch.setattr(BrowserType, "launch_persistent_context", delayed_launch)
    task = asyncio.create_task(session.create_context())
    try:
        await wait_for_task_readiness(ready.wait(), task, after="real Chromium launch", timeout_seconds=15)
        cdp = await browsers[0].new_browser_cdp_session()
        processes = await cdp.send("SystemInfo.getProcessInfo")
        pids = [row["id"] for row in processes["processInfo"]]
        await cdp.detach()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not browsers[0].is_connected()
        assert session.session._browser is None
        for pid in pids:
            await wait_for_process_exit(pid, after="cancelled Chromium launch")
    finally:
        if not task.done():
            task.cancel()
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await session.close()
