"""Canonical routed-browser support for offline declarations-register proofs."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast

from playwright.async_api import Route, async_playwright

from ......application.auth.session_types import AeatSession, CertificateSessionDetail
from ......application.live.filed_register_sweep import (
    FiledRegisterAnswerKind,
    FiledRegisterFailureReason,
    FiledRegisterPairAnswer,
    filed_register_answer,
)
from ......core.config import override_settings
from ......domain.calculations.registry.authority import bundled_indexed_authority
from ......domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ......tests.inventory import FIXTURES_DIR
from ..declarations import DeclaracionesRegisterSession
from ..errors import SedeNavigationError, SedeParseError

_FIXTURE_ROOT = FIXTURES_DIR / "aeat-sede"
_TOTAL_REGISTROS_RE = re.compile(r"de (\d+) en total")
_LISTITEM_RE = re.compile(r'class="[^"]*\bz-listitem\b')
_EJERCICIO_OPTION_RE = re.compile(r'class="z-comboitem-text">(\d{4})</span>')


def aeat_sede_fixture(stem: str) -> str:
    """Load one canonical synthetic Sede document."""
    return (_FIXTURE_ROOT / f"{stem}.html").read_text(encoding="utf-8")


def fixture_offered_ejercicios(stem: str) -> tuple[int, ...]:
    """Read the exercises a register document's ejercicio combobox offers, newest first."""
    offered = _EJERCICIO_OPTION_RE.findall(aeat_sede_fixture(stem))
    return tuple(sorted({int(text) for text in offered}, reverse=True))


def declared_register_total(html: str) -> int | None:
    """Read the total declared by a register document's own pager."""
    match = _TOTAL_REGISTROS_RE.search(html)
    return None if match is None else int(match.group(1))


def rendered_register_rows(html: str) -> int:
    """Count rows directly from synthetic register markup."""
    return len(_LISTITEM_RE.findall(html))


class _BulkFailure(Protocol):
    @property
    def error_type(self) -> str: ...

    @property
    def message(self) -> str: ...


def truncation_failures_naming_their_cause[FailureT: _BulkFailure](failures: Sequence[FailureT]) -> list[FailureT]:
    """Return the absorbed truncation refusals after checking each names rendered versus declared rows.

    Both numbers are read straight out of the fixture's own markup rather than
    from anything the parser computed, so the row is cross-checked against the
    page it came from and neither number is hardcoded by callers.
    """
    truncation_failures = [
        failure for failure in failures if failure.error_type in {"SedeParseError", "filed_register_incomplete_listing"}
    ]
    assert truncation_failures, f"no truncation refusal was absorbed into a failure row: {failures}"
    truncated_page = aeat_sede_fixture("declaraciones-register-form-paginated-synthetic")
    declared_total = declared_register_total(truncated_page)
    assert declared_total is not None
    rendered_rows = rendered_register_rows(truncated_page)
    assert rendered_rows < declared_total, "fixture no longer renders fewer rows than its pager declares"
    for failure in truncation_failures:
        assert str(rendered_rows) in failure.message and str(declared_total) in failure.message, (
            f"the failure row lost the rendered-versus-declared cause: {failure.message!r}"
        )
    return truncation_failures


def offline_aeat_session() -> AeatSession:
    """Build a real certificate session carrying no persisted browser state."""
    authenticated_at = datetime(filing_year_envelope().horizon, 8, 8, 9, 0, tzinfo=UTC)
    return AeatSession(
        authenticated_at=authenticated_at,
        idle_deadline=authenticated_at + timedelta(hours=8),
        storage_state_path=None,
        identity_nif="12345678Z",
        provider_detail=CertificateSessionDetail(
            certificate_thumbprint="aabbcc",
            certificate_subject="CN=test",
        ),
    )


@dataclass
class RoutedRegisterDocuments:
    """Track which deterministic documents the real browser consumed."""

    pending: list[str]
    served: list[str] = field(default_factory=list)

    async def serve(self, route: Route) -> None:
        """Fulfil every browser request locally, advancing on navigation."""
        if not route.request.is_navigation_request():
            await route.fulfill(status=204, body="")
            return
        body = self.pending.pop(0) if self.pending else self.served[-1]
        self.served.append(body)
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)


