"""Exact-profile invoice evidence operations declare truthful access and review binding."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability, DisclosureCategory

from ....core.operations import OperationEffect, OperationFrontendProjection, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.iva.schema import InvoiceKind
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.capabilities import OperationReplayPolicy
from ...operations.models import OperationRequest
from ...operations.registry import OperationPublicDefinitionRegistrationV1, OperationRegistry
from ..invoice_evidence_confirm_operation import (
    LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    LedgerEvidenceConfirmRequest,
    build_ledger_evidence_confirm_definition,
    build_ledger_evidence_confirm_registration,
)
from ..invoice_evidence_extract_operation import (
    LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
    LedgerEvidenceExtractRequest,
    build_ledger_evidence_extract_definition,
    build_ledger_evidence_extract_registration,
)
from ..invoice_evidence_operation import InvoiceEvidenceOperationPorts, InvoiceEvidenceOperationPortsFactory

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")


def _registrations() -> tuple[OperationRegistry, tuple[OperationPublicDefinitionRegistrationV1, ...]]:
    def unused_factory(*, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceEvidenceOperationPorts:
        raise AssertionError("contract tests never open a profile bundle")

    typed_factory: InvoiceEvidenceOperationPortsFactory = unused_factory
    definitions = (
        build_ledger_evidence_extract_definition(typed_factory),
        build_ledger_evidence_confirm_definition(typed_factory),
    )
    registrations = (
        build_ledger_evidence_extract_registration(definitions[0]),
        build_ledger_evidence_confirm_registration(definitions[1]),
    )
    ordered = tuple(sorted(registrations, key=lambda registration: registration.contract.definition_id))
    return OperationRegistry(definitions=definitions, public_registrations=ordered), registrations


def _context(registration: OperationPublicDefinitionRegistrationV1) -> OperationAccessContext:
    return OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.RESULT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
    )


def _request(definition_id: str, payload: BaseModel) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=payload,
    )


def test_document_operations_require_all_periods() -> None:
    registry, registrations = _registrations()
    payloads: tuple[BaseModel, ...] = (
        LedgerEvidenceExtractRequest(profile_id=_PROFILE, evidence_id="e" * 16),
        LedgerEvidenceConfirmRequest(
            profile_id=_PROFILE,
            evidence_id="e" * 16,
            expected_source_sha256="a" * 64,
            expected_draft_review_sha256="b" * 64,
            kind=InvoiceKind.RECEIVED,
        ),
    )
    ids = (
        LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    )
    for index, (definition_id, payload, registration) in enumerate(zip(ids, payloads, registrations, strict=True)):
        context = _context(registration)
        resolved = resolve_operation_access(
            registry=registry,
            request=_request(definition_id, payload),
            context=context,
        )
        assert resolved.request.profile_id == _PROFILE
        assert resolved.policy.requires_all_periods is True
        assert any(
            disclosure.destination_id == context.destination_id and disclosure.category is DisclosureCategory.TAX_VALUES
            for disclosure in resolved.policy.disclosures
        )
        assert (AccessAction.COMMIT in resolved.policy.actions) is (index == 1)


def test_extraction_names_exactly_one_source_and_nothing_about_where_it_is_read() -> None:
    with pytest.raises(ValidationError):
        LedgerEvidenceExtractRequest(profile_id=_PROFILE)
    with pytest.raises(ValidationError):
        LedgerEvidenceExtractRequest(profile_id=_PROFILE, evidence_id="e" * 16, attachment_id="a" * 64)
    with pytest.raises(ValidationError):
        LedgerEvidenceExtractRequest.model_validate(
            {"profile_id": _PROFILE, "evidence_id": "e" * 16, "acknowledge_off_host": True}
        )


def test_confirmation_requires_both_review_addresses_and_canonical_amounts() -> None:
    with pytest.raises(ValidationError):
        LedgerEvidenceConfirmRequest.model_validate(
            {
                "profile_id": _PROFILE,
                "evidence_id": "e" * 16,
                "expected_source_sha256": "a" * 64,
                "kind": InvoiceKind.RECEIVED,
            }
        )
    with pytest.raises(ValidationError):
        LedgerEvidenceConfirmRequest(
            profile_id=_PROFILE,
            evidence_id="e" * 16,
            expected_source_sha256="a" * 64,
            expected_draft_review_sha256="b" * 64,
            kind=InvoiceKind.RECEIVED,
            taxable_base="nan",
        )


def test_both_definitions_never_reconcile_into_a_second_read_or_confirmation() -> None:
    registry, _ = _registrations()
    for definition_id in (
        LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    ):
        definition = registry.lookup(definition_id)
        assert definition.reconciliation_policy.value == "interrupt"
        assert definition.capabilities.replay is OperationReplayPolicy.IDEMPOTENT_SUBMIT
        assert OperationEffect.UNKNOWN in definition.capabilities.permitted_effects
