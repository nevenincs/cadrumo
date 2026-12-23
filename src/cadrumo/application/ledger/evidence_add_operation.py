"""Registered exact-profile creation of purchase-invoice evidence."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.bucket_pointer import require_active_bucket_id
from ...core.decimal.grammar import CENT_FRACTION_DIGITS
from ...core.decimal.request_text import RequestDecimalText, canonical_request_decimal
from ...core.models import SOURCE_DIRECTORY_DESCRIPTION, STRICT_FROZEN_HIDDEN_INPUT_CONFIG, host_filled_schema
from ...core.operations import (
    OperationEffect,
    profile_operation_subject,
)
from ...core.time.clock import now
from ...domain.invoices.payload_normalisation import canonical_invoice_number
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES, OperationReplayPolicy
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import (
    OperationRequest,
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.result_size import refuse_oversized_result
from ..operations.secret_submission import (
    EVIDENCE_DOCUMENT_INPUT_KIND,
    EVIDENCE_STREAM_DEFINITION_ID,
    OperationEphemeralSecretDeclaration,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .evidence import (
    EVIDENCE_NEGATIVE_AMOUNT_REMEDY,
    LEDGER_EVIDENCE_LABEL_MAX,
    LEDGER_EVIDENCE_TEXT_MAX,
    MAX_SAME_DOCUMENT_EVIDENCE_IDS,
    MediaKind,
    PurchaseInvoiceEvidence,
    PurchaseInvoiceEvidenceResult,
    PurchaseInvoiceEvidenceService,
    admit_evidence_file,
    derive_keyed_purchase_invoice_evidence_id,
    media_kind_for_path,
    require_readable_evidence_file,
)
from .evidence_port_identity import require_exact_evidence_ports
from .evidence_ports import LedgerEvidencePortsFactory
from .evidence_read_operation import LedgerEvidenceRecordProjection
from .read_access import resolve_ledger_request_commit_access

LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID = "ledger.evidence.add"

_MAX_RESULT_BYTES = 60 * 1024
_PERSON_FRONTEND_ACTOR = "cli"
"""The audit label of evidence a person's frontend adds; an automation's is derived from its session."""
_EvidenceText = Annotated[str, Field(max_length=LEDGER_EVIDENCE_TEXT_MAX)]
_EvidencePath = Annotated[str, Field(min_length=1, max_length=4_096)]
_EvidenceLabel = Annotated[str, Field(max_length=LEDGER_EVIDENCE_LABEL_MAX)]
_InvoiceDate = Annotated[str, Field(min_length=1, max_length=16)]
_DECIMAL_REFUSAL = "{field} must use canonical non-negative decimal text"
_NEGATIVE_AMOUNT_REFUSAL = "{field} is negative: " + EVIDENCE_NEGATIVE_AMOUNT_REMEDY
_IdempotencyKey = Annotated[str, Field(max_length=256)]
_EvidenceEventId = Annotated[str, Field(min_length=1, max_length=64)]
_EvidenceEventIds = Annotated[tuple[_EvidenceEventId, ...], Field(max_length=1)]
_SameDocumentEvidenceIds = Annotated[
    tuple[Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")], ...], Field(max_length=MAX_SAME_DOCUMENT_EVIDENCE_IDS)
]


#: An add reads one file and writes one record: minutes, never longer. Past this the
#: supervisor stops renewing the lease and settles the add as interrupted with its
#: effect unknown, so a hung add cannot hold the profile's evidence writes for good.
#: It stays under the ten-minute owner lease.
EVIDENCE_ADD_STALL_BOUND = timedelta(minutes=4)


class _LedgerEvidenceAddMetadata(BaseModel):
    """Bounded private metadata common to both sources."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    source_path: _EvidencePath
    supplier: _EvidenceLabel | None = None
    invoice_number: _EvidenceLabel | None = None
    invoice_date: _InvoiceDate | None = None
    taxable_base: RequestDecimalText | None = None
    iva_rate: RequestDecimalText | None = None
    iva_amount: RequestDecimalText | None = None
    notes: _EvidenceText = ""
    idempotency_key: _IdempotencyKey | None = None

    @field_validator("invoice_date")
    @classmethod
    def _iso_invoice_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError("invoice_date must use YYYY-MM-DD") from None
        if parsed.isoformat() != value:
            raise ValueError("invoice_date must use YYYY-MM-DD")
        return value

    @field_validator("taxable_base", "iva_rate", "iva_amount")
    @classmethod
    def _canonical_decimal_text(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        field_name = info.field_name or "amount"
        is_rate = field_name == "iva_rate"
        canonical = canonical_request_decimal(
            value,
            field_name=field_name,
            signed=False,
            max_fraction_digits=CENT_FRACTION_DIGITS,
            refusal=_DECIMAL_REFUSAL,
            negative_refusal=None if is_rate else _NEGATIVE_AMOUNT_REFUSAL,
        )
        if is_rate and Decimal(canonical) > Decimal("100"):
            raise ValueError("iva_rate must not exceed 100")
        return canonical


class LedgerEvidenceAddRequest(_LedgerEvidenceAddMetadata):
    """Bounded private request using stable string wire forms for private values."""

    source_directory: _EvidencePath | None = Field(
        default=None, description=SOURCE_DIRECTORY_DESCRIPTION, json_schema_extra=host_filled_schema()
    )


class LedgerEvidenceAddStreamRequest(_LedgerEvidenceAddMetadata):
    """Private metadata for stdin evidence, with bytes supplied through the protected frame."""

    source_path: Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^/\\\\:\x00-\x1f\x7f]+$")]

    @field_validator("source_path")
    @classmethod
    def _supported_file_name(cls, value: str) -> str:
        if value != value.strip() or media_kind_for_path(value) is None:
            raise ValueError("evidence requires a file name with a supported document extension")
        return value


