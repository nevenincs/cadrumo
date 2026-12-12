"""Registered operation and response-scope policy evaluation."""

from __future__ import annotations

from cadrumo_client.contracts.access_refusals import (
    AccessDecision,
    AccessDenialCode,
    AccessDenied,
    OperationResponseScopeAllowed,
)
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    Availability,
    DisclosureCategory,
    OperationAccessPolicy,
    OperationAccessRequest,
)
from cadrumo_client.contracts.session_policy import evaluate_session_authority

from ...core.operations import OperationInteractionKind
from ..operations.access_facts import operation_access_facts
from ..operations.frontend_requests import OPERATION_OBSERVATION_PROJECTION_ID
from ..operations.person_acts import (
    eligible_for_outside_agent,
    operation_policy_admits,
    registered_operation_policy_row,
)
from ..operations.registry import OperationPublicDefinitionContractV1, OperationRegistry
from .access_contracts import (
    AccessEvaluationContext,
    AccessSession,
    ApiKeyRecord,
    AutomationGrant,
    ProfileAccessState,
    SessionKind,
)
from .access_policy import intersect_scopes_within


def operation_scope_refusal(
    *, request: OperationAccessRequest, policy: OperationAccessPolicy, scope: AccessScope
) -> AccessDenied | None:
    """Apply one authority ceiling without authenticating or granting an operation."""
    refusal = _operation_action_refusal(request, policy, scope)
    if refusal is not None:
        return refusal
    refusal = _operation_period_refusal(request, policy, scope)
    if refusal is not None:
        return refusal
    refusal = _operation_disclosure_scope_refusal(request, policy, scope)
    if refusal is not None:
        return refusal
    return None


def _operation_action_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    scope: AccessScope,
) -> AccessDenied | None:
    if (
        request.definition_id not in scope.operations
        or request.action not in scope.actions
        or request.action not in policy.actions
        or _submission_needs_unheld_commit(request, policy, scope)
    ):
        return AccessDenied(code=AccessDenialCode.OPERATION_DENIED)
    return None


def _submission_needs_unheld_commit(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    scope: AccessScope,
) -> bool:
    """Tell whether a submission could reach a COMMIT door this ceiling does not hold.

    The policy is the owning operation's resolution of this exact request, so it
    grants COMMIT only where the request can open an irreversible section. A
    ceiling without COMMIT would be refused there, after the submission had been
    stored, journaled and leased and its executor had run up to that section.
    COMMIT is still evaluated in its own right when the section opens.
    """
    return (
        request.action is AccessAction.SUBMIT
        and AccessAction.COMMIT in policy.actions
        and AccessAction.COMMIT not in scope.actions
    )


def _operation_period_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    scope: AccessScope,
) -> AccessDenied | None:
    if (
        (request.period_independent and not (scope.allow_period_independent and policy.allow_period_independent))
        or (policy.requires_all_periods and scope.periods is not None)
        or (scope.periods is not None and not request.periods <= scope.periods)
        or (policy.periods is not None and not request.periods <= policy.periods)
    ):
        return AccessDenied(code=AccessDenialCode.PERIOD_DENIED)
    return None


def _operation_disclosure_scope_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    scope: AccessScope,
) -> AccessDenied | None:
    if not policy.disclosures <= scope.disclosures or any(
        item.destination_id != request.destination_id for item in policy.disclosures
    ):
        return AccessDenied(code=AccessDenialCode.DISCLOSURE_DENIED)
    return None


