"""Exact-profile invoice evidence extraction operation."""

from __future__ import annotations

import asyncio
from typing import Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect
from ...core.time.clock import now
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationSchemaBindingV1,
)
from ..operations.second_process_read import reads_in_serving_process
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .evidence import PurchaseInvoiceEvidenceService
from .invoice_confirmation import (
    invoice_draft_review_sha256,
)
from .invoice_draft_extraction import extract_invoice_draft_from_evidence
from .invoice_evidence_operation import (
    InvoiceEvidenceOperationPorts,
    InvoiceEvidenceOperationPortsFactory,
    InvoiceEvidenceReference,
    check_invoice_evidence_result_size,
    invoice_evidence_operation_capabilities,
    require_bound_invoice_evidence_ports,
    require_invoice_evidence_terminal_success,
    resolve_invoice_evidence_authority_legends,
)
from .invoice_evidence_operation_dtos import (
    InvoiceDraftProjectionV1,
    LabelReadingFallbackProjectionV1,
)
from .read_access import resolve_ledger_read_access

LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID = "ledger.evidence.extract"


class LedgerEvidenceExtractRequest(BaseModel):
    """One source reference: a stored evidence record or a linked attachment.

    Where the read runs is the lane of the model the person selected for the
    reading role; the request names no provider.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    evidence_id: InvoiceEvidenceReference | None = None
    attachment_id: InvoiceEvidenceReference | None = None

    @model_validator(mode="after")
    def _one_reference(self) -> Self:
        if (self.evidence_id is None) == (self.attachment_id is None):
            raise ValueError("exactly one evidence or attachment reference is required")
        return self


class LedgerEvidenceExtractProjection(BaseModel):
    """Full draft plus verified raw source and exact review digest.

    ``label_reading_fallback`` sits beside the draft, outside the digest the
    review is bound to, and says when fields read as unread because the model
    fill did not run.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    evidence_id: InvoiceEvidenceReference | None = None
    attachment_id: InvoiceEvidenceReference | None = None
    source_sha256: Hex64Str
    draft_review_sha256: Hex64Str
    draft: InvoiceDraftProjectionV1
    label_reading_fallback: LabelReadingFallbackProjectionV1 | None = None