class LedgerEvidenceAddProjection(BaseModel):
    """Allowlisted bounded evidence result for the exact submitted profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    record: LedgerEvidenceRecordProjection
    bucket_event_ids: _EvidenceEventIds
    same_document_evidence_ids: _SameDocumentEvidenceIds

    @model_validator(mode="after")
    def _correlate_record(self) -> LedgerEvidenceAddProjection:
        if self.record.bucket_id != str(self.profile_id):
            raise ValueError("evidence add result belongs to another profile")
        return self


class LedgerEvidenceAddExecutionResult(BaseModel):
    """Private result wrapper kept in the worker's encrypted operation record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    result: LedgerEvidenceAddProjection

    @model_validator(mode="after")
    def _correlate_result(self) -> LedgerEvidenceAddExecutionResult:
        if self.result.profile_id != self.profile_id:
            raise ValueError("evidence add execution result belongs to another profile")
        return self


@dataclass(frozen=True, slots=True)
class _PreparedAdd:
    service: PurchaseInvoiceEvidenceService
    candidate: PurchaseInvoiceEvidence
    execution_result: LedgerEvidenceAddExecutionResult


class LedgerEvidenceAddExecutor:
    """Commit one evidence add through the canonical service in exact-profile custody."""

    def __init__(
        self,
        ports_factory: LedgerEvidencePortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
        definition_id: str = LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    ) -> None:
        """Bind the exact-profile evidence capability factory and the session host's caller reader."""
        self._ports_factory = ports_factory
        self._execution_caller_reader = execution_caller_reader
        self._definition_id = definition_id

    async def execute(
        self,
        request: OperationRequest[LedgerEvidenceAddRequest] | OperationRequest[LedgerEvidenceAddStreamRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Preflight the bounded result, then ingest and atomically append the record/event."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        _require_worker_identity(
            request_definition_id=request.definition_id,
            expected_definition_id=self._definition_id,
            request_subject_ref=request.subject_ref,
            context=context,
            bucket_id=bucket_id,
        )
        await context.events.phase(self._definition_id)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=_PERSON_FRONTEND_ACTOR)

        source_directory = (
            Path(payload.source_directory)
            if isinstance(payload, LedgerEvidenceAddRequest) and payload.source_directory is not None
            else None
        )

        def preflight(source_bytes: bytearray | None) -> _PreparedAdd:
            ports = self._ports_factory(bucket_id=bucket_id)
            evidence_repository = require_exact_evidence_ports(ports, bucket_id=bucket_id)
            candidate = _candidate_record(payload, bucket_id=bucket_id)
            # Every refusal about the file itself lands here, before the UNKNOWN
            # effect below: a missing file, an unsupported type, and bytes that
            # match no readable document shape change nothing, so they are
            # refusals and never an ambiguous write.
            admitted = (
                admit_evidence_file(payload.source_path, source_directory)
                if source_bytes is None
                else (Path(payload.source_path), candidate.media_kind)
            )
            require_readable_evidence_file(ports=ports, admitted=admitted, source_bytes=source_bytes)
            service = PurchaseInvoiceEvidenceService(ports=ports)
            event_ids = ("f" * 64,)
            execution_result = _execution_result(
                payload.profile_id, candidate, event_ids, ("f" * 16,) * MAX_SAME_DOCUMENT_EVIDENCE_IDS
            )
            _check_result_size(execution_result)
            if payload.idempotency_key is not None:
                prior_id = derive_keyed_purchase_invoice_evidence_id(
                    bucket_id=bucket_id,
                    idempotency_key=payload.idempotency_key,
                )
                prior = evidence_repository.get(bucket_id=bucket_id, evidence_id=prior_id)
                if prior is not None:
                    _require_record_identity(prior, bucket_id=bucket_id, evidence_id=prior_id)
                    _check_result_size(_execution_result(payload.profile_id, prior, (), ()))
            return _PreparedAdd(service=service, candidate=candidate, execution_result=execution_result)

        async def capture(source_bytes: bytearray | None) -> str:
            prepared = await asyncio.to_thread(preflight, source_bytes)
            async with context.cancellation.irreversible_section():
                # Attachment bytes and their manifest are durable secure-custody
                # writes inside add(), before the catalogue+event batch. UNKNOWN
                # is therefore required before entering the service. The file was
                # admitted and probed in the preflight; add() probes the bytes it
                # stores again, so a file changed in between is still refused
                # before custody is written.
                await context.events.effect(OperationEffect.UNKNOWN)
                result = await asyncio.to_thread(
                    prepared.service.add,
                    bucket_id=bucket_id,
                    source_path=payload.source_path,
                    source_directory=source_directory,
                    source_bytes=source_bytes,
                    supplier=prepared.candidate.supplier,
                    invoice_number=prepared.candidate.invoice_number,
                    invoice_date=prepared.candidate.invoice_date,
                    taxable_base=prepared.candidate.taxable_base,
                    iva_rate=prepared.candidate.iva_rate,
                    iva_amount=prepared.candidate.iva_amount,
                    notes=prepared.candidate.notes,
                    actor=actor,
                    idempotency_key=payload.idempotency_key,
                )
                await context.events.effect(OperationEffect.UPDATED)
                _require_add_result(result, payload=payload, bucket_id=bucket_id)
                execution_result = _execution_result(
                    payload.profile_id,
                    result.record,
                    result.bucket_event_ids,
                    result.same_document_evidence_ids,
                )
                _check_result_size(execution_result)
                return await context.operands.put(execution_result, written_at=now())

        async def run() -> str:
            if isinstance(payload, LedgerEvidenceAddStreamRequest):
                async with context.ephemeral_secret.consume_document() as document:
                    return await capture(document)
            return await capture(None)

        return await await_cancellation_complete(run(), task_name="ledger-evidence-add")