def _evaluate_operation_scope(
    *,
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    registry: OperationRegistry,
    session: AccessSession | None,
    ancestors: tuple[AccessSession, ...],
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDecision:
    """Require exact binding and intersect every authority before private access.

    Success is only the policy half of an application operation. It does not
    certify calculation/filing readiness or supply an apply/reject capability.
    Response callers receive a separate scope-only result from their public
    evaluator; the existing response owner must still prove its capability.
    """
    profile_refusal = _operation_profile_refusal(request, profile)
    if profile_refusal is not None:
        return profile_refusal
    decision = evaluate_session_authority(
        session=session,
        ancestors=ancestors,
        grant=grant,
        key=key,
        profile=profile,
        context=context,
    )
    if isinstance(decision, AccessDenied):
        return decision
    # The admitting result proves a non-null session without publishing one.
    if session is None:
        return AccessDenied(code=AccessDenialCode.AUTHENTICATION_REQUIRED)
    contract = _registered_contract_or_refusal(request, policy, registry, session, context)
    if isinstance(contract, AccessDenied):
        return contract
    scope = _effective_operation_scope(request, policy, registry, session, ancestors, grant, profile)
    refusal = _scope_effect_refusal(request, policy, scope)
    if refusal is not None:
        return refusal
    refusal = operation_scope_refusal(request=request, policy=policy, scope=scope)
    if refusal is not None:
        return refusal
    refusal = _registered_disclosure_refusal(request, policy, contract)
    if refusal is not None:
        return refusal
    refusal = _operation_readiness_refusal(policy)
    if refusal is not None:
        return refusal
    return decision


def _effective_operation_scope(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    registry: OperationRegistry,
    session: AccessSession,
    ancestors: tuple[AccessSession, ...],
    grant: AutomationGrant | None,
    profile: ProfileAccessState,
) -> AccessScope:
    """Intersect every current authority over the operation and disclosures this access names.

    The refusals read no other operation or disclosure from the scope, so they
    decide as they would on the whole intersection, at a cost that does not
    grow with how many operations and disclosures the session lists. A scope of
    all eligible operations covers this one exactly when the policy table, read
    from the registered definition now, opens it to an outside agent.
    """
    scopes = (profile.scope, session.scope, *(item.scope for item in ancestors))
    if grant is not None and session.kind is not SessionKind.HUMAN:
        scopes += (grant.scope,)
    named = frozenset({request.definition_id})
    return intersect_scopes_within(
        scopes,
        operations=named,
        disclosures=policy.disclosures,
        eligible=named
        if eligible_for_outside_agent(registered_operation_policy_row(registry, request.definition_id))
        else frozenset(),
    )


def _operation_profile_refusal(
    request: OperationAccessRequest,
    profile: ProfileAccessState,
) -> AccessDenied | None:
    if request.profile_id != profile.binding.profile_id:
        return AccessDenied(code=AccessDenialCode.PROFILE_MISMATCH)
    return None


def _registered_contract_or_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    registry: OperationRegistry,
    session: AccessSession,
    context: AccessEvaluationContext,
) -> OperationPublicDefinitionContractV1 | AccessDenied:
    """Resolve the registered public contract before checking disclosures."""
    try:
        contract = registry.lookup_public_contract(request.definition_id)
    except KeyError:
        return AccessDenied(code=AccessDenialCode.OPERATION_UNAVAILABLE)
    if (
        policy.definition_id != contract.definition_id
        or policy.definition_contract_digest != contract.definition_contract_digest
    ):
        return AccessDenied(code=AccessDenialCode.OPERATION_UNAVAILABLE)
    if policy.requires_human and session.kind is not SessionKind.HUMAN:
        return AccessDenied(code=AccessDenialCode.HUMAN_AUTHORITY_REQUIRED)
    row = registered_operation_policy_row(registry, contract.definition_id)
    if not operation_policy_admits(row, kind=session.kind, peer=context.peer_class):
        # Decided on the session's kind and the connection's verified class, never on the frontend it names.
        return AccessDenied(code=AccessDenialCode.PERSON_ACT_REQUIRED)
    return contract


def _scope_effect_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    scope: AccessScope,
) -> AccessDenied | None:
    """Apply the intersected access scope's mutation and network ceilings."""
    try:
        facts = operation_access_facts(request.definition_id)
    except KeyError:
        return AccessDenied(code=AccessDenialCode.OPERATION_DENIED)
    if (not scope.allow_network and facts.reaches_network) or (
        not scope.allow_changes_records and (facts.changes_records or _reaches_commit(request, policy))
    ):
        return AccessDenied(code=AccessDenialCode.OPERATION_DENIED)
    return None


def _reaches_commit(request: OperationAccessRequest, policy: OperationAccessPolicy) -> bool:
    """Tell whether an access opens, or could come to open, an irreversible section.

    The policy is the owning operation's resolution of this exact request, so
    it holds COMMIT only where the request can commit. A read-only surface
    refuses that submission before anything is stored, and the section itself.
    """
    return request.action is AccessAction.COMMIT or (
        request.action is AccessAction.SUBMIT and AccessAction.COMMIT in policy.actions
    )