class LedgerEvidenceExtractExecutionResult(BaseModel):
    """Encrypted worker draft."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    result: LedgerEvidenceExtractProjection


# The model run it asks for is bound to the operation only where the operation is supervised.
@reads_in_serving_process
class LedgerEvidenceExtractExecutor:
    """Extract one verified source on the reading role's selected lane."""

    def __init__(self, ports_factory: InvoiceEvidenceOperationPortsFactory) -> None:
        """Bind the exact-profile evidence capability factory."""
        self._ports_factory = ports_factory

    async def execute(
        self, request: OperationRequest[LedgerEvidenceExtractRequest], context: OperationExecutorContext
    ) -> str:
        """Extract the draft, then capture it."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID)
        await context.events.effect(OperationEffect.NONE)

        async def extract_and_capture() -> str:
            result = await asyncio.to_thread(
                _extract_invoice_evidence_projection,
                payload,
                bucket_id=bucket_id,
                ports_factory=self._ports_factory,
                context=context,
            )
            return await context.operands.put(
                LedgerEvidenceExtractExecutionResult(profile_id=payload.profile_id, result=result),
                written_at=now(),
            )

        return await await_cancellation_complete(extract_and_capture(), task_name="ledger-evidence-extract")


def _extract_invoice_evidence_projection(
    payload: LedgerEvidenceExtractRequest,
    *,
    bucket_id: str,
    ports_factory: InvoiceEvidenceOperationPortsFactory,
    context: OperationExecutorContext,
) -> LedgerEvidenceExtractProjection:
    ports = ports_factory(bucket_id=bucket_id, operation=context.authority_operation)
    require_bound_invoice_evidence_ports(ports, bucket_id=bucket_id)
    source_sha256 = _require_invoice_evidence_source(payload, ports=ports, bucket_id=bucket_id)
    draft = extract_invoice_draft_from_evidence(
        bucket_id=bucket_id,
        evidence_id=payload.evidence_id,
        attachment_id=payload.attachment_id,
        settings=ports.settings,
        ports=ports.extraction_ports,
        operation=context.authority_operation,
        legends=resolve_invoice_evidence_authority_legends(context),
    )
    result = LedgerEvidenceExtractProjection(
        profile_id=payload.profile_id,
        evidence_id=payload.evidence_id,
        attachment_id=payload.attachment_id,
        source_sha256=source_sha256,
        draft_review_sha256=invoice_draft_review_sha256(draft),
        draft=InvoiceDraftProjectionV1.from_draft(draft),
        label_reading_fallback=(
            None
            if (fallback := draft.label_reading_fallback) is None
            else LabelReadingFallbackProjectionV1.from_fallback(fallback)
        ),
    )
    check_invoice_evidence_result_size(result)
    return result


def _require_invoice_evidence_source(
    payload: LedgerEvidenceExtractRequest,
    *,
    ports: InvoiceEvidenceOperationPorts,
    bucket_id: str,
) -> str:
    source_sha256 = payload.attachment_id
    if payload.evidence_id is not None:
        record = PurchaseInvoiceEvidenceService(ports=ports.evidence_ports).view(
            bucket_id=bucket_id,
            evidence_id=payload.evidence_id,
        )
        if (
            record.bucket_id != bucket_id
            or record.evidence_id != payload.evidence_id
            or record.attachment_id != record.source_sha256
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        source_sha256 = record.source_sha256
    if source_sha256 is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    return source_sha256


def build_ledger_evidence_extract_definition(
    ports_factory: InvoiceEvidenceOperationPortsFactory,
) -> OperationDefinition:
    """Register extraction of one stored invoice document into a draft for review."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        request_type=LedgerEvidenceExtractRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerEvidenceExtractExecutionResult,
        executor_type=LedgerEvidenceExtractExecutor,
        build=lambda: LedgerEvidenceExtractExecutor(ports_factory),
        capabilities=invoice_evidence_operation_capabilities(mutates=False),
        # A reader refusal's verdict names the setup that lets the read run; a
        # frontend in another process learns it only from the recorded detail.
        public_error_detail=True,
    )


def _project_extract(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not LedgerEvidenceExtractExecutionResult:
        raise ValueError("invalid invoice extraction result")
    projection = result.result
    require_invoice_evidence_terminal_success(
        result,
        receipt,
        definition_id=LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        profile_id=result.profile_id,
        effects=frozenset({OperationEffect.NONE}),
    )
    if projection.profile_id != result.profile_id:
        raise ValueError("invoice extraction result belongs to another profile")
    return projection


def _resolve_extract_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    if (
        request.definition_id != LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID
        or type(request.payload) is not LedgerEvidenceExtractRequest
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    return resolve_ledger_read_access(request, context, profile_id=request.payload.profile_id, periods=frozenset())


def build_ledger_evidence_extract_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind all-period tax disclosure and the draft result."""
    return OperationPublicDefinitionRegistrationV1.compose(
        definition=definition,
        request_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".request", schema_version=2, model_type=LedgerEvidenceExtractRequest
        ),
        result_schema=OperationSchemaBindingV1.bind(
            schema_id=definition.definition_id + ".result",
            schema_version=4,
            model_type=LedgerEvidenceExtractProjection,
        ),
        result_projector=_project_extract,
        access_resolver=_resolve_extract_access,
    )


__all__ = [
    "LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID",
    "LedgerEvidenceExtractExecutionResult",
    "LedgerEvidenceExtractExecutor",
    "LedgerEvidenceExtractProjection",
    "LedgerEvidenceExtractRequest",
    "build_ledger_evidence_extract_definition",
    "build_ledger_evidence_extract_registration",
]