def _candidate_record(payload: _LedgerEvidenceAddMetadata, *, bucket_id: str) -> PurchaseInvoiceEvidence:
    """Validate domain constraints and maximum projection shape before ingestion."""
    occurred_at = now()
    return PurchaseInvoiceEvidence(
        evidence_id="0" * 16,
        bucket_id=bucket_id,
        source_path=payload.source_path,
        source_sha256="0" * 64,
        attachment_id="0" * 64,
        media_kind=media_kind_for_path(payload.source_path) or MediaKind.PDF,
        supplier=payload.supplier,
        invoice_number=payload.invoice_number,
        invoice_date=payload.invoice_date,
        taxable_base=None if payload.taxable_base is None else Decimal(payload.taxable_base),
        iva_rate=None if payload.iva_rate is None else Decimal(payload.iva_rate),
        iva_amount=None if payload.iva_amount is None else Decimal(payload.iva_amount),
        notes=payload.notes,
        created_at=occurred_at,
        updated_at=occurred_at,
    )


def _execution_result(
    profile_id: UUID,
    record: PurchaseInvoiceEvidence,
    event_ids: tuple[str, ...],
    same_document_ids: tuple[str, ...],
) -> LedgerEvidenceAddExecutionResult:
    projection = LedgerEvidenceAddProjection(
        profile_id=profile_id,
        record=LedgerEvidenceRecordProjection.from_record(record),
        bucket_event_ids=event_ids,
        same_document_evidence_ids=same_document_ids,
    )
    return LedgerEvidenceAddExecutionResult(profile_id=profile_id, result=projection)


