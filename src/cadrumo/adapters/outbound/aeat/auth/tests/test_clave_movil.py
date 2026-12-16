"""Production-direct policy, configuration, and diagnostics tests for Cl@ve Movil."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from pydantic import AnyUrl, SecretStr

from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import open_test_profile_session

from ......core.auth_provider import AuthProviderKind
from ......core.config import Settings
from ......core.i18n.render import tr
from ......core.operator_progress import OperatorProgress, operator_progress_sink
from ......domain.calculations.registry.authority import PinnedAuthorityOperation
from ......domain.calculations.registry.errors import RegistryValidationError
from ......domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ......domain.calculations.registry.remote_state_guard import RemoteOperation, assert_remote_operation_allowed
from ......tests.log_records import delivered_records
from .....persistence.storage.tests.secure_sql import isolated_runtime_profile
from ..clave_movil import ClaveMovilAuthProvider
from ..clave_movil_support import (
    ClaveMovilConfigurationError,
    auth_browser_action_policy,
    classify_identity,
    render_progress_banner,
)
from .clave_movil_support import CLAVE_SURFACE, DOMAINS, aeat_url, clave_movil_run, clave_movil_settings_for

pytestmark = [pytest.mark.unit, pytest.mark.hex_outbound_adapter, pytest.mark.usefixtures("operation")]


@pytest.fixture(autouse=True)
def _isolated_secure_session_backend(tmp_path: Path):
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="38550e03-9b84-40f7-b9ef-48b6a8693f84"):
        yield


def test_auth_browser_action_policy_allows_own_name_and_refuses_unclassified_action(tmp_path: Path) -> None:
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE="12345678Z")
    policy = auth_browser_action_policy(settings)
    action = settings.external_constants().aeat.pre303.representation_own_name_action_label

    assert (
        assert_remote_operation_allowed(
            policy,
            RemoteOperation(kind="browser_action", action=action),
        ).decision
        == "allowed"
    )
    with pytest.raises(RegistryValidationError, match="explicit read-only allow-list"):
        assert_remote_operation_allowed(
            policy,
            RemoteOperation(kind="browser_action", action="representation-gate-represented-taxpayer-continue"),
        )


def test_auth_browser_action_policy_admits_aeat_sibling_and_refuses_external_host(tmp_path: Path) -> None:
    settings = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE="12345678Z")
    policy = auth_browser_action_policy(settings)
    sibling = aeat_url(DOMAINS.www2, CLAVE_SURFACE.obtener_clave_movil_non_qr_path)

    assert (
        assert_remote_operation_allowed(
            policy,
            RemoteOperation(kind="http", method="GET", url=AnyUrl(sibling)),
        ).decision
        == "allowed"
    )
    with pytest.raises(RegistryValidationError, match="not in allowed read-only hosts"):
        assert_remote_operation_allowed(
            policy,
            RemoteOperation(kind="http", method="GET", url=AnyUrl("https://attacker.example/read/path")),
        )


@pytest.mark.parametrize(
    ("identity", "expected_kind"),
    [("12345678Z", "DNI"), ("X0001500M", "NIE"), ("K0001000B", "DNI"), ("M0001002J", "DNI")],
)
def test_identity_classification_accepts_supported_people(
    identity: str, expected_kind: str, operation: PinnedAuthorityOperation
) -> None:
    """Every natural-person document the domain recognises reaches the flow.

    The last two are the ones that did not. A ``K``/``L``/``M`` NIF is the
    number a natural person holds when they have no DNI or NIE -- a minor, or a
    foreign national whose number is not yet assigned -- and this function
    carried its own DNI and NIE regexes with no branch for it. A
    checksum-valid identifier was refused, and the message told its holder the
    identifier was not valid.

    Nothing anywhere stated that exclusion, unlike the CIF one below, which is
    why it was a copy going stale rather than a policy. Classification now comes
    from the domain, so a document the domain recognises cannot be dropped by a
    pattern here that was never updated.
    """
    assert classify_identity(identity, authority=operation) == expected_kind


def test_identity_classification_refuses_an_organisation_by_naming_what_it_is(
    operation: PinnedAuthorityOperation,
) -> None:
    """A CIF is refused for a stated reason, and the refusal says which reason.

    Cl@ve Movil authenticates a natural person, so this exclusion is a real
    policy rather than an oversight. The operator is told they supplied an
    organisation identifier and what to supply instead -- where the shape-gate
    version could only report that the value was not a DNI or NIE, which is
    also true of a typo and of an empty string.
    """
    with pytest.raises(ClaveMovilConfigurationError) as excinfo:
        classify_identity("B00015032", authority=operation)
    message = str(excinfo.value)
    assert "CIF" in message
    assert "natural person" in message


@pytest.mark.parametrize("identity", ["B00015016", ""])
def test_identity_classification_rejects_unsupported_identity(
    identity: str, operation: PinnedAuthorityOperation
) -> None:
    with pytest.raises(ClaveMovilConfigurationError, match=r"NIF|NIE|identity|CIF|empty"):
        classify_identity(identity, authority=operation)


@pytest.mark.parametrize("identity", ["12345678A", "X1234567M"])
def test_identity_classification_rejects_checksum_invalid_identity(
    identity: str, operation: PinnedAuthorityOperation
) -> None:
    """A correctly-shaped identifier with the wrong checksum letter is refused locally.

    ``12345678`` checksums to ``Z`` and ``X1234567`` to ``L``, so both values
    carry a shape the provider supports but a letter no real document does.
    The shape-only gate accepted them and deferred the failure to the live AEAT
    portal; the checksum gate refuses the operator's typo at configuration time.

    The refusal carries a ``translated_message`` key (rendered in the operator's
    output language, never an English literal) and preserves the caught identity
    error's localised detail in ``context`` rather than flattening it to
    ``str(exc)``.
    """
    with pytest.raises(ClaveMovilConfigurationError) as excinfo:
        classify_identity(identity, authority=operation)
    error = excinfo.value
    assert error.translated_message == "errors.auth.clave_movil_identity_checksum"
    resolved = tr(error.translated_message)
    assert error.translated_message not in resolved
    assert error.context is not None
    detail = error.context["detail"]
    assert isinstance(detail, str) and detail


def test_attempt_context_uses_profile_storage_and_redacts_identity_values(operation: PinnedAuthorityOperation) -> None:
    bucket_id = "25252525-2525-4252-8252-252525252525"
    with open_test_profile_session(bucket_id):
        register_minimal_profile(
            profile_id=bucket_id,
            display_name="Clave Movil Test",
            overrides={"identity.tax_id": "X0001500M"},
        )
        settings = Settings(
            cadrumo_clave_movil_dni_nie=SecretStr("X0001500M"),
            cadrumo_clave_movil_nie_soporte=SecretStr("support-marker"),
            cadrumo_clave_prefer_non_qr=True,
            cadrumo_clave_movil_timeout_ms=120_000,
        )
        context = ClaveMovilAuthProvider(settings)._attempt_context(authority=operation)

    serialized = json.dumps(context, sort_keys=True)
    assert context["auth_mode"] == "non_qr"
    assert context["identity_kind"] == "NIE"
    assert context["identity_alignment"] == "matches"
    assert context["profile_tax_id_present"] is True
    assert "X0001500M" not in serialized
    assert "support-marker" not in serialized


@pytest.mark.parametrize(
    ("non_qr", "headless", "expected_headless"),
    [(False, True, False), (False, False, False), (True, True, True), (True, False, False)],
)
def test_fresh_login_browser_mode_matches_the_authentication_flow(
    tmp_path: Path, non_qr: bool, headless: bool, expected_headless: bool, operation: PinnedAuthorityOperation
) -> None:
    """Non-QR honors headless configuration; QR retains its visible scan page."""
    configured = Settings(
        cadrumo_storage_root=tmp_path / "storage",
        cadrumo_clave_movil_dni_nie=SecretStr("12345678Z"),
        cadrumo_browser_headless=headless,
        cadrumo_clave_prefer_non_qr=non_qr,
    )
    provider = ClaveMovilAuthProvider(configured)

    fresh = provider._fresh_login_settings()

    assert configured.cadrumo_browser_headless is headless
    assert fresh.cadrumo_browser_headless is expected_headless
    assert provider._attempt_context(authority=operation)["headless"] is expected_headless


@pytest.mark.parametrize("headless", [True, False])
def test_an_unchosen_route_uses_the_app_request_and_keeps_the_headless_setting(
    tmp_path: Path, headless: bool, operation: PinnedAuthorityOperation
) -> None:
    """Without an explicit QR choice the provider never forces a visible browser."""
    configured = clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE="12345678Z").model_copy(
        update={"cadrumo_browser_headless": headless},
    )
    provider = ClaveMovilAuthProvider(configured)

    context = provider._attempt_context(authority=operation)

    assert context["auth_mode"] == "non_qr"
    assert context["prefer_non_qr"] is True
    assert provider._fresh_login_settings().cadrumo_browser_headless is headless


def test_an_explicit_qr_route_forces_a_visible_browser(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """The QR code has to be seen, so a headless setting is overridden for it."""
    configured = clave_movil_settings_for(
        tmp_path,
        CADRUMO_CLAVE_MOVIL_DNI_NIE="12345678Z",
        CADRUMO_CLAVE_PREFER_NON_QR="false",
    ).model_copy(update={"cadrumo_browser_headless": True})
    provider = ClaveMovilAuthProvider(configured)

    assert provider._attempt_context(authority=operation)["auth_mode"] == "qr"
    assert provider._fresh_login_settings().cadrumo_browser_headless is False


@pytest.mark.parametrize(
    ("identity", "configured", "available", "severity"),
    [(None, False, False, "info"), ("12345678Z", True, True, ""), ("BAD", True, False, "warning")],
)
def test_describe_reports_configuration_health(
    tmp_path: Path,
    identity: str | None,
    configured: bool,
    available: bool,
    severity: str,
    operation: PinnedAuthorityOperation,
) -> None:
    env = {} if identity is None else {"CADRUMO_CLAVE_MOVIL_DNI_NIE": identity}
    description = ClaveMovilAuthProvider(clave_movil_settings_for(tmp_path, **env)).describe(authority=operation)
    assert description.configured is configured
    assert description.available is available
    if severity:
        assert description.health_severity == severity
    if identity == "12345678Z":
        assert description.identity_nif == identity
        assert description.kind == AuthProviderKind.CLAVE_MOVIL


def test_missing_identity_refuses_public_authenticate(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    provider = ClaveMovilAuthProvider(clave_movil_settings_for(tmp_path))

    async def run(*, authority: GovernedFactSource) -> None:
        with pytest.raises(ClaveMovilConfigurationError, match=r"identity|NIF|NIE|configuration"):
            await provider.authenticate(authority=authority)

    clave_movil_run(run(authority=operation))


def test_probe_without_persisted_session_refuses_without_fresh_login(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    provider = ClaveMovilAuthProvider(
        clave_movil_settings_for(tmp_path, CADRUMO_CLAVE_MOVIL_DNI_NIE="12345678Z"),
    )

    async def run(*, authority: GovernedFactSource) -> None:
        from ......core.errors.hierarchy import AeatLoginAssertionError

        with pytest.raises(AeatLoginAssertionError, match="no persisted"):
            await provider.probe_persisted_session(authority=authority)

    clave_movil_run(run(authority=operation))


def test_render_progress_banner_routes_only_to_armed_operator_sink() -> None:
    captured: list[OperatorProgress] = []

    async def capture(progress: OperatorProgress) -> None:
        captured.append(progress)

    async def run() -> None:
        await render_progress_banner(verification_code="YLL", timeout_seconds=120, used_non_qr_fallback=True)
        assert captured == []
        with operator_progress_sink(capture):
            await render_progress_banner(verification_code="YLL", timeout_seconds=120, used_non_qr_fallback=True)
            await render_progress_banner(verification_code=None, timeout_seconds=120, used_non_qr_fallback=False)
            await render_progress_banner(
                verification_code="code: 12 34", timeout_seconds=120, used_non_qr_fallback=True
            )

    clave_movil_run(run())
    assert [(progress.notice_code, progress.display_code) for progress in captured] == [
        ("auth.clave-movil.approval-pending", "YLL"),
        ("auth.clave-movil.qr-scan-pending", None),
        # Page text outside the comparison-code shape stays in the log banner only.
        ("auth.clave-movil.approval-pending", None),
    ]
    assert "YLL" in captured[0].message
    assert captured[0].timeout_seconds == 120
    assert "Time remaining 2:00" in captured[0].render()


def test_render_progress_banner_uses_structured_log_not_stdio(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with caplog.at_level(logging.INFO, logger="cadrumo.adapters.outbound.aeat.auth.clave_movil"):
        clave_movil_run(
            render_progress_banner(
                verification_code="ABC123",
                timeout_seconds=120,
                used_non_qr_fallback=False,
            )
        )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert any("auth.waiting_banner" in record.message for record in delivered_records(caplog))
