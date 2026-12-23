"""Public-provider lifecycle tests over real HTTP and Playwright resources."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr

from ......application.auth.diagnostics import load_auth_diagnostic
from ......application.auth.protocols import BrowserSessionFactoryPort, BrowserSessionPort
from ......application.auth.providers import AuthProvider
from ......application.auth.session_types import (
    AeatSession,
    CertificateSessionDetail,
    ClaveMovilLoginAssertionDetail,
    ClaveMovilSessionDetail,
)
from ......application.auth_credentials import unnamed_certificate_credentials
from ......application.live.errors import LiveIvaAcquisitionFailureMode
from ......core.async_cleanup import AsyncResourceCleanupError
from ......core.auth_provider import AuthProviderKind
from ......core.auth_session_keys import aeat_auth_session_storage_state_path
from ......core.config import Settings
from ......core.config_support import AEAT_CERTIFICATE_PROTECTED_URL
from ......core.errors.error_codes import ErrorCategory, get_registered_error_code
from ......core.errors.hierarchy import AeatLoginAssertionError, AuthError
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from .....persistence.profile.auth_diagnostics import build_auth_diagnostic_persistence
from .....persistence.storage.tests.secure_sql import isolated_runtime_profile
from ...browser.tests.real_http_boundary import LocalHttpBoundary, opened_http_boundary, real_browser_factory
from ...tests.process_support import wait_for_task_readiness
from .. import session_store as session_store
from ..authenticator import AEAT_SESSION_IDLE_TTL
from ..clave_movil import ClaveMovilAuthProvider
from ..clave_movil_metadata import ClaveMovilSessionMetadata
from ..clave_movil_support import (
    ClaveMovilApprovalNotReceivedError,
    ClaveMovilApprovalTimeoutError,
    ClaveMovilFailureMode,
)
from ..clave_permanente import ClavePermanenteAuthProvider
from ..clave_permanente_metadata import ClavePermanenteSessionMetadata
from ..clave_permanente_support import ClavePermanenteFailureMode
from ..provider_selection import select_provider
from .auth_fixtures import CERTIFICATE_INPUT
from .authenticator_support import build_bundle
from .clave_movil_support import CLAVE_SURFACE

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]

_IDENTITY = "12345678Z"


def auth_provider_real_lifecycle_settings(tmp_path: Path, kind: AuthProviderKind) -> Settings:
    values: dict[str, object] = {
        "cadrumo_storage_root": tmp_path / "storage",
        "cadrumo_browser_close_timeout_ms": 15_000,
    }
    if kind is AuthProviderKind.CERTIFICATE:
        values.update(
            cadrumo_certificate_path=build_bundle(tmp_path),
            cadrumo_certificate_password_secret=SecretStr(CERTIFICATE_INPUT),
        )
    elif kind is AuthProviderKind.CLAVE_MOVIL:
        values["cadrumo_clave_movil_dni_nie"] = SecretStr(_IDENTITY)
    else:
        values.update(
            cadrumo_clave_permanente_dni_nie=SecretStr(_IDENTITY),
            cadrumo_clave_permanente_password=SecretStr(CERTIFICATE_INPUT),
        )
    return Settings.model_validate(values)


def seed_clave_state(
    kind: AuthProviderKind, *, bucket_id: str, landing_url: str | None = AEAT_CERTIFICATE_PROTECTED_URL
) -> None:
    current = datetime.now(UTC)
    storage_state: dict[str, object] = {"cookies": [], "origins": []}
    storage_sha256 = session_store.storage_state_sha256(storage_state)
    if kind is AuthProviderKind.CLAVE_MOVIL:
        suffix = "clave-movil-storage"
        metadata = ClaveMovilSessionMetadata(
            identity_nif=_IDENTITY,
            authenticated_at=current,
            idle_deadline=current + timedelta(hours=1),
            storage_state_sha256=storage_sha256,
            landing_url=landing_url,
        )
    else:
        suffix = "clave-permanente-storage"
        metadata = ClavePermanenteSessionMetadata(
            identity_nif=_IDENTITY,
            authenticated_at=current,
            idle_deadline=current + timedelta(hours=1),
            storage_state_sha256=storage_sha256,
            landing_url=landing_url,
        )
    session_store.save(
        aeat_auth_session_storage_state_path(bucket_id, suffix),
        storage_state=storage_state,
        metadata=metadata.model_dump(mode="json"),
    )


async def active_provider(
    kind: AuthProviderKind,
    *,
    boundary: LocalHttpBoundary,
    tmp_path: Path,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> tuple[AuthProvider, AeatSession]:
    settings = auth_provider_real_lifecycle_settings(tmp_path, kind)
    if kind is not AuthProviderKind.CERTIFICATE:
        seed_clave_state(kind, bucket_id=bucket_id)
    provider = select_provider(
        kind,
        settings=settings,
        browser_session_factory=real_browser_factory(
            boundary=boundary,
            profile_name=f"public-{kind.value}",
        ),
        certificate_credentials=(
            unnamed_certificate_credentials(settings) if kind is AuthProviderKind.CERTIFICATE else None
        ),
    )
    return provider, await provider.authenticate(authority=operation)


def _wrong_provider_session(kind: AuthProviderKind, active: AeatSession) -> AeatSession:
    detail = (
        ClaveMovilSessionDetail(dni_nie=_IDENTITY)
        if kind is AuthProviderKind.CERTIFICATE
        else CertificateSessionDetail(
            certificate_thumbprint="wrong-provider-thumbprint",
            certificate_subject="CN=WRONG PROVIDER,SERIALNUMBER=12345678Z",
        )
    )
    return AeatSession(
        authenticated_at=active.authenticated_at,
        idle_deadline=active.authenticated_at + AEAT_SESSION_IDLE_TTL,
        storage_state_path=active.storage_state_path,
        identity_nif=active.identity_nif,
        provider_detail=detail,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(AuthProviderKind))
async def test_public_verify_rejects_copied_and_wrong_provider_sessions(
    tmp_path: Path, kind: AuthProviderKind, operation: PinnedAuthorityOperation
) -> None:
    """Every provider binds verification to its exact retained session object."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a070"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            provider, active = await active_provider(
                kind,
                boundary=boundary,
                tmp_path=tmp_path,
                bucket_id=bucket_id,
                operation=operation,
            )
            try:
                with pytest.raises(AeatLoginAssertionError, match="exact active"):
                    await provider.verify(active.model_copy(), authority=operation)
                with pytest.raises(AeatLoginAssertionError, match="exact active"):
                    await provider.verify(_wrong_provider_session(kind, active), authority=operation)
            finally:
                await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(AuthProviderKind))
