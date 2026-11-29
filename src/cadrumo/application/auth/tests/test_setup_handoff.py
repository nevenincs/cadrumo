"""The agent gets saved-state guidance, an exact protected navigation target and the next step the facts name."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...state_projection_ports import StateProjectionReadPorts
from .. import read_operation
from ..auth_read_contracts import AUTH_READ_OPERATION_DEFINITION_ID, AuthReadProjection, AuthReadRequest, AuthReadResult
from ..certificate_secret_backend import CertificateSecretBackendFactory
from ..diagnostics_ports import AuthDiagnosticPersistencePort
from ..operator_probe_ports import OperatorProbePorts
from ..operator_scope_ports import OperatorScopePorts
from ..read_operation import AuthReadExecutor, AuthReadPorts, project_auth_read_result
from ..setup_handoff import AuthSetupHandoff, auth_setup_handoff
from ..sync_readiness import AuthSyncReadiness, AuthSyncRequirement

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_EDITOR = "cadrumo://view/profile/aeat-access"

_INCOMPLETE = AuthSyncReadiness(
    provider="clave_movil",
    route="app_request",
    requirements=(
        AuthSyncRequirement(field="identity.tax_id", satisfied=True, reason="profile_tax_id_required"),
        AuthSyncRequirement(field="auth.numero_soporte", satisfied=False, reason="nie_support_required", secret=True),
    ),
)
_COMPLETE = AuthSyncReadiness(
    provider="clave_movil",
    route="app_request",
    ready=True,
    requirements=(
        AuthSyncRequirement(field="identity.tax_id", satisfied=True, reason="profile_tax_id_required"),
        AuthSyncRequirement(field="auth.provider", satisfied=True, reason="auth_method_required"),
    ),
)


def test_setup_cannot_replace_the_saved_method_with_a_provider_override() -> None:
    with pytest.raises(ValidationError):
        AuthReadRequest(profile_id=_PROFILE, kind="setup", provider="clave_movil")
    request = AuthReadRequest(profile_id=_PROFILE, kind="setup")
    assert request.provider is None


@pytest.mark.parametrize("session_valid", [False, True], ids=["no_session", "valid_session"])
def test_a_missing_requirement_sends_the_person_to_the_access_editor_whatever_the_session(
    session_valid: bool,
) -> None:
    handoff = auth_setup_handoff(_INCOMPLETE, aeat_session_valid=session_valid)

    assert handoff.next_step == "configure_access"
    assert handoff.url == _EDITOR
    assert handoff.next_definition is None
    assert str(_PROFILE) not in handoff.url
    assert [item.field for item in handoff.missing] == ["auth.numero_soporte"]
    assert handoff.missing[0].secret
    assert handoff.missing[0].explanation not in {
        "",
        "nie_support_required",
        "auth.sync.requirement.nie_support_required",
    }
    assert {method.value for method in handoff.supported_methods} == {"clave_movil", "clave_permanente", "certificate"}
    assert "password" not in handoff.model_dump_json()


def test_a_readiness_with_no_requirements_read_is_still_configure_access() -> None:
    # Nothing was established, so nothing is ready: the person is sent to the editor, not to sign in.
    handoff = auth_setup_handoff(AuthSyncReadiness(), aeat_session_valid=False)
    assert handoff.next_step == "configure_access"
    assert handoff.url == _EDITOR
    assert handoff.missing == ()


def test_complete_access_without_a_valid_session_names_aeat_sign_in_and_no_editor() -> None:
    handoff = auth_setup_handoff(_COMPLETE, aeat_session_valid=False)

    assert handoff.next_step == "sign_in"
    assert handoff.url is None
    assert handoff.next_definition == "auth.session.acquire"
    assert handoff.missing == ()


def test_a_valid_session_needs_nothing_next() -> None:
    handoff = auth_setup_handoff(_COMPLETE, aeat_session_valid=True)

    assert handoff.next_step == "none"
    assert handoff.url is None
    assert handoff.next_definition is None
    assert handoff.missing == ()


@pytest.mark.parametrize(
    "fields",
    [
        {"next_step": "sign_in", "url": _EDITOR, "next_definition": "auth.session.acquire"},
        {"next_step": "sign_in", "url": None, "next_definition": None},
        {"next_step": "none", "url": None, "next_definition": "auth.session.acquire"},
        {"next_step": "configure_access", "url": None, "next_definition": None},
    ],
    ids=["sign_in_with_editor", "sign_in_without_operation", "none_with_operation", "configure_without_editor"],
)
def test_a_handoff_whose_step_disagrees_with_its_facts_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        AuthSetupHandoff.model_validate({"supported_methods": (), "missing": (), **fields})


def test_a_handoff_listing_a_missing_requirement_cannot_offer_sign_in() -> None:
    missing = auth_setup_handoff(_INCOMPLETE, aeat_session_valid=False).missing
    with pytest.raises(ValidationError):
        AuthSetupHandoff(
            next_step="sign_in",
            url=None,
            next_definition="auth.session.acquire",
            supported_methods=(),
            missing=missing,
        )


def test_the_local_session_fact_belongs_only_to_a_setup_read() -> None:
    with pytest.raises(ValidationError):
        AuthReadResult(profile_id=_PROFILE, kind="setup", sync_readiness=_COMPLETE)
    with pytest.raises(ValidationError):
        AuthReadResult(profile_id=_PROFILE, kind="sync_readiness", sync_readiness=_COMPLETE, aeat_session_valid=True)


class _Recorder:
    def __init__(self) -> None:
        self.effects: list[OperationEffect] = []
        self.result: BaseModel | None = None

    async def phase(self, code: str) -> None:
        assert code == "auth.local-read.execute"

    async def effect(self, effect: OperationEffect) -> None:
        self.effects.append(effect)

    async def put(self, value: BaseModel, *, written_at: object) -> str:
        del written_at
        self.result = value
        return "b" * 64


def _released_setup(
    monkeypatch: pytest.MonkeyPatch, readiness: AuthSyncReadiness, *, session_state: str
) -> AuthReadProjection:
    """Run the real setup read over stand-in saved facts, then release it through the registered projector."""
    probed: list[str] = []

    def probe(provider: str, **_kwargs: object) -> object:
        probed.append(provider)
        return SimpleNamespace(state=session_state)

    monkeypatch.setattr(read_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(read_operation, "build_auth_sync_readiness", lambda *_args, **_kwargs: readiness)
    monkeypatch.setattr(read_operation, "probe_local_session", probe)
    ports = AuthReadPorts(
        certificate_secret_backend_factory=cast(CertificateSecretBackendFactory, object()),
        operator_probe_ports=cast(OperatorProbePorts, object()),
        operator_scope_ports=cast(OperatorScopePorts, object()),
        read_ports=cast(StateProjectionReadPorts, object()),
        diagnostics_persistence=cast(AuthDiagnosticPersistencePort, object()),
    )
    identity = OperationIdentity(
        operation_id="a" * 64,
        definition_id=AUTH_READ_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
    )
    recorder = _Recorder()
    context = cast(
        OperationExecutorContext,
        SimpleNamespace(identity=identity, events=recorder, operands=recorder, authority_operation=object()),
    )
    request = OperationRequest[AuthReadRequest](
        definition_id=AUTH_READ_OPERATION_DEFINITION_ID,
        subject_ref=identity.subject_ref,
        payload=AuthReadRequest(profile_id=_PROFILE, kind="setup"),
    )

    asyncio.run(AuthReadExecutor(lambda _profile: ports).execute(request, context))

    # The session fact is the local on-disk probe of the saved method, and the read changes nothing.
    assert probed == [readiness.provider]
    assert recorder.effects == [OperationEffect.NONE]
    assert isinstance(recorder.result, AuthReadResult)
    receipt = OperationTerminalReceipt(
        identity=identity,
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=datetime(2026, 11, 29, tzinfo=UTC),
        result_ref="b" * 64,
    )
    projection = project_auth_read_result(recorder.result, receipt)
    assert isinstance(projection, AuthReadProjection)
    restored = projection.to_result()
    assert restored == recorder.result
    assert AuthReadResult.model_validate_json(restored.model_dump_json()) == restored
    return projection


@pytest.mark.parametrize(
    ("readiness", "session_state", "step", "url", "definition"),
    [
        (_INCOMPLETE, "no_session", "configure_access", _EDITOR, None),
        (_COMPLETE, "no_session", "sign_in", None, "auth.session.acquire"),
        (_COMPLETE, "expired", "sign_in", None, "auth.session.acquire"),
        (_COMPLETE, "live", "none", None, None),
    ],
    ids=["incomplete", "no_session", "expired_session", "live_session"],
)
def test_the_setup_read_serves_the_next_step_from_saved_access_and_the_local_session(
    monkeypatch: pytest.MonkeyPatch,
    readiness: AuthSyncReadiness,
    session_state: str,
    step: str,
    url: str | None,
    definition: str | None,
) -> None:
    released = _released_setup(monkeypatch, readiness, session_state=session_state)

    assert released.kind == "setup"
    assert released.aeat_session_valid is (session_state == "live")
    assert released.setup is not None
    assert released.setup.next_step == step
    assert released.setup.url == url
    assert released.setup.next_definition == definition
