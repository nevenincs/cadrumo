"""Canonical audit behavior and disclosure boundaries.

Inward repositories isolate application policy; filesystem artifacts are real.
These cases do not establish installed runtime or native encrypted-storage acceptance.
"""

from __future__ import annotations

from dataclasses import replace
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessAllowed, AccessDenialCode, AccessDenied
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, DisclosureCategory

from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...evidence.models import (
    BundleVerificationState,
    EvidenceBundleNotFoundError,
    VerificationCheck,
)
from ...operations import profile_guard
from ...operations.access_resolution import OperationAccessContext
from ...operations.frontend_requests import OPERATION_OBSERVATION_PROJECTION_ID
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.registry import OperationRegistry
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import audit_operation as module
from ..audit_operation_ports import ModeloAuditOperationPorts
from .audit_operation_support import NOTE, SOURCE_ADDRESS, Subject
from .m036_operation_support import INSTANT, PROFILE_ID, policy_decision

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


@pytest.fixture
def subject(authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch) -> Subject:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(PROFILE_ID))
    return Subject(authority_operation)


def _registry(subject: Subject) -> OperationRegistry:
    definitions = module.build_modelo_audit_operation_definitions(subject.compose_audit)
    return OperationRegistry(
        definitions=tuple(sorted(definitions, key=lambda row: row.definition_id)),
        public_registrations=tuple(
            sorted(
                module.build_modelo_audit_operation_registrations(definitions),
                key=lambda row: row.contract.definition_id,
            )
        ),
    )


def _read_request(
    subject: Subject, *, kind: module.ModeloAuditReadKind, query: bool = False, bundle_id: str | None = None
) -> OperationRequest[module.ModeloAuditReadRequest]:
    return OperationRequest[module.ModeloAuditReadRequest](
        definition_id=module.MODELO_AUDIT_QUERY_OPERATION_DEFINITION_ID
        if query
        else module.MODELO_AUDIT_READ_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(PROFILE_ID)),
        payload=module.ModeloAuditReadRequest(
            profile_id=PROFILE_ID, kind=kind, bundle_id=subject.bundle.bundle_id if bundle_id is None else bundle_id
        ),
    )


def test_real_registry_compiles_all_purpose_schemas_without_automation_source_prose(subject: Subject) -> None:
    registry = _registry(subject)
    for definition in module.build_modelo_audit_operation_definitions(subject.compose_audit):
        contract = registry.lookup_public_contract(definition.definition_id)
        assert contract.request_schema is not None and contract.result_schema is not None
        assert contract.result_schema.schema_id == definition.definition_id + ".result"
        assert OperationEffect.UNKNOWN in definition.capabilities.permitted_effects
    assert "notes" in module.ModeloAuditBundleSnapshot.model_fields
    assert "notes" not in module.ModeloAuditQueryBundle.model_fields
    assert "object_id" not in module.ModeloAuditQueryRecord.model_fields
    assert "detail" not in module.ModeloAuditQueryFinding.model_fields


@pytest.mark.asyncio
async def test_full_view_preserves_canonical_manifest_and_query_removes_raw_addresses(subject: Subject) -> None:
    for query in (False, True):
        request = _read_request(subject, kind="view", query=query, bundle_id=subject.bundle.bundle_id[:12])
        await module.ModeloAuditReadExecutor(subject.compose_audit, query=query).execute(
            request, subject.context(request.definition_id)
        )
    human = cast(module.ModeloAuditReadExecutionResult, subject.operands.values[-2]).projection
    automation = cast(module.ModeloAuditQueryExecutionResult, subject.operands.values[-1]).projection
    assert human.bundle is not None and human.bundle.to_bundle() == subject.bundle
    assert human.bundle.to_bundle().model_dump(mode="json") == subject.bundle.model_dump(mode="json")
    assert automation.bundle is not None and automation.bundle.bucket_id == str(PROFILE_ID)
    assert automation.bundle.bundle_id == subject.bundle.bundle_id and automation.bundle.notes_present
    assert automation.bundle.records[0].content_sha256 == subject.bundle.records[0].content_sha256
    assert automation.bundle.records[0].payload_size_bytes == subject.bundle.records[0].payload_size_bytes
    assert NOTE not in automation.model_dump_json() and SOURCE_ADDRESS not in automation.model_dump_json()
    assert subject.events.effects[-1] is OperationEffect.NONE
    assert subject.evidence_repository.writes == subject.fence.entries == 0