async def test_public_close_waits_for_real_inflight_verification(
    tmp_path: Path, kind: AuthProviderKind, operation: PinnedAuthorityOperation
) -> None:
    """Provider close cannot tear down a real context under active navigation."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a080"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            provider, active = await active_provider(
                kind,
                boundary=boundary,
                tmp_path=tmp_path,
                bucket_id=bucket_id,
                operation=operation,
            )
            # The completion budget is derived from the SUT's OWN configured
            # timeouts, not a magic constant: once released, the verify probe
            # navigation is bounded by the navigation timeout and close() tears
            # down the real browser under the browser-close timeout. Budgeting
            # the sum (plus margin) means a test-side timeout can only fire when
            # the authenticator breaches its own guards (a genuine hang) — never
            # because real chromium teardown was merely slow under contention,
            # which a fixed 10s budget (shorter than the 15s close budget alone)
            # flaked on.
            sut = auth_provider_real_lifecycle_settings(tmp_path, kind)
            completion_budget_s = (
                sut.cadrumo_browser_navigation_timeout_ms + sut.cadrumo_browser_close_timeout_ms
            ) / 1000 + 5.0
            # Readiness cannot expire before the provider's own navigation
            # guard: Chromium may still be starting that navigation under load.
            readiness_budget_s = sut.cadrumo_browser_navigation_timeout_ms / 1000 + 5.0
            boundary.configure("blocking")
            verify_task = asyncio.create_task(provider.verify(active, authority=operation))
            pending_tasks: list[asyncio.Task[object]] = [verify_task]
            try:
                await wait_for_task_readiness(
                    boundary.wait_until_blocked(timeout_seconds=readiness_budget_s),
                    verify_task,
                    after="blocked provider verification",
                    timeout_seconds=readiness_budget_s,
                )
                close_task = asyncio.create_task(provider.close())
                pending_tasks.append(close_task)
                await asyncio.sleep(0.1)
                assert not close_task.done()
                boundary.release_request.set()
                assertion = await asyncio.wait_for(verify_task, timeout=completion_budget_s)
                await asyncio.wait_for(close_task, timeout=completion_budget_s)
            finally:
                boundary.release_request.set()
                for task in pending_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*pending_tasks, return_exceptions=True)
                await provider.close()

    assert assertion.is_valid is True


@pytest.mark.asyncio
async def test_retryable_cleanup_error_closes_a_real_provider_owner(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The central retry surface retains and closes a real provider graph."""
    kind = AuthProviderKind.CERTIFICATE
    bucket_id = "1f6b0000-0000-4000-8000-00000000a010"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            provider, _active = await active_provider(
                kind,
                boundary=boundary,
                tmp_path=tmp_path,
                bucket_id=bucket_id,
                operation=operation,
            )
            cleanup_error = AsyncResourceCleanupError(
                (provider,),
                (RuntimeError("prior close attempt failed"),),
                retry_task_name="test-real-provider-cleanup-retry",
                close_attempts=2,
            )

            await cleanup_error.retry_cleanup()
            await provider.close()


