"""Playwright browser-session manager for AEAT outbound adapters.

:class:`BrowserSession` is the concrete browser runtime behind the
application auth providers and live Sede readers. It creates one
Playwright ``BrowserContext`` at a time from a :class:`Profile`, optional
decrypted in-memory storage state, and an optional
:class:`application.auth.protocols.BrowserContextProvisioner`.
Certificate auth passes a
:class:`adapters.outbound.aeat.auth.providers.CertificateContextProvisioner` so
the AEAT origin receives the configured PKCS#12 certificate at context
construction time.

The session also applies the configured :class:`EvasionStrategy` and exposes
:meth:`BrowserSession.navigate`, the health-probed navigation path that turns
AEAT maintenance, WAF, rate-limit, and transport failures into typed
:class:`SiteHealthStatus` or :class:`BrowserError` outcomes.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Final, Protocol

from .....core.errors.hierarchy import InternalInvariantError

if TYPE_CHECKING:
    # playwright is the optional `browser` extra; keep its types out of module
    # load so this module imports without it. The only runtime use,
    # ProxySettings, is imported lazily at its call site (behind the factory's
    # require_optional_extra(BROWSER_EXTRA) guard).
    from playwright.async_api import (
        Browser,
        BrowserContext,
        Dialog,
        Download,
        FileChooser,
        Page,
        Playwright,
        ProxySettings,
        Response,
    )

from .....application.auth.protocols import BrowserContextProvisioner
from .....application.browser_location import playwright_browsers_root
from .....core.async_cleanup import await_cancellation_complete
from .....core.config import Settings
from .....core.errors.hierarchy import SiteHealthError, SiteHealthState
from .....core.file_permissions import restrict_directory_permissions
from .....core.logging import get_logger
from .....core.operator_action_enums import NoRecoveryOutcome
from .....core.storage_taxonomy import StorageCategory
from .....core.storage_taxonomy_locations import storage_path
from .....core.time.clock import now
from .....core.windows_contention import is_windows_contention
from ..playwright import PlaywrightError, PlaywrightTimeoutError
from .chromium_executable import chromium_executable
from .errors import (
    BrowserError,
    BrowserFailureMode,
    BrowserNotReadyError,
    BrowserPreconditionCondition,
    browser_no_action_verdict,
)
from .evasion import EvasionStrategy, PlaywrightStealthEvasion
from .owned_process import OwnedBrowserProcess, hold_browser_process
from .profile import Profile
from .site_health_probe import probe_response
from .site_health_records import (
    SiteHealthEvidence,
    SiteHealthStatus,
    parse_site_health_url,
)

logger = get_logger(__name__)


#: The refusal for a browser that is not available.
_BROWSER_NOT_AVAILABLE_KEY = "adapters.browser.errors.not_available"

#: The words Playwright's launch refusal uses, in either case, when the executable it would start is absent.
_MISSING_EXECUTABLE_MARKER = "executable doesn't exist"

#: How long a browser may take to close when asked. Its profile is thrown away, so nothing is lost by ending it.
_GRACEFUL_CLOSE_SECONDS: Final = 2.0

#: How long the close may still take once the browser's process has been ended.
_ENDED_CLOSE_SECONDS: Final = 3.0

#: How long a closed browser's profile removal waits for Chromium helpers to release their files.
_PROFILE_RELEASE_BUDGET_SECONDS: Final = 10.0

#: The pause between removal attempts while a helper still holds a profile file.
_PROFILE_RELEASE_POLL_SECONDS: Final = 0.05


def _browser_not_available(exc: BaseException, *, profile_name: str) -> BrowserNotReadyError | None:
    """Return the plain refusal when ``exc`` is Playwright finding no browser to launch, else ``None``."""
    if not isinstance(exc, PlaywrightError) or _MISSING_EXECUTABLE_MARKER not in exc.message.lower():
        return None
    return _browser_refusal(profile_name)


def _browser_refusal(profile_name: str) -> BrowserNotReadyError:
    """Return the plain refusal for a browser build that is not there to launch."""
    logger.error(
        "browser work refused failure_mode=%s profile=%s",
        BrowserFailureMode.BROWSER_NOT_AVAILABLE,
        profile_name,
    )
    return BrowserNotReadyError(
        "Chromium browser build is not available",
        translated_message=_BROWSER_NOT_AVAILABLE_KEY,
        precondition_verdict=browser_no_action_verdict(
            condition=BrowserPreconditionCondition.BROWSER_AVAILABLE,
            facts={"browser_available": False},
            outcome=NoRecoveryOutcome.OPERATOR_DECISION,
        ),
    )


class BrowserSession:
    """Factory and lifecycle manager for one Playwright browser context.

    A session owns at most one live browser until :meth:`close` runs. Auth
    providers use :meth:`create_context` to combine :class:`Profile` defaults,
    encrypted-session storage state, and provider-owned browser context kwargs
    such as client-certificate provisioning.
    """

    def __init__(
        self,
        playwright: Playwright,
        settings: Settings,
        profile: Profile,
        evasion_strategy: EvasionStrategy | None = None,
    ) -> None:
        """Initialize the browser session.

        Args:
            playwright: The Playwright instance.
            settings: Application configuration settings.
            profile: The :class:`Profile` carrying browser locale and timezone.
            evasion_strategy: Optional :class:`EvasionStrategy`; defaults to
                :class:`PlaywrightStealthEvasion`.
        """
        self.playwright = playwright
        self.settings = settings
        self.profile = profile
        self.evasion_strategy = evasion_strategy or PlaywrightStealthEvasion()
        self._browser: Browser | None = None
        self._browser_process: OwnedBrowserProcess | None = None
        self._open_context: BrowserContext | None = None
        self._working_directory: TemporaryDirectory[str] | None = None
        self._lifecycle_lock = asyncio.Lock()

    async def create_context(
        self,
        *,
        provisioner: BrowserContextProvisioner | None = None,
        storage_state: Mapping[str, object] | None = None,
    ) -> BrowserContext:
        """Create and configure a new Playwright BrowserContext.

        When ``provisioner`` is supplied, it injects auth-provider-specific
        ``browser.new_context(...)`` kwargs. Certificate auth uses this hook
        through
        :class:`adapters.outbound.aeat.auth.providers.CertificateContextProvisioner`;
        Cl@ve Móvil usually passes only persisted in-memory storage state.

        Args:
            provisioner: Optional :class:`BrowserContextProvisioner` used to
                decorate the new context call.
            storage_state: Optional in-memory storage state mapping passed
                directly to ``browser.new_context``.

        Returns:
            A configured BrowserContext with evasion strategies
            applied and — when ``provisioner`` is supplied — the
            provider-specific context kwargs wired through at
            construction time.

        Raises:
            BrowserError: If the browser cannot be launched, the context cannot
                be created, evasion setup fails, or this session already owns a
                live browser.
        """
        return await self._create_context(provisioner=provisioner, storage_state=storage_state, view=None)

    async def create_view_context(
        self,
        *,
        observer: ViewPageObserver,
        provisioner: BrowserContextProvisioner | None = None,
        storage_state: Mapping[str, object] | None = None,
    ) -> BrowserContext:
        """Create the context of the person-driven Sede view.

        The context is built exactly like :meth:`create_context`, from the
        same storage state and provisioner. It is a browser for a person and
        restricts nothing: no route, request guard or WebSocket or service
        worker block is installed. It is the one context that accepts
        downloads: Playwright hands a download's bytes over only through the
        browser's own transient file, which the view streams to the window and
        deletes when the transfer ends. Before it is returned, while it has no
        page, ``observer`` is attached, so it hears of every page the context
        opens and of every popup, download, file chooser and dialog. The
        observer only learns of these events; nothing is aborted or closed on
        its behalf. Every other context, and every guard Cadrumo's automated
        flows apply, is unchanged.

        Args:
            observer: The page-observer hook.
            provisioner: Optional :class:`BrowserContextProvisioner` used to
                decorate the new context call.
            storage_state: Optional in-memory storage state mapping passed
                directly to ``browser.new_context``.

        Returns:
            The BrowserContext, with no page.

        Raises:
            BrowserError: As :meth:`create_context`, including when the
                observer cannot be attached.
        """
        return await self._create_context(
            provisioner=provisioner,
            storage_state=storage_state,
            view=_ViewContextWatch(observer),
        )

    async def _create_context(
        self,
        *,
        provisioner: BrowserContextProvisioner | None,
        storage_state: Mapping[str, object] | None,
        view: _ViewContextWatch | None,
    ) -> BrowserContext:
        """Build one context in the owned browser, observed when ``view`` is set.

        The browser is launched for the first context and serves the next one
        too, once the one before it has closed.
        """
        async with self._lifecycle_lock:
            if self._open_context is not None:
                raise BrowserError(
                    "Browser session already owns a live browser",
                    failure_mode=BrowserFailureMode.SESSION_BUSY,
                    context={"profile": self.profile.name},
                    precondition_verdict=browser_no_action_verdict(
                        condition=BrowserPreconditionCondition.SESSION_AVAILABLE,
                        facts={"browser_session_available": False},
                        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
                    ),
                )
            logger.info(
                "browser context create starting profile=%s headless=%s has_proxy=%s",
                self.profile.name,
                self.settings.cadrumo_browser_headless,
                bool(self.settings.cadrumo_proxy_url),
            )
            proxy = self._build_proxy_settings()
            try:
                if self._browser is None:
                    await await_cancellation_complete(
                        self._launch_owned_chromium(proxy),
                        task_name="cadrumo-browser-launch",
                    )
                browser = self._browser
                if browser is None:
                    raise InternalInvariantError("Chromium launch completed without an owned browser")
                context_kwargs = self._build_context_kwargs(
                    storage_state=storage_state,
                    provisioner=provisioner,
                )
                if view is not None:
                    # The person's own downloads; every automated context keeps refusing them.
                    context_kwargs["accept_downloads"] = True
                context = await await_cancellation_complete(
                    self._create_playwright_context(browser, context_kwargs),
                    task_name="cadrumo-browser-context-create",
                )
                await self._apply_evasion(context)
                if view is not None:
                    # Before any page exists, so the observer hears of every page.
                    view.install(context)
                self._open_context = context
                context.on("close", self._forget_context)
                logger.info("browser context create succeeded profile=%s", self.profile.name)
                return context
            except asyncio.CancelledError as cancellation:
                await await_cancellation_complete(
                    self._close_after_context_failure(),
                    task_name="cadrumo-browser-context-cancel-cleanup",
                    cancellation=cancellation,
                )
                raise cancellation from None
            except BrowserError:
                await self._close_after_context_failure()
                raise
            except Exception as exc:
                await self._close_after_context_failure()
                logger.error(
                    "browser context preparation failed failure_mode=%s profile=%s exc_type=%s",
                    BrowserFailureMode.CONTEXT_CREATE_FAILED,
                    self.profile.name,
                    type(exc).__name__,
                    exc_info=True,
                )
                raise BrowserError(
                    "Browser context preparation failed",
                    failure_mode=BrowserFailureMode.CONTEXT_CREATE_FAILED,
                    context={"profile": self.profile.name, "cause_type": type(exc).__name__},
                    precondition_verdict=browser_no_action_verdict(
                        condition=BrowserPreconditionCondition.CONTEXT_CREATABLE,
                        facts={"browser_context_creatable": False},
                        outcome=NoRecoveryOutcome.SAFETY,
                    ),
                ) from exc

    def _build_proxy_settings(self) -> ProxySettings | None:
        """Translate the settings's proxy block into a Playwright ProxySettings record."""
        if not self.settings.cadrumo_proxy_url:
            return None
        from playwright.async_api import ProxySettings

        proxy = ProxySettings(server=self.settings.cadrumo_proxy_url)
        if self.settings.cadrumo_proxy_username and self.settings.cadrumo_proxy_password_secret is not None:
            proxy["username"] = self.settings.cadrumo_proxy_username
            proxy["password"] = self.settings.cadrumo_proxy_password_secret.get_secret_value()
        if self.settings.cadrumo_proxy_bypass:
            proxy["bypass"] = self.settings.cadrumo_proxy_bypass
        return proxy

    def _forget_context(self, context: BrowserContext) -> None:
        """Free the session for its next context once ``context`` has closed."""
        if context is self._open_context:
            self._open_context = None

    async def _launch_owned_chromium(self, proxy: ProxySettings | None) -> None:
        """Retain the browser before deferred launch cancellation can escape."""
        self._browser = await self._launch_chromium(proxy)
        self._browser_process = await hold_browser_process(self._browser)

    async def _launch_chromium(self, proxy: ProxySettings | None) -> Browser:
        """Launch Chromium with the profile's headless/proxy config; raise BrowserError on failure."""
        try:
            root = storage_path(StorageCategory.CHROMIUM_DATA, settings=self.settings)
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._working_directory = TemporaryDirectory(prefix="session-", dir=root)
            working_path = Path(self._working_directory.name).resolve()
            restrict_directory_permissions(working_path)
            (working_path / "artifacts").mkdir(mode=0o700)
            child_directories = {
                "HOME": working_path / "home",
                "USERPROFILE": working_path / "home",
                "XDG_CACHE_HOME": working_path / "xdg-cache",
                "XDG_CONFIG_HOME": working_path / "xdg-config",
                "XDG_DATA_HOME": working_path / "xdg-data",
                "XDG_STATE_HOME": working_path / "xdg-state",
                "APPDATA": working_path / "appdata-roaming",
                "LOCALAPPDATA": working_path / "appdata-local",
            }
            for directory in set(child_directories.values()):
                directory.mkdir(mode=0o700)
            temporary_root = storage_path(StorageCategory.TEMPORARY_FILES, settings=self.settings)
            temporary_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Naming the executable keeps the driver off its own browsers folder, which only
            # its process environment could move.
            executable = chromium_executable(
                playwright_browsers_root(settings=self.settings),
                headless=self.settings.cadrumo_browser_headless,
            )
            if executable is None:
                raise _browser_refusal(self.profile.name)
            child_environment: dict[str, str | float] = dict(os.environ)
            child_environment.update({name: str(path) for name, path in child_directories.items()})
            child_environment.update({name: str(temporary_root) for name in ("TEMP", "TMP", "TMPDIR")})
            # Keep the default persistent context empty. Authenticated contexts
            # are still isolated new_context calls with encrypted state inputs.
            context = await self.playwright.chromium.launch_persistent_context(
                user_data_dir=working_path / "profile",
                executable_path=executable,
                artifacts_dir=working_path / "artifacts",
                downloads_path=working_path / "artifacts",
                traces_dir=working_path / "artifacts",
                accept_downloads=False,
                headless=self.settings.cadrumo_browser_headless,
                proxy=proxy,
                env=child_environment,
            )
            browser = context.browser
            if browser is None:
                await context.close()
                raise InternalInvariantError("Chromium context has no browser owner")
            return browser
        except BrowserNotReadyError:
            raise
        except Exception as exc:
            refusal = _browser_not_available(exc, profile_name=self.profile.name)
            if refusal is not None:
                raise refusal from None
            logger.error(
                "browser launch failed failure_mode=%s profile=%s headless=%s has_proxy=%s exc_type=%s",
                BrowserFailureMode.BROWSER_LAUNCH_FAILED,
                self.profile.name,
                self.settings.cadrumo_browser_headless,
                bool(self.settings.cadrumo_proxy_url),
                type(exc).__name__,
                exc_info=True,
            )
            raise BrowserError(
                "Browser launch failed",
                failure_mode=BrowserFailureMode.BROWSER_LAUNCH_FAILED,
                context={
                    "profile": self.profile.name,
                    "headless": self.settings.cadrumo_browser_headless,
                    "has_proxy": bool(self.settings.cadrumo_proxy_url),
                    "cause_type": type(exc).__name__,
                },
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.BROWSER_LAUNCHABLE,
                    facts={"browser_launchable": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            ) from exc

    def _build_context_kwargs(
        self,
        *,
        storage_state: Mapping[str, object] | None,
        provisioner: BrowserContextProvisioner | None,
    ) -> dict[str, Any]:
        """Compose ``browser.new_context(**kwargs)`` from explicit storage and provisioner inputs.

        ``dict[str, Any]`` is the irreducible adapter shape: the dict is
        spread into ``new_context(**context_kwargs)`` whose typed kwargs
        are heterogeneous (storage_state, proxy, viewport, ...).
        Narrowing to ``object`` breaks the spread under Playwright's
        stubs; this is a third-party-API boundary where ``Any`` is the
        right type.
        """
        context_kwargs: dict[str, Any] = {
            "locale": self.profile.locale,
            "timezone_id": self.profile.timezone_id,
            # Chromium writes an attachment's bytes to its own OS-managed
            # temp folder unconditionally the moment a download starts --
            # `download.cancel()` only stops an in-flight transfer, it does
            # not retroactively un-write bytes already streamed to disk
            # before cancellation lands (measured: several hundred KB of a
            # multi-MB payload landed in a `.crdownload` file within one
            # event-loop tick of `expect_download()` yielding). Refusing
            # downloads at the context level closes that gap outright:
            # Playwright's download event still fires and `download.url` is
            # still populated (measured: both survive `accept_downloads`
            # False), but Chromium never persists a byte anywhere. No
            # production flow in this adapter reads a browser-triggered
            # download from disk -- the sole consumer,
            # `capture_submitted_file_artefact`, already re-fetches the
            # captured URL in-memory via `GuardedApiRequests` -- so this is a
            # zero-behaviour-change default project-wide
            # (sensitive-financial-data-secure-storage-only).
            "accept_downloads": False,
        }
        if self.profile.user_agent is not None and self.profile.user_agent:
            context_kwargs["user_agent"] = self.profile.user_agent
        if storage_state is not None:
            context_kwargs["storage_state"] = storage_state
        if provisioner is not None:
            context_kwargs.update(dict(provisioner.build_context_kwargs()))
        return context_kwargs

    # ADAPTER-INTERNAL-ALIAS-RATIONALE-PLAYWRIGHT-CONTEXT-KWARGS: context_kwargs
    # is Playwright's free-shape new_context payload (storage_state, certs, etc.);
    # the upstream stubs do not export a TypedDict for the assembled kwargs.
    async def _create_playwright_context(self, browser: Browser, context_kwargs: dict[str, Any]) -> BrowserContext:
        """Wrap ``browser.new_context(...)`` with the typed BrowserError envelope.

        Pops ``client_certificates`` from ``context_kwargs`` after the
        call so provider-materialised secrets stay live only for the
        exact Playwright construction boundary.
        """
        try:
            return await browser.new_context(**context_kwargs)
        except Exception as exc:
            logger.error(
                "browser context creation failed failure_mode=%s profile=%s locale=%s timezone=%s "
                "storage_state_source=%s exc_type=%s",
                BrowserFailureMode.CONTEXT_CREATE_FAILED,
                self.profile.name,
                self.profile.locale,
                self.profile.timezone_id,
                _storage_state_source(context_kwargs),
                type(exc).__name__,
                exc_info=True,
            )
            raise BrowserError(
                "Browser context creation failed",
                failure_mode=BrowserFailureMode.CONTEXT_CREATE_FAILED,
                context={
                    "profile": self.profile.name,
                    "locale": self.profile.locale,
                    "timezone_id": self.profile.timezone_id,
                    "storage_state_source": _storage_state_source(context_kwargs),
                    "cause_type": type(exc).__name__,
                },
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.CONTEXT_CREATABLE,
                    facts={
                        "browser_context_creatable": False,
                        "storage_state_supplied": "storage_state" in context_kwargs,
                        "provisioner_supplied": "client_certificates" in context_kwargs,
                    },
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            ) from exc
        finally:
            context_kwargs.pop("client_certificates", None)

    async def _apply_evasion(self, context: BrowserContext) -> None:
        """Apply the evasion strategy to ``context`` with a typed BrowserError envelope."""
        try:
            await self.evasion_strategy.apply(context)
        except Exception as exc:
            logger.error(
                "browser evasion failed failure_mode=%s profile=%s evasion_strategy=%s exc_type=%s",
                BrowserFailureMode.EVASION_FAILED,
                self.profile.name,
                type(self.evasion_strategy).__name__,
                type(exc).__name__,
                exc_info=True,
            )
            raise BrowserError(
                "Browser evasion setup failed",
                failure_mode=BrowserFailureMode.EVASION_FAILED,
                context={
                    "profile": self.profile.name,
                    "evasion_strategy": type(self.evasion_strategy).__name__,
                    "cause_type": type(exc).__name__,
                },
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.EVASION_APPLIED,
                    facts={"browser_evasion_applied": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            ) from exc

    async def close(self) -> None:
        """Close the retained Playwright browser, if any.

        Safe to call multiple times. The caller still owns any previously
        returned :class:`BrowserContext` objects and should close them before
        closing the session.
        """
        async with self._lifecycle_lock:
            await self._close_browser_locked()

    def end_browser_process(self) -> None:
        """End the exact browser process this session started, if it is still running."""
        if self._browser_process is not None and self._browser_process.end():
            logger.warning("browser process ended because it did not close in time profile=%s", self.profile.name)

    def _forget_browser(self) -> None:
        """Drop every reference to a browser that has closed."""
        self._browser = None
        self._open_context = None
        if self._browser_process is not None:
            self._browser_process.release()
            self._browser_process = None

    async def settle_after_runtime_stop(self) -> None:
        """Release session state after its owning Playwright runtime has stopped.

        The runtime owner may need to stop Playwright after a graceful browser
        close is cancelled or fails. Once that stop succeeds, no browser can
        still use this launch's profile, so discard its handle and remove the
        temporary profile directory. This method is only for that terminal
        owner path; normal callers should use :meth:`close`.
        """
        self._forget_browser()
        await self._cleanup_working_directory_once_released()

    async def navigate(self, page: Page, url: str) -> Response | None:
        """Navigate ``page`` to ``url`` and probe the response health.

        This is an additive helper; direct ``page.goto`` calls remain
        legal but bypass the health probe. Stages that have migrated
        to :meth:`navigate` gain automatic classification of AEAT
        mantenimiento banners, WAF challenges, and rate-limit
        responses as typed :class:`SiteHealthError` instances.

        Args:
            page: The Playwright :class:`Page` to navigate.
            url: The target URL.

        Returns:
            The :class:`Response` Playwright yielded for the
            navigation (may be ``None`` when Playwright skipped the
            response — e.g. cached navigations).

        Raises:
            SiteHealthError: When the parser suite classifies the response as non-OK,
                or when ``page.goto`` fails with a transport-level error
                (DNS / TCP / TLS / Playwright timeout).
            BrowserError: When reading the page content after navigation fails.
        """
        logger.info("browser navigate starting url=%s", url)
        try:
            response = await page.goto(url)
        except PlaywrightTimeoutError as exc:
            logger.warning(
                "browser navigate: timeout url=%s exc_type=%s",
                url,
                type(exc).__name__,
                exc_info=True,
            )
            raise SiteHealthError(
                status=self._build_unreachable_status(
                    url,
                    exc,
                    failure_mode=BrowserFailureMode.NAVIGATION_TIMEOUT,
                ),
            ) from exc
        except PlaywrightError as exc:
            logger.warning(
                "browser navigate: transport error url=%s exc_type=%s",
                url,
                type(exc).__name__,
                exc_info=True,
            )
            raise SiteHealthError(
                status=self._build_unreachable_status(
                    url,
                    exc,
                    failure_mode=BrowserFailureMode.NAVIGATION_TRANSPORT_ERROR,
                ),
            ) from exc

        http_status = response.status if response is not None else 599
        headers_raw = dict(response.headers) if response is not None else {}
        try:
            html = await page.content()
        except Exception as exc:
            logger.error(
                "browser navigate content read failed failure_mode=%s url=%s http_status=%s exc_type=%s",
                BrowserFailureMode.PAGE_CONTENT_FAILED,
                url,
                http_status,
                type(exc).__name__,
                exc_info=True,
            )
            raise BrowserError(
                "Navigated browser page content is unreadable",
                failure_mode=BrowserFailureMode.PAGE_CONTENT_FAILED,
                context={"url": url, "http_status": http_status, "cause_type": type(exc).__name__},
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.PAGE_CONTENT_READABLE,
                    facts={"browser_page_content_readable": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            ) from exc

        result = probe_response(
            url,
            http_status,
            headers_raw,
            html,
            rate_limit_retry_after_default=self.settings.site_health_rate_limit_retry_after_default,
        )
        if result is not None:
            logger.warning(
                "browser navigate site health failure failure_mode=%s url=%s state=%s http_status=%s markers=%s",
                BrowserFailureMode.SITE_HEALTH_NON_OK,
                url,
                result.state,
                result.evidence.http_status,
                result.evidence.detected_markers,
            )
            raise SiteHealthError(status=result)
        logger.info("browser navigate succeeded url=%s http_status=%s", url, http_status)
        return response

    @staticmethod
    def _build_unreachable_status(
        url: str,
        exc: BaseException,
        *,
        failure_mode: BrowserFailureMode,
    ) -> SiteHealthStatus:
        """Compose an UNREACHABLE :class:`SiteHealthStatus` from ``exc``.

        Args:
            url: The target URL that failed to load.
            exc: The transport-layer exception raised by Playwright.
            failure_mode: The :class:`BrowserFailureMode` variant that
                describes the kind of transport failure; embedded as a
                ``failure-mode:<value>`` marker in the returned status.

        Returns:
            A populated :class:`SiteHealthStatus` carrying state
            :attr:`SiteHealthState.UNREACHABLE`, HTTP status ``599``
            (sentinel within the bounded 100..599 range), and a
            ``transport-error:<exc-type>`` detected marker.
        """
        exc_type_name = type(exc).__name__
        return SiteHealthStatus(
            state=SiteHealthState.UNREACHABLE,
            evidence=SiteHealthEvidence(
                url=parse_site_health_url(url),
                http_status=599,
                html_fragment="",
                detected_markers=(f"failure-mode:{failure_mode.value}", f"transport-error:{exc_type_name}"),
            ),
            observed_at=now(),
        )

    async def _close_after_context_failure(self) -> None:
        """Best-effort cleanup for failed context creation paths."""
        try:
            await self._close_browser_locked()
        except BrowserError as cleanup_error:
            logger.warning(
                "failed to close partially created browser after context failure: %s",
                cleanup_error,
            )

    async def _close_browser_locked(self) -> None:
        """Close the retained browser while the lifecycle lock is held."""
        browser = self._browser
        try:
            if browser is not None:
                await self._close_within_limit(browser)
                self._forget_browser()
            await self._cleanup_working_directory_once_released()
        except Exception as exc:
            logger.warning(
                "failed to close retained browser failure_mode=%s profile=%s exc_type=%s",
                BrowserFailureMode.BROWSER_CLOSE_FAILED,
                self.profile.name,
                type(exc).__name__,
                exc_info=True,
            )
            raise BrowserError(
                "Failed to close retained browser",
                failure_mode=BrowserFailureMode.BROWSER_CLOSE_FAILED,
                context={"profile": self.profile.name, "cause_type": type(exc).__name__},
                precondition_verdict=browser_no_action_verdict(
                    condition=BrowserPreconditionCondition.BROWSER_CLOSEABLE,
                    facts={"browser_closeable": False},
                    outcome=NoRecoveryOutcome.SAFETY,
                ),
            ) from exc

    async def _close_within_limit(self, browser: Browser) -> None:
        """Ask ``browser`` to close, and end its process when it takes too long."""
        try:
            await asyncio.wait_for(browser.close(), timeout=_GRACEFUL_CLOSE_SECONDS)
        except TimeoutError:
            self.end_browser_process()
            await asyncio.wait_for(browser.close(), timeout=_ENDED_CLOSE_SECONDS)

    async def _cleanup_working_directory_once_released(self) -> None:
        """Remove this launch's temporary data, waiting for Chromium helpers to let go of it.

        Closing the browser ends its main process, but on Windows a helper
        process can keep a profile file such as ``chrome_debug.log`` open a
        moment longer, so the removal meets a sharing violation. The wait is
        bounded: a handle that outlasts it fails the close, and the directory
        stays owned for the caller's retry.
        """
        deadline = time.monotonic() + _PROFILE_RELEASE_BUDGET_SECONDS
        while True:
            try:
                self._cleanup_working_directory()
            except OSError as exc:
                if not is_windows_contention(exc) or time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(_PROFILE_RELEASE_POLL_SECONDS)
            else:
                return

    def _cleanup_working_directory(self) -> None:
        """Remove only this launch's temporary data after its browser has closed."""
        if self._working_directory is not None:
            self._working_directory.cleanup()
            self._working_directory = None


class ViewPageObserver(Protocol):
    """Page-observer hook of the Sede view context.

    :meth:`BrowserSession.create_view_context` calls it on the event loop
    that drives the context, for every page of that context, popups
    included. The calls only report: the browser keeps the page, popup,
    download, file chooser and dialog, and the observer decides what the
    person is offered. Each method must return promptly; an exception it
    raises is logged by type and changes nothing in the browser.

    Page URLs, titles, file names and dialog text are private taxpayer data.
    An observer keeps them in memory only and never logs, persists or
    journals them.
    """

    def page_opened(self, page: Page) -> None:
        """Report a page opened in the context by code, such as a provider login page."""
        ...

    def popup_opened(self, popup: Page, opener: Page) -> None:
        """Report a popup ``opener`` opened; it stays open and keeps loading."""
        ...

    def download_started(self, page: Page, download: Download) -> None:
        """Report a download ``page`` started.

        The view context accepts downloads, so Chromium writes the bytes to
        its own transient file; the observer streams them from there to the
        window and deletes the file when the transfer ends.
        """
        ...

    def file_chooser_opened(self, page: Page, file_chooser: FileChooser) -> None:
        """Report a file chooser ``page`` opened; it stays pending until the observer answers it."""
        ...

    def dialog_opened(self, page: Page, dialog: Dialog) -> None:
        """Report an alert, confirm, prompt or beforeunload dialog on ``page``.

        The dialog stays open, and the page waits, until the observer accepts
        or dismisses it.
        """
        ...


class _ViewContextWatch:
    """Attach one Sede view context to its page observer."""

    def __init__(self, observer: ViewPageObserver) -> None:
        self._observer = observer

    def install(self, context: BrowserContext) -> None:
        """Observe every page the context opens from now on."""
        context.on("page", self._on_page)

    async def _on_page(self, page: Page) -> None:
        page.on("download", lambda download: self._report("download", self._observer.download_started, page, download))
        page.on(
            "filechooser",
            lambda chooser: self._report("filechooser", self._observer.file_chooser_opened, page, chooser),
        )
        page.on("dialog", lambda dialog: self._report("dialog", self._observer.dialog_opened, page, dialog))
        # Playwright fixes a page's opener when it creates the page.
        opener = await page.opener()
        if opener is None:
            self._report("page", self._observer.page_opened, page)
        else:
            self._report("popup", self._observer.popup_opened, page, opener)

    @staticmethod
    def _report(event: str, call: Callable[..., None], *arguments: object) -> None:
        try:
            call(*arguments)
        except Exception as exc:
            logger.error("aeat view page observer failed event=%s exc_type=%s", event, type(exc).__name__)


def _storage_state_source(context_kwargs: Mapping[str, object]) -> str:
    """Describe the storage-state input without logging secret material."""
    return "inline" if "storage_state" in context_kwargs else "none"
