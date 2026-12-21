"""A live AEAT read reuses the profile's stored session before it ever signs in.

The central session writer proves a stored session through the provider's own
probe, which never asks the person anything, and starts a sign-in only when no
proof succeeds. That sign-in is announced to the operation's observers, so the
operation names it for as long as it waits. The provider is a double at the
provider-selection seam; the profile, its custody and the session writer are
the real ones, and nothing reaches AEAT.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import keyring
import pytest
from pydantic import SecretStr

from cadrumo.adapters.persistence.profile.tests.profile_registration import live_clave_movil_profile_scope
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.auth import sessions
from cadrumo.application.auth.protocols import BrowserSessionPort
from cadrumo.application.auth.session_types import (
    AeatLoginAssertion,
    AeatSession,
    ClaveMovilLoginAssertionDetail,
    ClaveMovilSessionDetail,
)
from cadrumo.application.auth.sessions import AuthenticatedAeatSessionResult, ensure_authenticated_aeat_session
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.config import Settings, load_settings, override_settings
from cadrumo.core.operator_progress import OperatorProgress, operator_progress_sink
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_TAX_ID = "12345678Z"
_CERTIFICATE_SECRET_BACKEND_FACTORY = InMemoryCertificateSecretBackendFactory()


def _session() -> AeatSession:
    signed_in_at = datetime.now(UTC).replace(microsecond=0)
    return AeatSession(
        authenticated_at=signed_in_at,
        idle_deadline=signed_in_at + timedelta(minutes=15),
        storage_state_path=None,
        identity_nif=_TAX_ID,
        provider_detail=ClaveMovilSessionDetail(dni_nie=_TAX_ID),
    )


def _assertion(*, valid: bool) -> AeatLoginAssertion:
    return AeatLoginAssertion(
        target_url="https://www6.agenciatributaria.gob.es/wlpl/TEWV-CORE/ResumenVlt",
        is_valid=valid,
        identity_nif=_TAX_ID,
        status_code=200,
        elapsed_ms=1,
        attempted_at=datetime.now(UTC),
        assertion_detail=ClaveMovilLoginAssertionDetail(session_cookie_present=valid),
    )


class _ClaveMovilProvider:
    """Provider double recording whether a probe or a sign-in ran."""

    kind = AuthProviderKind.CLAVE_MOVIL

    def __init__(self, calls: list[str], *, stored_session_valid: bool) -> None:
        self._calls = calls
        self._stored_session_valid = stored_session_valid

    async def probe_persisted_session(
        self, *, target_url: str | None = None, authority: GovernedFactSource
    ) -> tuple[AeatSession, AeatLoginAssertion]:
        del target_url, authority
        self._calls.append("probe")
        return _session(), _assertion(valid=self._stored_session_valid)

    async def authenticate_for_target(
        self, *, target_url: str | None = None, authority: GovernedFactSource
    ) -> AeatSession:
        del target_url, authority
        self._calls.append("sign-in")
        return _session()

    async def verify_for_target(
        self, session: AeatSession, *, target_url: str | None = None, authority: GovernedFactSource
    ) -> AeatLoginAssertion:
        del session, target_url, authority
        self._calls.append("verify")
        return _assertion(valid=True)

    async def close(self) -> None:
        return None


def _ensure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stored_session_valid: bool
) -> tuple[AuthenticatedAeatSessionResult, list[str], list[OperatorProgress]]:
    calls: list[str] = []
    announced: list[OperatorProgress] = []

    def select_provider(kind: AuthProviderKind, **_: object) -> _ClaveMovilProvider:
        assert kind is AuthProviderKind.CLAVE_MOVIL
        return _ClaveMovilProvider(calls, stored_session_valid=stored_session_valid)

    async def announce(progress: OperatorProgress) -> None:
        announced.append(progress)

    async def refuse_browser(settings: Settings) -> BrowserSessionPort:
        del settings
        raise AssertionError("the provider double owns the browser")

    monkeypatch.setattr(sessions, "select_provider", select_provider)
    operator_scope_ports = build_operator_scope_ports()
    ambient_keyring = keyring.get_keyring()
    with (
        override_settings(
            cadrumo_clave_movil_dni_nie=SecretStr(_TAX_ID),
            cadrumo_clave_movil_dni_fecha=f"{_HORIZON + 4}-01-01",
            cadrumo_clave_movil_nie_soporte=None,
            cadrumo_auth_provider=None,
        ),
        live_clave_movil_profile_scope(tmp_path / "live-tests"),
        bundled_indexed_authority().operation() as operation,
        operator_progress_sink(announce),
    ):
        result = asyncio.run(
            ensure_authenticated_aeat_session(
                load_settings(),
                certificate_secret_backend_factory=_CERTIFICATE_SECRET_BACKEND_FACTORY,
                browser_session_factory=refuse_browser,
                operation="live-session-reuse-proof",
                operator_scope_ports=operator_scope_ports,
                profile_decode_context=operation.profile_decode_context(),
                authority_operation=operation,
            )
        )
    assert keyring.get_keyring() is ambient_keyring
    return result, calls, announced


def test_a_valid_stored_session_is_reused_without_any_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, calls, announced = _ensure(tmp_path, monkeypatch, stored_session_valid=True)

    assert result.reused_persisted_session is True
    assert result.provider_kind is AuthProviderKind.CLAVE_MOVIL
    assert calls == ["probe"]
    assert announced == []


def test_a_sign_in_runs_only_after_both_proofs_fail_and_is_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, calls, announced = _ensure(tmp_path, monkeypatch, stored_session_valid=False)

    assert result.reused_persisted_session is False
    assert calls == ["probe", "probe", "sign-in", "verify"]
    assert [(progress.notice_code, progress.aeat_sign_in) for progress in announced] == [
        ("auth.clave-movil.sign-in-started", "started"),
        ("auth.clave-movil.sign-in-finished", "finished"),
    ]