def _require_add_result(
    result: PurchaseInvoiceEvidenceResult,
    *,
    payload: _LedgerEvidenceAddMetadata,
    bucket_id: str,
) -> None:
    expected_id = (
        derive_keyed_purchase_invoice_evidence_id(bucket_id=bucket_id, idempotency_key=payload.idempotency_key)
        if payload.idempotency_key is not None
        else None
    )
    _require_add_record_identity(
        result.record, bucket_id=bucket_id, expected_id=expected_id, new=bool(result.bucket_event_ids)
    )
    _require_add_event_receipt(result, payload=payload)
    _require_submitted_record_fields(result.record, payload=payload)


def _require_add_record_identity(
    record: PurchaseInvoiceEvidence,
    *,
    bucket_id: str,
    expected_id: str | None,
    new: bool,
) -> None:
    """A new record carries the key's id; evidence already held (no event) keeps the id it was stored under."""
    if (
        record.bucket_id != bucket_id
        or record.attachment_id != record.source_sha256
        or (expected_id is not None and new and record.evidence_id != expected_id)
        or re.fullmatch(r"[0-9a-f]{16}", record.evidence_id) is None
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)


def _require_add_event_receipt(
    result: PurchaseInvoiceEvidenceResult,
    *,
    payload: _LedgerEvidenceAddMetadata,
) -> None:
    """One event for a new record; none for a keyed replay or for evidence already held."""
    record = result.record
    if len(result.bucket_event_ids) > 1:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if any(not event_id or len(event_id) > 64 for event_id in result.bucket_event_ids):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if result.bucket_event_ids and record.source_path != payload.source_path:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)


def _require_submitted_record_fields(record: PurchaseInvoiceEvidence, *, payload: _LedgerEvidenceAddMetadata) -> None:
    _require_submitted_invoice_fields(record, payload=payload)
    _require_submitted_amounts(record, payload=payload)


def _require_submitted_invoice_fields(record: PurchaseInvoiceEvidence, *, payload: _LedgerEvidenceAddMetadata) -> None:
    if (
        record.supplier != payload.supplier
        or record.invoice_number
        != (None if payload.invoice_number is None else canonical_invoice_number(payload.invoice_number))
        or record.invoice_date != payload.invoice_date
        or record.notes != payload.notes
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)


def _require_submitted_amounts(record: PurchaseInvoiceEvidence, *, payload: _LedgerEvidenceAddMetadata) -> None:
    if (
        record.taxable_base != (None if payload.taxable_base is None else Decimal(payload.taxable_base))
        or record.iva_rate != (None if payload.iva_rate is None else Decimal(payload.iva_rate))
        or record.iva_amount != (None if payload.iva_amount is None else Decimal(payload.iva_amount))
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)


