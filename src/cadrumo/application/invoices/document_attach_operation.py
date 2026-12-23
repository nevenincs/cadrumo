"""Registered exact-profile custody of an invoice's source document.

A received or issued invoice recorded through the Libro de facturas carries no
document until one is attached. The worker reads the file the person chose,
stores its bytes in the profile's encrypted attachment custody and records the
invoice on that attachment's manifest, which is how a confirmed PDF or
structured e-invoice already belongs to its invoice. No frontend computes the
digest, and no path stands in for the document.

A document already kept as purchase-invoice evidence is named by its evidence
id instead of a file: its bytes are in custody already, so the worker records
the invoice on that same attachment rather than reading a file again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.identity.digest import ContentDigest
from ...core.models import SOURCE_DIRECTORY_DESCRIPTION, STRICT_FROZEN_HIDDEN_INPUT_CONFIG, host_filled_schema
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ...domain.attachments.errors import AttachmentNotFoundError
from ..ledger.evidence import (
    MediaKind,
    PurchaseInvoiceEvidenceService,
    admit_evidence_file,
    ingest_evidence_file,
    require_readable_evidence_file,
)
from ..ledger.evidence_port_identity import require_exact_evidence_ports
from ..ledger.persistence_ports import LedgerPersistenceConflictError
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_succeeded_terminal_receipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .catalogue_lifecycle import resolve_catalogue_invoice
from .catalogue_selection import InvoiceLookupRefusalReason, InvoiceLookupRefusedError

if TYPE_CHECKING:
    from ...domain.attachments.protocols import AttachmentStoreProtocol
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ..ledger.evidence_ports import LedgerEvidencePorts
    from .catalogue_reads_ports import InvoiceCatalogueReader

INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID = "ledger.invoice.attach_document"

_PERSON_FRONTEND_ACTOR = "cli"
"""The custody label of a document a person's frontend attaches; an automation's is derived from its session."""
_EvidencePath = Annotated[str, Field(min_length=1, max_length=4_096)]


@dataclass(frozen=True, slots=True)
class InvoiceDocumentAttachPorts:
    """Attachment custody, the invoice catalogue and the manifest store of one bucket."""

    evidence: LedgerEvidencePorts
    invoice_reader: InvoiceCatalogueReader
    attachment_store: AttachmentStoreProtocol
    associate: Callable[[ContentDigest, str], bool]


class InvoiceDocumentAttachPortsFactory(Protocol):
    """Construct the complete document-attach bundle for one profile bucket."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceDocumentAttachPorts:
        """Return every capability bound to ``bucket_id``."""
        ...


class InvoiceDocumentAttachRequest(BaseModel):
    """One invoice and its document: a file the person chose, or evidence the profile already keeps.

    Exactly one of ``source_path`` (resolved against the host-filled
    ``source_directory``) and ``evidence_id`` names the document.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)
    source_path: _EvidencePath | None = None
    source_directory: _EvidencePath | None = Field(
        default=None, description=SOURCE_DIRECTORY_DESCRIPTION, json_schema_extra=host_filled_schema()
    )
    evidence_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _names_one_document(self) -> InvoiceDocumentAttachRequest:
        if self.source_directory is not None and self.source_path is None:
            raise ValueError("a source directory resolves a document file path, so it needs one")
        if (self.source_path is None) == (self.evidence_id is None):
            raise ValueError("a document is named by a file or by kept evidence, not both or neither")
        return self


class InvoiceDocumentAttachProjection(BaseModel):
    """The invoice and the document now recorded as its source."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)
    attachment_id: ContentDigest
    already_linked: bool


