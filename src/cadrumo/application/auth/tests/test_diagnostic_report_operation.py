"""Encrypted diagnostic report preparation and registered refusal contract."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, OperationAccessRequest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....core.operations import OperationFrontendProjection, profile_operation_subject
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.models import OperationIdentity, OperationRequest
from ...operations.owner import OperationExecutorContext
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operations.registry import OperationRegistry
from ...tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import diagnostic_report_operation as diagnostic_report_module
from ..diagnostic_report_operation import (
    AUTH_DIAGNOSTIC_NOT_FOUND_REFUSAL_CODE,
    AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
    AuthDiagnosticReportExecutionResult,
    AuthDiagnosticReportExecutor,
    AuthDiagnosticReportPorts,
    AuthDiagnosticReportRequest,
    build_auth_diagnostic_report_definition,
    build_auth_diagnostic_report_registration,
)
from ..diagnostics import (
    AuthDiagnosticPhoneState,
    persist_auth_diagnostic_phone_state,
    prepare_auth_diagnostic_phone_state,
)
from ..diagnostics_ports import AuthDiagnosticPersistenceRecord

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("3a3a3a3a-3a3a-4a3a-8a3a-3a3a3a3a3a3a")
_OTHER = UUID("4b4b4b4b-4b4b-4b4b-8b4b-4b4b4b4b4b4b")


class _UnusedDiagnosticFactory:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, *, bucket_id: str) -> AuthDiagnosticReportPorts:
        self.calls.append(bucket_id)
        raise AssertionError(f"unexpected execution for {bucket_id}")


class _PhaseRecorder:
    def __init__(self) -> None:
        self.phases: list[str] = []

    async def phase(self, phase_code: str) -> None:
        self.phases.append(phase_code)


class _DiagnosticPort:
    def __init__(self) -> None:
        self.saved: list[tuple[str, bytes]] = []

    def list_records(self) -> tuple[AuthDiagnosticPersistenceRecord, ...]:
        return ()

    def load_record(self, diagnostic_id: str) -> AuthDiagnosticPersistenceRecord | None:
        if diagnostic_id != "d-1":
            return None
        return AuthDiagnosticPersistenceRecord(payload=b'{"diagnostic_id":"d-1"}')

    def save_record(self, diagnostic_id: str, payload: bytes, *, written_at: datetime) -> None:
        del written_at
        self.saved.append((diagnostic_id, payload))


def test_report_prepare_is_prewrite_and_commit_preserves_canonical_phone_state() -> None:
    """A known miss writes nothing; a prepared known record writes only on commit."""
    port = _DiagnosticPort()
    assert (
        prepare_auth_diagnostic_phone_state(
            "missing", AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT.value, persistence=port
        )
        is None
    )
    prepared = prepare_auth_diagnostic_phone_state(
        "d-1", AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT.value, persistence=port
    )
    assert prepared is not None
    assert port.saved == []
    persist_auth_diagnostic_phone_state(prepared, persistence=port)
    assert port.saved[0][0] == "d-1"
    assert b"app_did_not_prompt" in port.saved[0][1]
    assert prepared.result.phone_state is AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT


def test_report_public_definition_is_a_real_human_mutation() -> None:
    """The public schema compiles with typed absence and a closed phone state."""
    factory = _UnusedDiagnosticFactory()
    definition = build_auth_diagnostic_report_definition(factory)
    registration = build_auth_diagnostic_report_registration(definition)
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    assert AUTH_DIAGNOSTIC_NOT_FOUND_REFUSAL_CODE in registry.definitions[0].refusal_detail_codes
    request = AuthDiagnosticReportRequest(
        profile_id=_PROFILE,
        diagnostic_id="d-1",
        phone_state=AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT,
    )
    assert request.phone_state.value == "app_did_not_prompt"
    assert factory.calls == []


_PIN = cast(PinnedAuthorityOperation, object())
_PERIOD = Period.from_year_and_code(2026, "1T")


def _report_registry() -> OperationRegistry:
    definition = build_auth_diagnostic_report_definition(_UnusedDiagnosticFactory())
    return OperationRegistry(
        definitions=(definition,), public_registrations=(build_auth_diagnostic_report_registration(definition),)
    )


def _report_request() -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=AuthDiagnosticReportRequest(
            profile_id=_PROFILE, diagnostic_id="d-1", phone_state=AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT
        ),
    )


def _submitted(
    *,
    profile_id: UUID = _PROFILE,
    definition_id: str = AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
    action: AccessAction = AccessAction.SUBMIT,
    periods: frozenset[Period] = frozenset(),
) -> OperationAccessRequest:
    return OperationAccessRequest(
        profile_id=profile_id,
        definition_id=definition_id,
        action=action,
        frontend=OperationFrontendProjection.CLI,
        periods=periods,
        period_independent=not periods,
        destination_id=uuid4(),
    )


def _report_context(
    registry: OperationRegistry, action: AccessAction, *, frontend: OperationFrontendProjection
) -> OperationAccessContext:
    return OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=action,
        frontend=frontend,
        contract=registry.lookup_public_contract(AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID),
        published_authority=Availability.AVAILABLE,
        admitted_request=_submitted(),
    )


@pytest.mark.parametrize("action", [AccessAction.OBSERVE, AccessAction.RESULT, AccessAction.COMMIT])
def test_report_replay_from_a_fresh_session_binds_the_admission_not_its_origin(action: AccessAction) -> None:
    """A later session has a new destination and frontend; profile, definition, action and scope still bind."""
    registry = _report_registry()
    request = _report_request()
    fresh = _report_context(registry, action, frontend=OperationFrontendProjection.TUI)
    assert fresh.admitted_request is not None and fresh.admitted_request.destination_id != fresh.destination_id

    resolved = resolve_operation_access(registry=registry, request=request, context=fresh)

    assert resolved.request.destination_id == fresh.destination_id
    assert resolved.request.frontend is OperationFrontendProjection.TUI
    assert (action is AccessAction.COMMIT) is not bool(resolved.policy.disclosures)
    assert all(item.destination_id == fresh.destination_id for item in resolved.policy.disclosures)
    for foreign in (
        _submitted(profile_id=_OTHER),
        _submitted(definition_id="auth.diagnostics.other"),
        _submitted(action=AccessAction.START),
        _submitted(periods=frozenset({_PERIOD})),
    ):
        with pytest.raises(ProfileAccessRefusedError) as refused:
            resolve_operation_access(
                registry=registry,
                request=request,
                context=replace(fresh, admitted_request=foreign, authority_operation=_PIN),
            )
        assert refused.value.reason is AccessDenialCode.OPERATION_UNAVAILABLE


@pytest.mark.parametrize("action", [AccessAction.SUBMIT, AccessAction.START])
def test_report_entry_actions_need_held_authority_even_with_a_matching_admission(action: AccessAction) -> None:
    registry = _report_registry()
    request = _report_request()
    context = _report_context(registry, action, frontend=OperationFrontendProjection.CLI)

    with pytest.raises(ProfileAccessRefusedError) as refused:
        resolve_operation_access(registry=registry, request=request, context=context)

    assert refused.value.reason is AccessDenialCode.OPERATION_UNAVAILABLE
    held = replace(context, authority_operation=_PIN)
    assert resolve_operation_access(registry=registry, request=request, context=held).request.action is action


@pytest.mark.parametrize("mismatch", ["request_subject", "context_definition", "context_subject"])
def test_report_executor_refuses_identity_mismatch_before_profile_access_or_work(
    monkeypatch: pytest.MonkeyPatch, mismatch: str
) -> None:
    """The real executor refuses all three identity mismatches before protected work."""
    expected_subject = profile_operation_subject(str(_PROFILE))
    other_subject = profile_operation_subject(str(_OTHER))
    request_subject = other_subject if mismatch == "request_subject" else expected_subject
    context_definition = (
        "auth.diagnostics.other" if mismatch == "context_definition" else AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID
    )
    context_subject = other_subject if mismatch == "context_subject" else request_subject
    request = OperationRequest[AuthDiagnosticReportRequest](
        definition_id=AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
        subject_ref=request_subject,
        payload=AuthDiagnosticReportRequest(
            profile_id=_PROFILE,
            diagnostic_id="d-1",
            phone_state=AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT,
        ),
    )
    events = _PhaseRecorder()
    context = SimpleNamespace(
        identity=OperationIdentity(
            operation_id="b" * 64,
            definition_id=context_definition,
            subject_ref=context_subject,
        ),
        events=events,
    )
    active_profile_lookups: list[None] = []
    factory = _UnusedDiagnosticFactory()

    def active_profile_must_not_be_read() -> str:
        active_profile_lookups.append(None)
        raise AssertionError("identity refusal must precede the active-profile lookup")

    monkeypatch.setattr(diagnostic_report_module, "require_active_bucket_id", active_profile_must_not_be_read)

    with pytest.raises(ProfileAccessRefusedError) as refused:
        asyncio.run(AuthDiagnosticReportExecutor(factory).execute(request, cast(OperationExecutorContext, context)))

    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    assert active_profile_lookups == []
    assert events.phases == []
    assert factory.calls == []


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_missing_record_is_refused_with_its_sentence_in_the_request_language(
    monkeypatch: pytest.MonkeyPatch, language: OutputLanguage
) -> None:
    """The absence refusal carries the registered sentence, said in the request's language."""
    port = _DiagnosticPort()
    operands = RecordingOperands("e" * 64)
    monkeypatch.setattr(diagnostic_report_module, "require_active_bucket_id", lambda: str(_PROFILE))
    request = OperationRequest[AuthDiagnosticReportRequest](
        definition_id=AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=AuthDiagnosticReportRequest(
            profile_id=_PROFILE,
            diagnostic_id="missing",
            phone_state=AuthDiagnosticPhoneState.APP_DID_NOT_PROMPT,
            output_language=language,
        ),
    )
    context = executor_context(
        AUTH_DIAGNOSTIC_REPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=cast(PinnedAuthorityOperation, object()),
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    outcome = asyncio.run(
        AuthDiagnosticReportExecutor(
            lambda *, bucket_id: AuthDiagnosticReportPorts(bucket_id=bucket_id, persistence=port)
        ).execute(request, context)
    )

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == AUTH_DIAGNOSTIC_NOT_FOUND_REFUSAL_CODE
    stored = operands.stored[0]
    assert isinstance(stored, AuthDiagnosticReportExecutionResult)
    assert stored.projection.refusal_words_language is language
    assert stored.projection.refusal_words == tr(
        "cli.config.auth.diagnostics.not_found", locale=language.value, diagnostic_id="missing"
    )
    assert port.saved == []
