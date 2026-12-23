"""Default Playwright browser-session factory for auth providers.

Auth providers accept a
:class:`application.auth.protocols.BrowserSessionFactoryPort`: an async
callable that returns a
:class:`application.auth.protocols.BrowserSessionPort`. The default
factory supplies that protocol with a Playwright-backed :class:`BrowserSession`,
while :func:`adapters.outbound.aeat.auth.provider_selection.select_provider` still accepts
``browser_session_factory=None`` so tests and callers can inject their own
in-process implementations.

This module provides:

* :class:`DefaultBrowserSession`, the
  :class:`~cadrumo.application.auth.protocols.BrowserSessionPort` wrapper that
  owns a ``Playwright`` runtime and :class:`BrowserSession` pair.
* :func:`default_browser_session_factory`, the production
  :class:`~cadrumo.application.auth.protocols.BrowserSessionFactoryPort` entry point
  used by auth providers and diagnostics.
* :func:`shared_playwright_runtime` and :func:`opened_browser_page`, the
  lower-level helpers used by bulk Sede readers that need to reuse one
  Playwright runtime across several :class:`Profile`-scoped contexts.

The factory path owns Playwright startup, optional ``browser`` extra checks, and
best-effort teardown logging. Auth providers remain typed to the protocol, while
this module carries the concrete runtime wiring.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

from .....core.async_cleanup import (
    AsyncCloseable,
    await_cancellation_complete,
    close_async_resources,
)
from .....core.errors.hierarchy import InternalInvariantError
from .....core.logging import get_logger
from .....core.operator_action_enums import NoRecoveryOutcome
from .errors import BrowserError, BrowserFailureMode, BrowserPreconditionCondition, browser_no_action_verdict
from .profile import Profile
from .session import BrowserSession

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright, Response

    from .....core.config import Settings


logger = get_logger(__name__)

_DIAGNOSTIC_PROFILE_BUCKET_ID: Final = "diagnostic-probe"
_PLAYWRIGHT_RUNTIME_LABEL: Final = "<playwright-runtime>"

#: How long the Playwright driver may take to stop when asked, and again once its process has been ended.
_RUNTIME_STOP_SECONDS: Final = 3.0


def _log_teardown_failure(
    *,
    message: str,
    resource: str,
    exc: BaseException,
    warning: bool = False,
) -> None:
    """Log teardown degradation without serialising exception payloads."""
    log = logger.warning if warning else logger.debug
    log("%s resource=%s failure=%s", message, resource, type(exc).__name__)


def _driver_process(playwright: Playwright) -> asyncio.subprocess.Process | None:
    """Return the driver process this exact runtime started, or ``None`` when Playwright does not show it.

    Playwright publishes no handle on its driver, so the client behind the
    runtime's own ``stop`` is asked for the process object it started.
    """
    client = getattr(getattr(playwright.stop, "__self__", None), "_client", None)
    process = getattr(getattr(client, "_transport", None), "_proc", None)
    return process if isinstance(process, asyncio.subprocess.Process) else None


class _RuntimeStop:
    """Stop one Playwright runtime within a limit.

    The stop runs in one retained task. Playwright waits on a single future
    for its driver to end, and cancelling that wait would cancel the future
    and make every later stop fail.
    """

    def __init__(self, playwright: Playwright) -> None:
        self._playwright = playwright
        self._stopping: asyncio.Task[None] | None = None

    async def finish(self) -> None:
        """Stop the runtime, ending its own driver process when it takes too long."""
        if self._stopping is None or (self._stopping.done() and not _succeeded(self._stopping)):
            self._stopping = asyncio.create_task(self._playwright.stop(), name="cadrumo-playwright-stop")
        stopping = self._stopping
        done, _pending = await asyncio.wait({stopping}, timeout=_RUNTIME_STOP_SECONDS)
        if not done:
            driver = _driver_process(self._playwright)
            if driver is not None and driver.returncode is None:
                logger.warning("playwright driver process ended because it did not stop in time")
                driver.kill()
            done, _pending = await asyncio.wait({stopping}, timeout=_RUNTIME_STOP_SECONDS)
        if not done:
            raise TimeoutError("the Playwright driver did not stop")
        stopping.result()


def _succeeded(task: asyncio.Task[None]) -> bool:
    return not task.cancelled() and task.exception() is None


class _SharedPlaywrightRuntimeOwner:
    """Retain a shared runtime until a stop attempt succeeds."""

    def __init__(self, playwright: Playwright) -> None:
        self.playwright = playwright
        self._runtime_stop = _RuntimeStop(playwright)
        self._close_lock = asyncio.Lock()
        self._stopped = False

    async def close(self) -> None:
        """Stop once, retaining the runtime for a later retry on failure."""
        async with self._close_lock:
            if self._stopped:
                return
            try:
                await self._runtime_stop.finish()
            except Exception as exc:
                raise BrowserError(
                    "Playwright runtime stop failed",
                    failure_mode=BrowserFailureMode.PLAYWRIGHT_RUNTIME_STOP_FAILED,
                    context={"cause_type": type(exc).__name__},
                    precondition_verdict=browser_no_action_verdict(
                        condition=BrowserPreconditionCondition.RUNTIME_STOPPABLE,
                        facts={"playwright_runtime_stoppable": False},
                        outcome=NoRecoveryOutcome.SAFETY,
                    ),
                ) from exc
            self._stopped = True


_operation_browser_scope: ContextVar[BrowserRuntimeResourceScope | None] = ContextVar(
    "cadrumo_operation_browser_scope", default=None
)


class BrowserRuntimeResourceScope:
    """Retain browser subprocess owners until recorded-operation cleanup settles.

    The worker's native process Job contains launch and abrupt-death races;
    this scope gives the operation supervisor a declared cleanup owner for
    ordinary completion and failure. Child tasks inherit the active context.
    """

    def __init__(self) -> None:
        """Start an empty operation cleanup scope."""
        self._owners: list[AsyncCloseable] = []
        self._closing: set[asyncio.Task[None]] = set()
        self._closed = False

    @contextmanager
    def activate(self) -> Generator[None]:
        """Register Playwright owners created by this operation only."""
        token = _operation_browser_scope.set(self)
        try:
            yield
        finally:
            _operation_browser_scope.reset(token)

    def own(self, owner: AsyncCloseable) -> None:
        """Retain a started runtime before the caller can use it."""
        if self._closed:
            raise InternalInvariantError("browser resource scope is closed")
        self._owners.append(owner)

    def close_in_background(self, owner: AsyncCloseable) -> None:
        """Start closing ``owner`` now, and leave the operation free to go on.

        The owner stays retained, so :meth:`close` finishes the shutdown and
        reports its failure if it has one.
        """
        if self._closed:
            raise InternalInvariantError("browser resource scope is closed")
        closing = asyncio.create_task(self._close_early(owner), name="cadrumo-browser-background-close")
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)

    @staticmethod
    async def _close_early(owner: AsyncCloseable) -> None:
        try:
            await owner.close()
        except Exception as exc:
            _log_teardown_failure(
                message="browser resource scope: early close failed; settlement closes it again",
                resource=type(owner).__name__,
                exc=exc,
                warning=True,
            )

    async def close(self) -> None:
        """Finish all retained browser shutdowns before terminal settlement."""
        if self._closed:
            return
        if self._closing:
            await asyncio.wait(set(self._closing))
        await close_async_resources(*reversed(self._owners), task_name="cadrumo-operation-browser-cleanup")
        self._owners.clear()
        self._closed = True


class DefaultBrowserSession:
    """Concrete :class:`~cadrumo.application.auth.protocols.BrowserSessionPort`.

    Auth providers depend on the protocol rather than on :class:`BrowserSession`
    or Playwright directly. ``DefaultBrowserSession`` is the production adapter
    for that protocol: it owns one Playwright runtime, one :class:`BrowserSession`,
    and a :class:`Profile` through the wrapped session. Its :meth:`close` method
    tears the pair down in order, so provider ``close()`` paths do not need a
    second runtime-specific hook.
    """

    def __init__(
        self,
        playwright: Playwright,
        session: BrowserSession,
    ) -> None:
        """Wrap an existing Playwright runtime and :class:`BrowserSession` pair.

        Args:
            playwright: An already-started Playwright runtime.  Its
                ``stop()`` is called once by :meth:`close`.
            session: A :class:`BrowserSession` built from ``playwright``.
                Its ``close()`` is called before the Playwright runtime
                is stopped.
        """
        self._playwright = playwright
        self._runtime_stop = _RuntimeStop(playwright)
        self._scope: BrowserRuntimeResourceScope | None = None
        self.session = session
        self._close_lock = asyncio.Lock()
        self.session_closed = False
        self._playwright_stopped = False

    @property
    def profile(self) -> Profile:
        """The :class:`Profile` associated with the underlying session."""
        return self.session.profile

    @property
    def cleanup_complete(self) -> bool:
        """Whether the session and its Playwright runtime are both settled."""
        return self.session_closed and self._playwright_stopped

    # ADAPTER-INTERNAL-ALIAS-RATIONALE-PLAYWRIGHT-PROVISIONER: provisioner is an
    # optional duck-typed adapter that exposes build_context_kwargs(); Playwright
    # ships no stub for the caller-defined provisioner contract.
    async def create_context(
        self,
        *,
        provisioner: Any | None = None,
        storage_state: Mapping[str, object] | None = None,
    ) -> BrowserContext:
        """Delegate context creation to the underlying :class:`BrowserSession`.

        Accepts the same keyword arguments as
        :meth:`BrowserSession.create_context` and forwards them unchanged, so
        certificate provisioners and persisted Cl@ve storage state use the same
        path as callers that work with :class:`BrowserSession` directly.
        """
        return await self.session.create_context(
            provisioner=provisioner,
            storage_state=storage_state,
        )

    async def navigate(self, page: Page, url: str) -> Response | None:
        """Navigate through :meth:`BrowserSession.navigate`."""
        return await self.session.navigate(page, url)

    def retained_by(self, scope: BrowserRuntimeResourceScope) -> None:
        """Let ``scope`` retain this session until the operation settles."""
        scope.own(self)
        self._scope = scope

    def close_in_background(self) -> bool:
        """Hand the close over to the operation's scope, and return whether there is one to take it."""
        if self._scope is None:
            return False
        self._scope.close_in_background(self)
        return True

    async def close(self) -> None:
        """Close the session and stop the Playwright runtime.

        Idempotent after both resources close. ``BrowserSession.close()`` runs
        first, then ``Playwright.stop()``. Each successful teardown is recorded
        independently so a later call retries only the resource whose previous
        close failed.
        """
        async with self._close_lock:
            if self.session_closed and self._playwright_stopped:
                return
            began = time.monotonic()
            session_error = await self._close_browser_session()
            browser_closed = time.monotonic()
            stop_error = await self._stop_playwright_runtime()
            logger.info(
                "browser closed browser_seconds=%.2f driver_seconds=%.2f complete=%s",
                browser_closed - began,
                time.monotonic() - browser_closed,
                self.cleanup_complete,
            )
            if session_error is not None:
                if isinstance(session_error, Exception) and self.cleanup_complete:
                    _log_teardown_failure(
                        message="default_browser_session: browser close failed; runtime stop settled resources",
                        resource=self.session.profile.name,
                        exc=session_error,
                        warning=True,
                    )
                    return
                if stop_error is not None:
                    session_error.add_note(
                        "Playwright runtime teardown also failed "
                        f"({type(stop_error).__name__}); the runtime remains retained for retry"
                    )
                raise session_error
            if stop_error is not None:
                raise stop_error

    async def _close_browser_session(self) -> BaseException | None:
        """Close the browser session once, recording success; return the error if it raised."""
        if self.session_closed:
            return None
        try:
            await self.session.close()
        except BaseException as exc:
            return exc
        self.session_closed = True
        return None

    async def _stop_playwright_runtime(self) -> Exception | None:
        """Stop the Playwright runtime once, recording success; return the error if it raised."""
        if self._playwright_stopped:
            return None
        try:
            if not self.session_closed:
                self.session.end_browser_process()
            await self._runtime_stop.finish()
        except Exception as exc:  # Playwright stop() exception surface is undocumented
            _log_teardown_failure(
                message="default_browser_session: playwright stop failed",
                resource=_PLAYWRIGHT_RUNTIME_LABEL,
                exc=exc,
                warning=True,
            )
            return BrowserError(
                "Playwright runtime stop failed",
                failure_mode=BrowserFailureMode.PLAYWRIGHT_RUNTIME_STOP_FAILED,
                context={"cause_type": type(exc).__name__},
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.RUNTIME_STOPPABLE,
                    facts={"playwright_runtime_stoppable": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            )
        self._playwright_stopped = True
        try:
            # A stopped Playwright runtime has reaped every browser it owns.
            # Finish the session owner's remaining profile cleanup as well.
            await self.session.settle_after_runtime_stop()
        except Exception as exc:
            _log_teardown_failure(
                message="default_browser_session: browser profile cleanup failed after runtime stop",
                resource=self.session.profile.name,
                exc=exc,
                warning=True,
            )
            return BrowserError(
                "Failed to clean browser profile after Playwright runtime stop",
                failure_mode=BrowserFailureMode.BROWSER_CLOSE_FAILED,
                context={"profile": self.session.profile.name, "cause_type": type(exc).__name__},
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.BROWSER_CLOSEABLE,
                    facts={"browser_closeable": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            )
        self.session_closed = True
        return None


async def default_browser_session_factory(settings: Settings) -> DefaultBrowserSession:
    """Start Playwright and return a wrapped :class:`DefaultBrowserSession`.

    The returned object satisfies
    :class:`cadrumo.application.auth.protocols.BrowserSessionPort` and owns its
    Playwright runtime for the full lifetime. The :class:`Profile` name follows
    the active bucket when one exists and falls back to a diagnostic sentinel so
    browser connectivity probes can run before profile setup is complete.

    Auth providers pass kind-namespaced encrypted storage state explicitly to
    :meth:`BrowserSession.create_context`; the profile path is never loaded
    implicitly. Call ``await session.close()`` when you are done. Auth providers
    already do that in their ``close()`` path.
    """
    from .....core.bucket_pointer import resolve_active_bucket_id

    # This factory is reachable from the diagnostic browser-connectivity
    # probe under `aeat config status`, so a missing active profile MUST
    # NOT raise here: the probe is exactly what an operator runs to
    # diagnose a missing-profile condition. The sentinel label keeps
    # the Profile model satisfied without pretending to be a real
    # profile.
    bucket_id = resolve_active_bucket_id() or _DIAGNOSTIC_PROFILE_BUCKET_ID
    profile = Profile(name=bucket_id)
    return await create_browser_session(settings, profile)


async def create_browser_session(settings: Settings, profile: Profile) -> DefaultBrowserSession:
    """Start Playwright and return a :class:`DefaultBrowserSession`.

    Wraps a :class:`BrowserSession` for ``profile`` after the optional
    ``browser`` extra has been checked by ``_start_playwright``. If wrapper
    construction fails after Playwright starts, the partially opened runtime is
    stopped before the original failure is re-raised.
    """
    playwright = await _start_playwright()
    runtime_owner = _SharedPlaywrightRuntimeOwner(playwright)
    try:
        session = BrowserSession(
            playwright=playwright,
            settings=settings,
            profile=profile,
        )
        browser_owner = DefaultBrowserSession(playwright=playwright, session=session)
        scope = _operation_browser_scope.get()
        if scope is not None:
            browser_owner.retained_by(scope)
        return browser_owner
    except BaseException:
        # Playwright.start() spawned a subprocess and opened pipes; any
        # exception between here and the successful return leaks those
        # resources. Mirror the teardown DefaultBrowserSession.close()
        # performs on the happy path.
        await close_async_resources(
            runtime_owner,
            task_name="cadrumo-browser-factory-error-close",
        )
        raise


@asynccontextmanager
async def shared_playwright_runtime() -> AsyncGenerator[Playwright]:
    """Yield a centrally owned Playwright runtime for bulk browser workflows.

    Callers that need several :class:`Profile`-scoped contexts can start
    Playwright once here and pass the yielded runtime into
    :func:`opened_browser_page`. The context manager owns only the Playwright
    runtime; each page/context pair is still owned by the helper that opens it.
    """
    owner = _SharedPlaywrightRuntimeOwner(await _start_playwright())
    scope = _operation_browser_scope.get()
    if scope is not None:
        try:
            scope.own(owner)
        except BaseException:
            await close_async_resources(owner, task_name="cadrumo-shared-playwright-rejected")
            raise
    try:
        yield owner.playwright
    finally:
        await close_async_resources(
            owner,
            task_name="cadrumo-shared-playwright-stop",
        )


# ADAPTER-INTERNAL-ALIAS-RATIONALE-PLAYWRIGHT-PROVISIONER: provisioner is duck-
# typed and storage_state is Playwright's free-shape JSON blob.
@asynccontextmanager
async def opened_browser_page(
    playwright: Playwright,
    settings: Settings,
    profile: Profile,
    *,
    provisioner: Any | None = None,
    storage_state: dict[str, Any] | None = None,
) -> AsyncGenerator[tuple[Page, BrowserContext]]:
    """Yield a :class:`BrowserSession` page/context pair and close both.

    The helper builds a short-lived :class:`BrowserSession` around the supplied
    Playwright runtime, forwards ``provisioner`` and storage-state arguments to
    :meth:`BrowserSession.create_context`, yields the fresh ``(page, context)``
    pair, and closes the context and browser session during teardown.
    """
    browser_session = BrowserSession(playwright=playwright, settings=settings, profile=profile)
    context: BrowserContext | None = None
    try:
        context = await browser_session.create_context(
            provisioner=provisioner,
            storage_state=storage_state,
        )
        page = await context.new_page()
        yield page, context
    finally:
        await close_async_resources(
            context,
            browser_session,
            task_name="cadrumo-opened-browser-page-close",
        )


async def _start_playwright() -> Playwright:
    """Start the single browser-base Playwright runtime.

    The single runtime chokepoint every browser session funnels through. Guard
    the optional ``browser`` extra here so a missing playwright is a typed
    :class:`BrowserError`, not a raw ``ModuleNotFoundError`` from the import below.
    """
    from .....core.optional_extras import BROWSER_EXTRA, MissingOptionalExtraError, require_optional_extra

    try:
        require_optional_extra(BROWSER_EXTRA)
    except MissingOptionalExtraError as exc:
        raise BrowserError(
            "Browser optional extra is unavailable",
            failure_mode=BrowserFailureMode.OPTIONAL_EXTRA_UNAVAILABLE,
            precondition_verdict=browser_no_action_verdict(
                condition=BrowserPreconditionCondition.OPTIONAL_EXTRA_AVAILABLE,
                facts={"browser_extra_available": False},
                outcome=NoRecoveryOutcome.SAFETY,
            ),
        ) from exc
    try:
        from playwright.async_api import async_playwright

        playwright_manager = async_playwright()
        started: Playwright | None = None

        async def start_owned() -> None:
            nonlocal started
            started = await playwright_manager.start()

        try:
            await await_cancellation_complete(start_owned(), task_name="cadrumo-playwright-start")
        except asyncio.CancelledError:
            if started is not None:
                await close_async_resources(
                    _SharedPlaywrightRuntimeOwner(started), task_name="cadrumo-playwright-start-cancel"
                )
            raise
        if started is None:
            raise InternalInvariantError("Playwright startup completed without an owned runtime")
        return started
    except Exception as exc:
        raise BrowserError(
            "Playwright runtime start failed",
            failure_mode=BrowserFailureMode.PLAYWRIGHT_RUNTIME_START_FAILED,
            context={"cause_type": type(exc).__name__},
            precondition_verdict=browser_no_action_verdict(
                condition=BrowserPreconditionCondition.RUNTIME_STARTABLE,
                facts={"playwright_runtime_startable": False},
                outcome=NoRecoveryOutcome.SAFETY,
            ),
        ) from exc


__all__ = [
    "BrowserRuntimeResourceScope",
    "DefaultBrowserSession",
    "create_browser_session",
    "default_browser_session_factory",
    "opened_browser_page",
    "shared_playwright_runtime",
]