@pytest.mark.asyncio
async def test_clave_movil_public_authenticate_refuses_real_pending_petition_page(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Fresh Cl@ve Movil fails fast on AEAT's pending-request response."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a020"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-movil-pending")
            settings = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_MOVIL)
            provider = select_provider(
                AuthProviderKind.CLAVE_MOVIL,
                settings=settings,
                browser_session_factory=real_browser_factory(
                    boundary=boundary,
                    profile_name="clave-movil-pending",
                ),
            )
            try:
                with pytest.raises(ClaveMovilApprovalTimeoutError) as raised:
                    await provider.authenticate(authority=operation)
            finally:
                await provider.close()

    assert raised.value.failure_mode == ClaveMovilFailureMode.PENDING_PETITION_BLOCKED.value
    assert raised.value.context is not None
    assert raised.value.context["diagnostic_id"]
    registered = get_registered_error_code(raised.value)
    assert registered.category is ErrorCategory.AUTH


@pytest.mark.asyncio
async def test_clave_movil_public_authenticate_refuses_when_phone_approval_never_arrives(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """An approval window that elapses on AEAT's waiting page is an operator refusal, not a fault."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a090"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-movil-approval-never-arrives")
            settings = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_MOVIL).model_copy(
                update={"cadrumo_clave_movil_timeout_ms": 1_000}
            )
            provider = select_provider(
                AuthProviderKind.CLAVE_MOVIL,
                settings=settings,
                browser_session_factory=real_browser_factory(
                    boundary=boundary,
                    profile_name="clave-movil-approval-never-arrives",
                ),
            )
            try:
                with pytest.raises(ClaveMovilApprovalTimeoutError) as raised:
                    await provider.authenticate(authority=operation)
            finally:
                await provider.close()

    assert type(raised.value) is ClaveMovilApprovalNotReceivedError
    assert raised.value.failure_mode == ClaveMovilFailureMode.AUTH_COMPLETION_TIMEOUT.value
    assert raised.value.live_iva_failure_mode is LiveIvaAcquisitionFailureMode.OPERATOR_TIMEOUT
    assert raised.value.context is not None
    assert raised.value.context["verification_code_present"] is True
    registered = get_registered_error_code(raised.value)
    assert registered.category is ErrorCategory.REFUSED


def _counted_real_browser_factory(
    boundary: LocalHttpBoundary, opened: list[BrowserSessionPort]
) -> BrowserSessionFactoryPort:
    factory = real_browser_factory(boundary=boundary, profile_name="refused-probe")

    async def counted(settings: Settings) -> BrowserSessionPort:
        session = await factory(settings)
        opened.append(session)
        return session

    return counted


def _selector_visits(boundary: LocalHttpBoundary) -> int:
    """Count the pages asked of the Cl@ve selector, where a refused stored session ends up."""
    return sum(CLAVE_SURFACE.selector_access_path_marker in url for url in boundary.requested_urls)


@pytest.mark.asyncio
async def test_clave_movil_signs_in_after_its_refused_probe_without_trying_the_stored_session_again(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The login goes on in the browser the probe opened, and asks nothing more of the stored session."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a091"
    opened: list[BrowserSessionPort] = []
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-movil-approval-never-arrives")
            settings = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_MOVIL).model_copy(
                update={"cadrumo_clave_movil_timeout_ms": 1_000}
            )
            seed_clave_state(AuthProviderKind.CLAVE_MOVIL, bucket_id=bucket_id, landing_url=None)
            provider = ClaveMovilAuthProvider(
                settings, browser_session_factory=_counted_real_browser_factory(boundary, opened)
            )
            try:
                _session, assertion = await provider.probe_persisted_session(authority=operation)
                assert not assertion.is_valid
                assert _selector_visits(boundary) == 1

                with pytest.raises(ClaveMovilApprovalTimeoutError):
                    await provider.sign_in_after_refused_probe(authority=operation)

                assert _selector_visits(boundary) == 2, "the login visits the selector once, and nothing else does"
            finally:
                await provider.close()
        assert not session_store.exists(aeat_auth_session_storage_state_path(bucket_id, "clave-movil-storage"))

    assert len(opened) == 1


@pytest.mark.asyncio
async def test_clave_permanente_signs_in_after_its_refused_probe(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """A refused stored session is replaced by the new login's, in one provider."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a092"
    path = aeat_auth_session_storage_state_path(bucket_id, "clave-permanente-storage")
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-permanente-success")
            seed_clave_state(AuthProviderKind.CLAVE_PERMANENTE, bucket_id=bucket_id, landing_url=None)
            refused = session_store.load(path)
            assert refused is not None
            provider = ClavePermanenteAuthProvider(
                auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_PERMANENTE),
                browser_session_factory=_counted_real_browser_factory(boundary, []),
            )
            try:
                with pytest.raises(AeatLoginAssertionError):
                    await provider.probe_persisted_session(authority=operation)
                session = await provider.sign_in_after_refused_probe(authority=operation)
            finally:
                await provider.close()
        stored = session_store.load(path)

    assert session.provider_kind is AuthProviderKind.CLAVE_PERMANENTE
    assert stored is not None
    assert stored.storage_state_sha256 != refused.storage_state_sha256