@asynccontextmanager
async def open_routed_declarations_register(
    documents: Sequence[str],
    *,
    ver_click_timeout_ms: int | None = None,
) -> AsyncGenerator[tuple[DeclaracionesRegisterSession, RoutedRegisterDocuments]]:
    """Open the real register session over locally routed deterministic HTML."""
    routed = RoutedRegisterDocuments(pending=list(documents))
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            context = await browser.new_context()
            page = await context.new_page()
            # On the context, so a page the register opens and a document it fetches stay local too.
            await context.route("**/*", routed.serve)
            settings = {
                "cadrumo_browser_form_interaction_timeout_ms": 3000,
                "cadrumo_browser_buscar_settle_ms": 50,
            }
            if ver_click_timeout_ms is not None:
                settings["cadrumo_browser_ver_click_timeout_ms"] = ver_click_timeout_ms
            with bundled_indexed_authority().operation() as authority_operation, override_settings(**settings):
                yield (
                    DeclaracionesRegisterSession(offline_aeat_session(), page, context, operation=authority_operation),
                    routed,
                )
        finally:
            await browser.close()


class RoutedFiledDataCapturePort:
    """Bind a routed concrete register to the application capture port in tests."""

    def __init__(self, register: DeclaracionesRegisterSession, *, walk_timeout_ms: int = 30_000) -> None:
        """Keep the routed register open while the application service runs."""
        self._register = register
        self._walk_timeout_ms = walk_timeout_ms

    @asynccontextmanager
    async def open_register(self, *, operation: str, **_kwargs: object):
        """Yield the already-open routed register through its application view."""
        del operation
        yield _RoutedFiledDataRegister(self._register, walk_timeout_ms=self._walk_timeout_ms)

    async def capture_source_observations(self, *args: object, **kwargs: object):
        """Reject source capture because it is outside these register-sweep proofs."""
        del args, kwargs
        raise AssertionError("routed capture tests do not exercise source capture")

    async def capture_source_observations_deferred(self, *args: object, **kwargs: object):
        """Reject staged source capture outside these register-sweep proofs."""
        del args, kwargs
        raise AssertionError("routed capture tests do not exercise staged source capture")


class _RoutedQuestions:
    """Answer a sweep's questions by walking the routed register.

    The routed pages are whole captured documents, one per load, so a question
    is answered by the walk that loads the next one rather than by a form that
    answers in place.
    """

    def __init__(self, register: DeclaracionesRegisterSession) -> None:
        self._register = register

    async def offered_modelos(self) -> tuple[str, ...]:
        """Name no offered modelo, so every planned pair is asked."""
        return ()

    async def answer(self, *, modelo: str, ejercicio: int) -> FiledRegisterPairAnswer:
        """Walk one pair and classify what the page said."""
        try:
            rows = await self._register.walk(modelo=modelo, ejercicio=ejercicio)
        except SedeParseError as exc:
            context = exc.context or {}
            return filed_register_answer(
                modelo,
                ejercicio,
                FiledRegisterAnswerKind.FAILED,
                failure_reason=FiledRegisterFailureReason.INCOMPLETE_LISTING,
                rendered_count=cast(int, context["rendered_count"]),
                declared_total=cast(int, context["declared_total"]),
            )
        except SedeNavigationError:
            return filed_register_answer(
                modelo,
                ejercicio,
                FiledRegisterAnswerKind.FAILED,
                failure_reason=FiledRegisterFailureReason.FORM_UNDRIVABLE,
            )
        return filed_register_answer(modelo, ejercicio, FiledRegisterAnswerKind.ROWS, rows=rows)


class _RoutedFiledDataRegister:
    """Expose the required timeout alongside a concrete routed register."""

    def __init__(self, register: DeclaracionesRegisterSession, *, walk_timeout_ms: int) -> None:
        """Bind the concrete register and timeout."""
        self._register = register
        self._walk_timeout_ms = walk_timeout_ms

    @property
    def walk_timeout_ms(self) -> int:
        """Return the deterministic timeout for the routed page."""
        return self._walk_timeout_ms

    @property
    def sign_in_method(self) -> str:
        """Return the routed session's sign-in method."""
        return self._register.sign_in_method

    @property
    def question_forms(self):
        """Return one form that answers a sweep by walking the routed pages."""
        return (_RoutedQuestions(self._register),)

    async def walk(self, *, modelo: str, ejercicio: int):
        """Delegate one register walk."""
        return await self._register.walk(modelo=modelo, ejercicio=ejercicio)

    async def capture_observation(self, declaration, *, artefact_sink=None):
        """Delegate one row capture."""
        return await self._register.capture_observation(declaration, artefact_sink=artefact_sink)

    async def capture_observation_deferred(self, declaration):
        """Stage routed bytes for the guarded application capture path."""
        from ..filed_data_capture_port import capture_deferred_sede_observation

        return await capture_deferred_sede_observation(self._register, declaration)


__all__ = [
    "RoutedFiledDataCapturePort",
    "RoutedRegisterDocuments",
    "aeat_sede_fixture",
    "declared_register_total",
    "offline_aeat_session",
    "open_routed_declarations_register",
    "rendered_register_rows",
]