def _require_worker_identity(
    *,
    request_definition_id: str,
    expected_definition_id: str,
    request_subject_ref: str,
    context: OperationExecutorContext,
    bucket_id: str,
) -> None:
    subject = profile_operation_subject(bucket_id)
    if (
        request_definition_id != expected_definition_id
        or context.identity.definition_id != expected_definition_id
        or request_subject_ref != subject
        or context.identity.subject_ref != subject
        or require_active_bucket_id() != bucket_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _require_record_identity(record: PurchaseInvoiceEvidence, *, bucket_id: str, evidence_id: str) -> None:
    if record.bucket_id != bucket_id or record.evidence_id != evidence_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _check_result_size(result: BaseModel) -> None:
    refuse_oversized_result(result, _MAX_RESULT_BYTES - 128)


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /, *, definition_id: str) -> BaseModel:
    if type(result) is not LedgerEvidenceAddExecutionResult:
        raise ValueError("invalid ledger evidence add execution result")
    _require_add_success_receipt(receipt, profile_id=result.profile_id, definition_id=definition_id)
    return result.result


def _require_add_success_receipt(receipt: OperationTerminalReceipt, *, profile_id: UUID, definition_id: str) -> None:
    message = "ledger evidence add has an incompatible terminal receipt"
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=definition_id,
        subject_ref=profile_operation_subject(str(profile_id)),
        effect=OperationEffect.UPDATED,
        message=message,
    )


def build_ledger_evidence_add_definition(
    ports_factory: LedgerEvidencePortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
    streamed: bool = False,
) -> OperationDefinition:
    """Declare one bounded exact-profile evidence add for the selected source."""
    definition_id = EVIDENCE_STREAM_DEFINITION_ID if streamed else LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID
    capabilities = RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
    ephemeral_secret = None
    if streamed:
        # A request envelope contains only metadata. Domain idempotency still
        # compares the actual document digest on each freshly admitted operation.
        capabilities = capabilities.model_copy(update={"replay": OperationReplayPolicy.NONE})
        ephemeral_secret = OperationEphemeralSecretDeclaration(
            secret_kind=EVIDENCE_DOCUMENT_INPUT_KIND, lifetime=timedelta(minutes=1)
        )
    return build_single_phase_definition(
        person_act=OperationPersonAct.PERSONS if streamed else OperationPersonAct.NONE,
        definition_id=definition_id,
        request_type=LedgerEvidenceAddStreamRequest if streamed else LedgerEvidenceAddRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerEvidenceAddExecutionResult,
        executor_type=LedgerEvidenceAddExecutor,
        build=lambda: LedgerEvidenceAddExecutor(
            ports_factory, execution_caller_reader=execution_caller_reader, definition_id=definition_id
        ),
        capabilities=capabilities,
        stall_bound=EVIDENCE_ADD_STALL_BOUND,
        ephemeral_secret=ephemeral_secret,
        # A refusal for a document already held names the evidence that holds it.
        public_error_detail=True,
    )


def resolve_ledger_evidence_add_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile tax-value disclosure and COMMIT for evidence add."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
        request_type=LedgerEvidenceAddRequest,
    )


def build_ledger_evidence_add_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, whole-profile access, and exact receipt projection."""
    definition_id = definition.definition_id

    def resolve_stream_access(
        request: OperationRequest[BaseModel], context: OperationAccessContext, /
    ) -> ResolvedOperationAccess:
        return resolve_ledger_request_commit_access(
            request, context, definition_id=definition_id, request_type=LedgerEvidenceAddStreamRequest
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerEvidenceAddProjection,
        result_projector=lambda result, receipt: _project_result(result, receipt, definition_id=definition_id),
        access_resolver=resolve_stream_access if definition.ephemeral_secret else resolve_ledger_evidence_add_access,
    )


__all__ = [
    "LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID",
    "LedgerEvidenceAddExecutionResult",
    "LedgerEvidenceAddExecutor",
    "LedgerEvidenceAddProjection",
    "LedgerEvidenceAddRequest",
    "LedgerEvidenceAddStreamRequest",
    "build_ledger_evidence_add_definition",
    "build_ledger_evidence_add_registration",
    "resolve_ledger_evidence_add_access",
]