@pytest.mark.asyncio
async def test_clave_movil_public_verify_drives_real_own_name_representation_gate(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """An explicit target uses the selector and only own-name representation."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a030"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            provider, active = await active_provider(
                AuthProviderKind.CLAVE_MOVIL,
                boundary=boundary,
                tmp_path=tmp_path,
                bucket_id=bucket_id,
                operation=operation,
            )
            external = Settings.external_constants()
            target_url = f"{external.aeat.domains.www1}{external.aeat.pre303.presentation_service_path}"
            boundary.configure("clave-movil-representation")
            try:
                assert isinstance(provider, ClaveMovilAuthProvider)
                assertion = await provider.verify_for_target(active, target_url=target_url, authority=operation)
            finally:
                await provider.close()

    assert assertion.is_valid is True
    assert isinstance(assertion.assertion_detail, ClaveMovilLoginAssertionDetail)
    assert assertion.assertion_detail.landing_url is not None
    assert assertion.assertion_detail.landing_url.startswith(target_url)


@pytest.mark.asyncio
async def test_authenticated_representation_landing_records_phone_acceptance_without_operator_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """A real browser transition after Cl@ve is the phone-state authority."""
    from cadrumo.adapters.outbound.aeat.auth import clave_movil

    # The real HTTP/browser fixture renders QR pages headlessly in CI; desktop
    # refusal is exercised separately at the presentation boundary.
    monkeypatch.setattr(clave_movil, "interactive_desktop_available", lambda: True)
    bucket_id = "1f6b0000-0000-4000-8000-00000000a040"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-movil-representation-missing")
            settings_values = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_MOVIL).model_dump()
            settings_values["cadrumo_clave_prefer_non_qr"] = False
            settings = Settings.model_validate(settings_values)
            provider = select_provider(
                AuthProviderKind.CLAVE_MOVIL,
                settings=settings,
                browser_session_factory=real_browser_factory(
                    boundary=boundary,
                    profile_name="clave-movil-representation-diagnostic",
                ),
            )
            external = Settings.external_constants()
            target_url = f"{external.aeat.domains.www1}{external.aeat.pre303.presentation_service_path}"
            try:
                with pytest.raises(AeatLoginAssertionError) as raised:
                    assert isinstance(provider, ClaveMovilAuthProvider)
                    await provider.authenticate_for_target(target_url=target_url, authority=operation)
            finally:
                await provider.close()

        assert raised.value.context is not None
        diagnostic_id = raised.value.context["diagnostic_id"]
        assert isinstance(diagnostic_id, str)
        detail = load_auth_diagnostic(diagnostic_id, persistence=build_auth_diagnostic_persistence())

    assert detail is not None
    assert detail.phone_state == "app_prompted_and_accepted"
    assert detail.phone_state_source == "aeat_authenticated_landing"
    assert detail.phone_state_observed_at is not None
    assert detail.phone_state_reported_at is None
    assert detail.operator_report_verdict is None


@pytest.mark.asyncio
async def test_clave_permanente_public_fresh_authenticate_persists_real_browser_state(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Fresh Permanente login drives real form controls and encrypted persistence."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a050"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-permanente-success")
            settings = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_PERMANENTE)
            provider = select_provider(
                AuthProviderKind.CLAVE_PERMANENTE,
                settings=settings,
                browser_session_factory=real_browser_factory(
                    boundary=boundary,
                    profile_name="clave-permanente-fresh",
                ),
            )
            try:
                session = await provider.authenticate(authority=operation)
            finally:
                await provider.close()
        persisted = session_store.load(
            aeat_auth_session_storage_state_path(bucket_id, "clave-permanente-storage"),
        )

    assert session.provider_kind is AuthProviderKind.CLAVE_PERMANENTE
    assert persisted is not None
    cookies = persisted.storage_state.get("cookies")
    assert isinstance(cookies, list)
    assert any(isinstance(cookie, dict) and cookie.get("name") == "AEAT_SESSION" for cookie in cookies)


@pytest.mark.asyncio
async def test_clave_permanente_public_authenticate_classifies_real_invalid_credentials_page(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """Rendered IdP refusal maps to the closed production failure taxonomy."""
    bucket_id = "1f6b0000-0000-4000-8000-00000000a060"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=bucket_id):
        async with opened_http_boundary() as boundary:
            boundary.configure("clave-permanente-invalid")
            settings = auth_provider_real_lifecycle_settings(tmp_path, AuthProviderKind.CLAVE_PERMANENTE)
            provider = select_provider(
                AuthProviderKind.CLAVE_PERMANENTE,
                settings=settings,
                browser_session_factory=real_browser_factory(
                    boundary=boundary,
                    profile_name="clave-permanente-invalid",
                ),
            )
            try:
                with pytest.raises(AuthError) as raised:
                    await provider.authenticate(authority=operation)
            finally:
                await provider.close()

    assert raised.value.context is not None
    assert raised.value.context["failure_mode"] == ClavePermanenteFailureMode.INVALID_CREDENTIALS.value