@pytest.mark.asyncio
async def test_check_reuses_default_unreachable_semantics_and_complete_ordered_findings(subject: Subject) -> None:
    expected = subject.service.check(bucket_id=str(PROFILE_ID), bundle_id=subject.bundle.bundle_id)
    for query in (False, True):
        request = _read_request(subject, kind="check", query=query)
        await module.ModeloAuditReadExecutor(subject.compose_audit, query=query).execute(
            request, subject.context(request.definition_id)
        )
    human = cast(module.ModeloAuditReadExecutionResult, subject.operands.values[-2]).projection
    automation = cast(module.ModeloAuditQueryExecutionResult, subject.operands.values[-1]).projection
    assert human.report is not None and human.report.to_report() == expected
    assert human.report.to_report().model_dump(mode="json") == expected.model_dump(mode="json")
    assert expected.verification_state is BundleVerificationState.INCOMPLETE and expected.completeness_ratio == 0.0
    assert automation.report is not None and automation.report.verification_state == expected.verification_state
    assert tuple((row.check, row.passed) for row in automation.report.findings) == tuple(
        (row.check, row.passed) for row in expected.findings
    )
    reachability = next(row for row in automation.report.findings if row.check is VerificationCheck.OBJECT_REACHABILITY)
    assert not reachability.passed and subject.evidence_repository.writes == 0


@pytest.mark.asyncio
async def test_exact_profile_lookup_and_prefix_ambiguity_remain_canonical(subject: Subject) -> None:
    foreign = subject.bundle.model_copy(update={"bucket_id": str(uuid4()), "bundle_id": "d" * 64})
    subject.evidence_repository.bundles[foreign.bundle_id] = foreign
    request = _read_request(subject, kind="view", query=True, bundle_id=foreign.bundle_id)
    with pytest.raises(EvidenceBundleNotFoundError):
        await module.ModeloAuditReadExecutor(subject.compose_audit, query=True).execute(
            request, subject.context(request.definition_id)
        )
    for suffix in ("1", "2"):
        ambiguous = subject.bundle.model_copy(update={"bundle_id": "ab" + suffix * 62})
        subject.evidence_repository.bundles[ambiguous.bundle_id] = ambiguous
    request = _read_request(subject, kind="view", query=True, bundle_id="ab")
    with pytest.raises(EvidenceBundleNotFoundError) as caught:
        await module.ModeloAuditReadExecutor(subject.compose_audit, query=True).execute(
            request, subject.context(request.definition_id)
        )
    assert caught.value.translated_message == "errors.refused.refused_evidence_bundle_ambiguous"
    assert not subject.operands.values and subject.evidence_repository.writes == 0


@pytest.mark.asyncio
async def test_wrong_worker_identity_refuses_before_manifest_access(subject: Subject) -> None:
    wrong = replace(subject.audit_ports, profile_id=uuid4())

    def compose(*, profile_id: UUID, operation: PinnedAuthorityOperation) -> ModeloAuditOperationPorts:
        return wrong

    request = _read_request(subject, kind="check", query=True)
    with pytest.raises(ProfileAccessRefusedError):
        await module.ModeloAuditReadExecutor(compose, query=True).execute(
            request, subject.context(request.definition_id)
        )
    assert subject.evidence_repository.reads == subject.fence.entries == 0


@pytest.mark.parametrize("missing", [DisclosureCategory.PROFILE_VALUES, DisclosureCategory.TAX_VALUES, None])
def test_query_actual_policy_requires_complete_destination_consent_and_all_periods(
    subject: Subject, missing: DisclosureCategory | None
) -> None:
    registry = _registry(subject)
    request = _read_request(subject, kind="view", query=True)
    public = OperationRequest[BaseModel](
        definition_id=request.definition_id, subject_ref=request.subject_ref, payload=request.payload
    )
    context = OperationAccessContext(
        profile_id=PROFILE_ID,
        destination_id=uuid4(),
        action=AccessAction.RESULT,
        frontend=OperationFrontendProjection.EXTERNAL_CLIENT,
        contract=registry.lookup_public_contract(request.definition_id),
        published_authority=Availability.AVAILABLE,
        authority_operation=subject.operation,
    )
    resolved = module.resolve_modelo_audit_operation_access(public, context)
    disclosures = frozenset(row for row in resolved.policy.disclosures if row.category is not missing)
    decision = policy_decision(resolved, registry, disclosures=disclosures)
    if missing is None:
        assert isinstance(decision, AccessAllowed)
        wrong_destination = frozenset(row.model_copy(update={"destination_id": uuid4()}) for row in disclosures)
        denied = policy_decision(resolved, registry, disclosures=wrong_destination)
        assert isinstance(denied, AccessDenied) and denied.code is AccessDenialCode.DISCLOSURE_DENIED
        restricted = policy_decision(resolved, registry, disclosures=disclosures, all_periods=False)
        assert isinstance(restricted, AccessDenied) and restricted.code is AccessDenialCode.PERIOD_DENIED
    else:
        assert isinstance(decision, AccessDenied) and decision.code is AccessDenialCode.DISCLOSURE_DENIED