def _registered_disclosure_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    contract: OperationPublicDefinitionContractV1,
) -> AccessDenied | None:
    """Match action disclosure destinations to the exact registered projection."""
    if request.action is AccessAction.OBSERVE:
        return _observation_disclosure_refusal(policy)
    if request.action in {AccessAction.RESULT, AccessAction.REVIEW}:
        return _result_disclosure_refusal(request, policy, contract)
    return None


def _observation_disclosure_refusal(policy: OperationAccessPolicy) -> AccessDenied | None:
    if not policy.disclosures or any(
        item.projection_id != OPERATION_OBSERVATION_PROJECTION_ID
        or item.category is not DisclosureCategory.OPERATION_METADATA
        for item in policy.disclosures
    ):
        return AccessDenied(code=AccessDenialCode.DISCLOSURE_DENIED)
    return None


def _result_disclosure_refusal(
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    contract: OperationPublicDefinitionContractV1,
) -> AccessDenied | None:
    projection = {
        AccessAction.RESULT: contract.result_schema,
        AccessAction.REVIEW: contract.review_projection_schema,
    }[request.action]
    if (
        projection is None
        or not policy.disclosures
        or any(item.projection_id != projection.schema_id for item in policy.disclosures)
    ):
        return AccessDenied(code=AccessDenialCode.DISCLOSURE_DENIED)
    return None


def _operation_readiness_refusal(policy: OperationAccessPolicy) -> AccessDenied | None:
    for readiness, refusal in (
        (policy.backend, AccessDenialCode.BACKEND_UNAVAILABLE),
        (policy.published_authority, AccessDenialCode.AUTHORITY_UNAVAILABLE),
        (policy.provider, AccessDenialCode.PROVIDER_REQUIRED),
    ):
        if readiness not in {Availability.AVAILABLE, Availability.NOT_REQUIRED}:
            return AccessDenied(code=refusal)
    if policy.transaction_authority_required:
        return AccessDenied(code=AccessDenialCode.TRANSACTION_AUTHORITY_REQUIRED)
    return None


def evaluate_operation_access(
    *,
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    registry: OperationRegistry,
    session: AccessSession | None,
    ancestors: tuple[AccessSession, ...],
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> AccessDecision:
    """Check current operation permissions without granting response authority."""
    decision = _evaluate_operation_scope(
        request=request,
        policy=policy,
        registry=registry,
        session=session,
        ancestors=ancestors,
        grant=grant,
        key=key,
        profile=profile,
        context=context,
    )
    if isinstance(decision, AccessDenied):
        return decision
    if request.action is AccessAction.RESPOND:
        return AccessDenied(code=AccessDenialCode.RESPONSE_AUTHORITY_REQUIRED)
    return decision


def evaluate_response_scope(
    *,
    request: OperationAccessRequest,
    policy: OperationAccessPolicy,
    registry: OperationRegistry,
    session: AccessSession | None,
    ancestors: tuple[AccessSession, ...],
    grant: AutomationGrant | None,
    key: ApiKeyRecord | None,
    profile: ProfileAccessState,
    context: AccessEvaluationContext,
) -> OperationResponseScopeAllowed | AccessDenied:
    """Validate only the profile scope half of a canonical REVIEW response.

    This distinct result cannot supply the original transaction capability.
    The response owner must independently prove and consume that capability.
    """
    if request.action is not AccessAction.RESPOND:
        return AccessDenied(code=AccessDenialCode.OPERATION_DENIED)
    decision = _evaluate_operation_scope(
        request=request,
        policy=policy,
        registry=registry,
        session=session,
        ancestors=ancestors,
        grant=grant,
        key=key,
        profile=profile,
        context=context,
    )
    if isinstance(decision, AccessDenied):
        return decision
    contract = registry.lookup_public_contract(request.definition_id)
    projection = contract.review_projection_schema
    if (
        OperationInteractionKind.REVIEW not in contract.interaction_kinds
        or contract.interaction_response_schema is None
        or projection is None
    ):
        return AccessDenied(code=AccessDenialCode.RESPONSE_AUTHORITY_REQUIRED)
    if not policy.disclosures or any(item.projection_id != projection.schema_id for item in policy.disclosures):
        return AccessDenied(code=AccessDenialCode.DISCLOSURE_DENIED)
    return OperationResponseScopeAllowed(
        profile_id=decision.profile_id, session_id=decision.session_id, expires_at=decision.expires_at
    )