class InvoiceDocumentAttachExecutionResult(BaseModel):
    """Private result kept in the worker's encrypted operation record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: InvoiceDocumentAttachProjection

    @model_validator(mode="after")
    def _names_a_whole_invoice(self) -> InvoiceDocumentAttachExecutionResult:
        if not self.result.invoice_id.strip():
            raise ValueError("an attached document names its invoice")
        return self


class InvoiceDocumentAttachExecutor:
    """Place one document in exact-profile custody and record it as an invoice's source."""

    def __init__(
        self,
        ports_factory: InvoiceDocumentAttachPortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Bind the exact-profile capability factory and the session host's caller reader."""
        self._ports_factory = ports_factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self,
        request: OperationRequest[InvoiceDocumentAttachRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Refuse an unknown invoice or unkept file before any write, then store and link."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=_PERSON_FRONTEND_ACTOR)

        def preflight() -> tuple[InvoiceDocumentAttachPorts, str, tuple[Path, MediaKind] | ContentDigest]:
            ports = self._ports_factory(bucket_id=bucket_id, operation=context.authority_operation)
            require_exact_evidence_ports(ports.evidence, bucket_id=bucket_id)
            # Resolve the selector once and check document admission before taking the write fence.
            invoice = resolve_catalogue_invoice(
                ports.invoice_reader.load(operation=context.authority_operation), payload.invoice_id
            )
            if payload.evidence_id is not None:
                return ports, invoice.invoice_id, _kept_evidence_attachment(ports, bucket_id, payload.evidence_id)
            if payload.source_path is None:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            admitted = admit_evidence_file(
                payload.source_path,
                None if payload.source_directory is None else Path(payload.source_directory),
            )
            require_readable_evidence_file(ports=ports.evidence, admitted=admitted)
            return ports, invoice.invoice_id, admitted

        async def capture() -> str:
            ports, invoice_id, admitted = await asyncio.to_thread(preflight)
            async with context.cancellation.irreversible_section():
                # Another writer may have rekeyed the invoice after preflight.
                # The manifest must name the exact id resolved there.
                catalogue = await asyncio.to_thread(ports.invoice_reader.load, operation=context.authority_operation)
                invoice = catalogue.get(invoice_id)
                if invoice is None:
                    raise InvoiceLookupRefusedError(reason=InvoiceLookupRefusalReason.NOT_FOUND, invoice_id=invoice_id)
                if invoice.bucket_id not in (None, bucket_id):
                    raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
                # The bytes and their manifest are durable once ingestion starts.
                await context.events.effect(OperationEffect.UNKNOWN)
                captured_file = not isinstance(admitted, str)
                digest = (
                    admitted
                    if isinstance(admitted, str)
                    else await asyncio.to_thread(
                        ingest_evidence_file,
                        ports=ports.evidence,
                        bucket_id=bucket_id,
                        admitted=admitted,
                        now=now(),
                        actor=actor,
                    )
                )
                try:
                    already = await asyncio.to_thread(ports.associate, digest, invoice_id)
                except (InvoiceLookupRefusedError, AttachmentNotFoundError, LedgerPersistenceConflictError):
                    if not captured_file:
                        await context.events.effect(OperationEffect.NONE)
                    raise
                await context.events.effect(OperationEffect.UPDATED)
                return await context.operands.put(
                    InvoiceDocumentAttachExecutionResult(
                        result=InvoiceDocumentAttachProjection(
                            profile_id=payload.profile_id,
                            invoice_id=invoice_id,
                            attachment_id=digest,
                            already_linked=already,
                        )
                    ),
                    written_at=now(),
                )

        return await await_cancellation_complete(capture(), task_name="ledger-invoice-attach-document")


def _kept_evidence_attachment(ports: InvoiceDocumentAttachPorts, bucket_id: str, evidence_id: str) -> ContentDigest:
    """The attachment that keeps an evidence record's bytes, refused when the record or its bytes are gone."""
    record = PurchaseInvoiceEvidenceService(ports=ports.evidence).view(bucket_id=bucket_id, evidence_id=evidence_id)
    ports.attachment_store.load_manifest(record.attachment_id)
    return record.attachment_id


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not InvoiceDocumentAttachExecutionResult:
        raise ValueError("invalid invoice document attach result")
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.result.profile_id)),
        effect=OperationEffect.UPDATED,
        message="invoice document attach has an incompatible terminal receipt",
    )
    return result.result


def build_invoice_document_attach_definition(
    ports_factory: InvoiceDocumentAttachPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare one bounded exact-profile custody operation for an invoice's document.

    The attachment is addressed by its content and the invoice link is a set
    member, so repeating the same document is a no-op without an idempotency key.
    """
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        request_type=InvoiceDocumentAttachRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoiceDocumentAttachExecutionResult,
        executor_type=InvoiceDocumentAttachExecutor,
        build=lambda: InvoiceDocumentAttachExecutor(ports_factory, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        public_error_detail=True,
    )


def resolve_invoice_document_attach_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile tax-value disclosure and COMMIT, as adding any ledger document does."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID,
        request_type=InvoiceDocumentAttachRequest,
    )


def build_invoice_document_attach_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, whole-profile access and exact receipt projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceDocumentAttachProjection,
        result_projector=_project_result,
        access_resolver=resolve_invoice_document_attach_access,
    )


__all__ = [
    "INVOICE_DOCUMENT_ATTACH_OPERATION_DEFINITION_ID",
    "InvoiceDocumentAttachExecutionResult",
    "InvoiceDocumentAttachExecutor",
    "InvoiceDocumentAttachPorts",
    "InvoiceDocumentAttachPortsFactory",
    "InvoiceDocumentAttachProjection",
    "InvoiceDocumentAttachRequest",
    "build_invoice_document_attach_definition",
    "build_invoice_document_attach_registration",
    "resolve_invoice_document_attach_access",
]
