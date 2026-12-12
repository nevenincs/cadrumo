"""AEAT session acquisition is open to an agent inside the signed-in profile; access secrets stay the person's."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo.application.auth.credential_operations import (
    AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
    AuthCredentialSaveRequest,
)
from cadrumo.application.auth.operation_definitions import (
    AUTH_CONFIGURE_OPERATION_DEFINITION_ID,
    AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
    AuthConfigureOperationRequest,
    AuthOperationPorts,
    AuthSessionAcquireOperationRequest,
    build_auth_operation_definitions,
    build_auth_operation_registrations,
)
from cadrumo.application.auth.operator_results import AuthLoginResult
from cadrumo.application.auth.protocols import BrowserSessionPort
from cadrumo.application.auth.session_acquire_operation_access import (
    AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID,
    AuthSessionAcquireOperationProjection,
    project_auth_session_acquire_result,
)
from cadrumo.application.operations.access_resolution import OperationAccessContext, resolve_operation_access
from cadrumo.application.operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from cadrumo.application.operations.person_acts import operation_is_persons_act
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.access_contracts import (
    AccessEvaluationContext,
    AccessSession,
    ApiKeyRecord,
    AutomationGrant,
    LoginEligibility,
    OsLoginContext,
    ProfileAccessBinding,
    ProfileAccessState,
    SessionKind,
    SessionState,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.application.user_profile.operation_access_policy import evaluate_operation_access
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.config import Settings
from cadrumo.core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from cadrumo_client.contracts.access_refusals import AccessAllowed, AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, AuthorityState, Availability
from cadrumo_client.contracts.service_access import PeerClass

from ...tests.operator_probe_fakes import fake_operator_probe_ports
from ...tests.operator_scope_fakes import build_inward_operator_scope_ports
from .certificate_secret_fakes import InMemoryCertificateSecretBackendFactory

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


async def _no_browser(settings: Settings) -> BrowserSessionPort:
    del settings
    raise AssertionError("admission must not open a browser")


def _registry() -> OperationRegistry:
    definitions = build_auth_operation_definitions(
        ports=AuthOperationPorts(
            certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
            browser_session_factory=_no_browser,
            operator_probe_ports=fake_operator_probe_ports(),
            operator_scope_ports=build_inward_operator_scope_ports(session=None),
        )
    )
    return OperationRegistry(
        definitions=definitions, public_registrations=build_auth_operation_registrations(definitions)
    )


@pytest.mark.parametrize("action", [AccessAction.START, AccessAction.COMMIT, AccessAction.RESULT])
def test_acquire_registration_binds_the_exact_profile_without_requiring_a_person(action: AccessAction) -> None:
    registry = _registry()
    profile_id = uuid4()
    contract = registry.lookup_public_contract(AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID)
    assert contract.result_schema is not None
    assert contract.result_schema.schema_id == AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID
    request = OperationRequest[BaseModel](
        definition_id=AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=AuthSessionAcquireOperationRequest(),
    )
    context = OperationAccessContext(
        profile_id=profile_id,
        destination_id=uuid4(),
        action=action,
        frontend=OperationFrontendProjection.CLI,
        contract=contract,
        published_authority=Availability.AVAILABLE,
    )
    resolved = resolve_operation_access(registry=registry, request=request, context=context)
    assert not resolved.policy.requires_human
    assert resolved.policy.actions == {
        AccessAction.SUBMIT,
        AccessAction.START,
        AccessAction.COMMIT,
        AccessAction.OBSERVE,
        AccessAction.RESULT,
    }
    assert resolved.request.profile_id == profile_id
    assert resolved.request.period_independent
    assert not resolved.request.periods
    assert resolved.policy.provider is Availability.NOT_REQUIRED
    if action is AccessAction.RESULT:
        assert {item.projection_id for item in resolved.policy.disclosures} == {AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID}

    with pytest.raises(ProfileAccessRefusedError) as refused:
        resolve_operation_access(registry=registry, request=request, context=replace(context, profile_id=uuid4()))
    assert refused.value.reason is AccessDenialCode.PROFILE_MISMATCH
    with pytest.raises(ProfileAccessRefusedError) as other_subject:
        resolve_operation_access(
            registry=registry,
            request=request.model_copy(update={"subject_ref": profile_operation_subject(str(uuid4()))}),
            context=context,
        )
    assert other_subject.value.reason is AccessDenialCode.PROFILE_MISMATCH
    with pytest.raises(ProfileAccessRefusedError) as undeclared:
        resolve_operation_access(
            registry=registry, request=request, context=replace(context, action=AccessAction.DETACH)
        )
    assert undeclared.value.reason is AccessDenialCode.OPERATION_DENIED
    for frontend in OperationFrontendProjection:
        elsewhere = resolve_operation_access(
            registry=registry, request=request, context=replace(context, frontend=frontend)
        )
        assert elsewhere.request.frontend is frontend
        assert elsewhere.policy == resolved.policy


_INSTANT = datetime.now(UTC).replace(microsecond=0)


def _agent_decision(
    registry: OperationRegistry, request: OperationRequest[BaseModel], *, scope: AccessScope
) -> AccessAllowed | AccessDenied:
    """Evaluate one submission by an agent's key session inside the request's profile, on the MCP frontend."""
    profile_id = UUID(request.subject_ref.removeprefix("profile:"))
    destination_id, boot, connection_id = uuid4(), uuid4(), uuid4()
    resolved = resolve_operation_access(
        registry=registry,
        request=request,
        context=OperationAccessContext(
            profile_id=profile_id,
            destination_id=destination_id,
            action=AccessAction.SUBMIT,
            frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
            contract=registry.lookup_public_contract(request.definition_id),
            published_authority=Availability.AVAILABLE,
        ),
    )
    binding = ProfileAccessBinding(
        profile_id=profile_id,
        installation_id=uuid4(),
        os_owner_id="synthetic-owner",
        custody_generation=1,
        dek_epoch=uuid4(),
    )
    grant = AutomationGrant(
        grant_id=uuid4(),
        binding=binding,
        client_id=destination_id,
        generation=1,
        profile_lock_generation=0,
        state=AuthorityState.ACTIVE,
        scope=scope,
        valid_from=_INSTANT - timedelta(days=1),
        expires_at=_INSTANT + timedelta(days=1),
        unattended=True,
        allow_os_lock=True,
    )
    key = ApiKeyRecord(
        key_id=uuid4(),
        grant_id=grant.grant_id,
        binding=binding,
        generation=1,
        state=AuthorityState.ACTIVE,
        valid_from=grant.valid_from,
        expires_at=grant.expires_at,
    )
    session = AccessSession(
        session_id=uuid4(),
        binding=binding,
        profile_lock_generation=0,
        runtime_boot_id=boot,
        connection_id=connection_id,
        client_id=destination_id,
        kind=SessionKind.API_KEY,
        state=SessionState.ACTIVE,
        scope=scope,
        grant_id=grant.grant_id,
        grant_generation=1,
        key_id=key.key_id,
        key_generation=1,
        issued_at=_INSTANT,
        expires_at=_INSTANT + timedelta(minutes=5),
        issued_monotonic=100.0,
    )
    return evaluate_operation_access(
        request=resolved.request,
        policy=resolved.policy,
        registry=registry,
        session=session,
        ancestors=(),
        grant=grant,
        key=key,
        profile=ProfileAccessState(
            binding=binding,
            lock_generation=0,
            globally_locked=False,
            automation_enabled=True,
            scope=scope,
            storage=Availability.AVAILABLE,
            automation_custody=Availability.AVAILABLE,
        ),
        context=AccessEvaluationContext(
            now=_INSTANT,
            monotonic_now=100.0,
            clock_rollback_detected=False,
            runtime_boot_id=boot,
            connection_id=connection_id,
            authenticated_client_id=destination_id,
            login_contexts=(
                OsLoginContext(
                    login_id="login-a",
                    os_owner_id=binding.os_owner_id,
                    active=True,
                    unattended=LoginEligibility.ELIGIBLE,
                    credential_facilities=Availability.AVAILABLE,
                ),
            ),
            private_work_available=True,
            peer_class=PeerClass.LOCAL_CLIENT,
        ),
    )


def _agent_scope(*definition_ids: str, allow_network: bool = True, allow_changes_records: bool = True) -> AccessScope:
    return AccessScope(
        operations=frozenset(definition_ids),
        actions=frozenset(AccessAction),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
        allow_changes_records=allow_changes_records,
        allow_network=allow_network,
    )


def _profile_request(definition_id: str, payload: BaseModel, profile_id: UUID) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=definition_id, subject_ref=profile_operation_subject(str(profile_id)), payload=payload
    )


def test_an_agent_inside_the_profile_may_start_aeat_session_acquisition() -> None:
    registry = _registry()
    request = _profile_request(
        AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, AuthSessionAcquireOperationRequest(), uuid4()
    )
    contract = registry.lookup_public_contract(AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID)

    # The request carries no secret: the stored access the person configured is what signs in.
    assert not contract.ephemeral_secret_required
    assert not operation_is_persons_act(contract.definition_id, ephemeral_secret_required=False)
    decision = _agent_decision(registry, request, scope=_agent_scope(AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID))
    assert isinstance(decision, AccessAllowed)


@pytest.mark.parametrize(
    ("allow_network", "allow_changes_records"), [(False, True), (True, False)], ids=["no_network", "read_only"]
)
def test_a_narrower_agent_scope_refuses_acquisition_like_a_live_capture(
    allow_network: bool, allow_changes_records: bool
) -> None:
    registry = _registry()
    request = _profile_request(
        AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID, AuthSessionAcquireOperationRequest(), uuid4()
    )
    scope = _agent_scope(
        AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
        allow_network=allow_network,
        allow_changes_records=allow_changes_records,
    )

    assert _agent_decision(registry, request, scope=scope) == AccessDenied(code=AccessDenialCode.OPERATION_DENIED)


def test_configuring_access_and_saving_a_credential_stay_the_persons_acts() -> None:
    registry = _registry()
    profile_id = uuid4()
    configure = _profile_request(
        AUTH_CONFIGURE_OPERATION_DEFINITION_ID,
        AuthConfigureOperationRequest(provider=AuthProviderKind.CLAVE_MOVIL),
        profile_id,
    )
    save = _profile_request(
        AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID, AuthCredentialSaveRequest(provider="certificate"), profile_id
    )
    scope = _agent_scope(AUTH_CONFIGURE_OPERATION_DEFINITION_ID, AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID)

    assert _agent_decision(registry, configure, scope=scope) == AccessDenied(
        code=AccessDenialCode.HUMAN_AUTHORITY_REQUIRED
    )
    save_contract = registry.lookup_public_contract(AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID)
    assert save_contract.ephemeral_secret_required
    assert operation_is_persons_act(save_contract.definition_id, ephemeral_secret_required=True)
    # Saving a credential needs a person and carries a secret, so either rule alone refuses it to an agent.
    assert _agent_decision(registry, save, scope=scope) == AccessDenied(code=AccessDenialCode.HUMAN_AUTHORITY_REQUIRED)


def _result() -> AuthLoginResult:
    return AuthLoginResult(
        provider="certificate",
        authenticated=True,
        reused_persisted_session=True,
        fresh=False,
        removed_sessions=0,
        acquired_lock=True,
        verification_status="verified",
    )


@pytest.mark.parametrize("effect", [OperationEffect.NONE, OperationEffect.UPDATED, OperationEffect.UNKNOWN])
def test_login_projection_preserves_result_and_refuses_uncertain_effect(effect: OperationEffect) -> None:
    profile_id = uuid4()
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(profile_id)),
        ),
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=effect,
        settled_at=datetime(2026, 9, 30, tzinfo=UTC),
        result_ref="b" * 64,
    )
    if effect is OperationEffect.UNKNOWN:
        with pytest.raises(ValueError, match="invalid provider login result"):
            project_auth_session_acquire_result(_result(), receipt)
        return
    result = project_auth_session_acquire_result(_result(), receipt)
    assert isinstance(result, AuthSessionAcquireOperationProjection)
    assert result.profile_id == profile_id
    assert result.result == _result()
    assert AuthSessionAcquireOperationProjection.model_validate_json(result.model_dump_json(), strict=True) == result

    class SecretResult(AuthLoginResult):
        credential: str

    secret_result = SecretResult(**_result().model_dump(), credential="synthetic-secret-sentinel")
    with pytest.raises(ValueError, match="invalid provider login result") as refused:
        project_auth_session_acquire_result(secret_result, receipt)
    assert "synthetic-secret-sentinel" not in str(refused.value)