def test_query_authority_cannot_authorize_human_read_and_observation_stays_metadata(subject: Subject) -> None:
    registry = _registry(subject)
    for request in (_read_request(subject, kind="view"),):
        public = OperationRequest[BaseModel](
            definition_id=request.definition_id, subject_ref=request.subject_ref, payload=request.payload
        )
        context = OperationAccessContext(
            profile_id=PROFILE_ID,
            destination_id=uuid4(),
            action=AccessAction.RESULT,
            frontend=OperationFrontendProjection.CLI,
            contract=registry.lookup_public_contract(request.definition_id),
            published_authority=Availability.AVAILABLE,
            authority_operation=subject.operation,
        )
        resolved = module.resolve_modelo_audit_operation_access(public, context)
        allowed = policy_decision(resolved, registry, disclosures=resolved.policy.disclosures, human=True)
        assert isinstance(allowed, AccessAllowed)
        restricted = policy_decision(
            resolved,
            registry,
            disclosures=resolved.policy.disclosures,
            human=True,
            operations=frozenset({module.MODELO_AUDIT_QUERY_OPERATION_DEFINITION_ID}),
        )
        assert isinstance(restricted, AccessDenied) and restricted.code is AccessDenialCode.OPERATION_DENIED
        automated = policy_decision(resolved, registry, disclosures=resolved.policy.disclosures)
        assert isinstance(automated, AccessDenied) and automated.code is AccessDenialCode.HUMAN_AUTHORITY_REQUIRED
        for frontend in OperationFrontendProjection:
            on_frontend = module.resolve_modelo_audit_operation_access(public, replace(context, frontend=frontend))
            assert on_frontend.policy == resolved.policy, (request.definition_id, frontend)
            assert on_frontend.request == resolved.request.model_copy(update={"frontend": frontend})
        observed = module.resolve_modelo_audit_operation_access(public, replace(context, action=AccessAction.OBSERVE))
        permission = next(iter(observed.policy.disclosures))
        assert len(observed.policy.disclosures) == 1 and permission.category is DisclosureCategory.OPERATION_METADATA
        assert permission.projection_id == OPERATION_OBSERVATION_PROJECTION_ID
        assert AccessAction.COMMIT not in observed.policy.actions


def test_projector_requires_exact_profile_purpose_and_no_effect_receipt() -> None:
    result = module.ModeloAuditReadExecutionResult(
        projection=module.ModeloAuditReadProjection(
            profile_id=PROFILE_ID,
            kind="check",
            report=module.ModeloAuditCheckReportSnapshot(
                bundle_id="a" * 64,
                verification_state=BundleVerificationState.PENDING,
                findings=(),
                completeness_ratio=1.0,
            ),
        )
    )
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="b" * 64,
            definition_id=module.MODELO_AUDIT_READ_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(PROFILE_ID)),
        ),
        revision=1,
        settled_at=INSTANT,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        result_ref="d" * 64,
    )
    assert module.project_modelo_audit_operation_result(result, receipt) == result.projection
    for effect in (OperationEffect.UPDATED, OperationEffect.UNKNOWN):
        with pytest.raises(ValueError):
            module.project_modelo_audit_operation_result(result, receipt.model_copy(update={"effect": effect}))
    wrong = receipt.identity.model_copy(update={"definition_id": module.MODELO_AUDIT_QUERY_OPERATION_DEFINITION_ID})
    with pytest.raises(ValueError):
        module.project_modelo_audit_operation_result(result, receipt.model_copy(update={"identity": wrong}))
