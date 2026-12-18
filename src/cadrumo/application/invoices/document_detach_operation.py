"""Registered exact-profile removal of a document from an invoice.

The inverse of ``ledger.invoice.attach_document``: the document's manifest
stops naming the invoice, through the same revision-guarded manifest write the
attach uses. The stored bytes and the manifest stay in custody, so the same
document can be attached to the right invoice afterwards, and a document that
other invoices or movements still cite keeps those links.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ...domain.attachments.errors import AttachmentNotFoundError
from ...domain.invoices.errors import InvoiceError
from ..ledger.persistence_ports import LedgerPersistenceConflictError
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_succeeded_terminal_receipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .catalogue_lifecycle import resolve_catalogue_invoice
from .catalogue_selection import InvoiceLookupRefusedError

if TYPE_CHECKING:
    from ...domain.attachments.protocols import AttachmentStoreProtocol
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from .catalogue_reads_ports import InvoiceCatalogueReader

INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID = "ledger.invoice.detach_document"


class InvoiceDocumentDetachRefusalReason(StrEnum):
    """Finite reasons why a document cannot be removed from an invoice."""

    DOCUMENT_NOT_FOUND = "document_not_found"
    NOT_ATTACHED = "not_attached"


_REFUSAL_LOCALE_KEYS: Final[dict[InvoiceDocumentDetachRefusalReason, str]] = {
    InvoiceDocumentDetachRefusalReason.DOCUMENT_NOT_FOUND: (
        "application.invoices.document_detach.errors.document_not_found"
    ),
    InvoiceDocumentDetachRefusalReason.NOT_ATTACHED: (
        "application.invoices.document_detach.errors.document_not_attached"
    ),
}


class InvoiceDocumentDetachRefusedError(InvoiceError):
    """The named document is not kept, or is not recorded as that invoice's source."""

    def __init__(
        self,
        *,
        reason: InvoiceDocumentDetachRefusalReason,
        invoice_id: str,
        attachment_id: str,
    ) -> None:
        """Bind the reason to the exact invoice and document it was asked about."""
        self.reason = reason
        self.invoice_id = invoice_id
        self.attachment_id = attachment_id
        key = _REFUSAL_LOCALE_KEYS[reason]
        super().__init__(translated_message=key, context={"invoice_id": invoice_id, "attachment_id": attachment_id})


@dataclass(frozen=True, slots=True)
class InvoiceDocumentDetachPorts:
    """The invoice catalogue, the manifest store and the manifest write of one bucket."""

    invoice_reader: InvoiceCatalogueReader
    attachment_store: AttachmentStoreProtocol
    dissociate: Callable[[ContentDigest, str], bool]


class InvoiceDocumentDetachPortsFactory(Protocol):
    """Construct the complete document-detach bundle for one profile bucket."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceDocumentDetachPorts:
        """Return every capability bound to ``bucket_id``."""
        ...


class InvoiceDocumentDetachRequest(BaseModel):
    """One invoice and the document, named by the content address attach returned, to remove from it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)
    attachment_id: ContentDigest


class InvoiceDocumentDetachProjection(BaseModel):
    """The invoice and the document that no longer is recorded as its source."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)
    attachment_id: ContentDigest


class InvoiceDocumentDetachExecutionResult(BaseModel):
    """Private result kept in the worker's encrypted operation record."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: InvoiceDocumentDetachProjection

    @model_validator(mode="after")
    def _names_a_whole_invoice(self) -> InvoiceDocumentDetachExecutionResult:
        if not self.result.invoice_id.strip():
            raise ValueError("a detached document names its invoice")
        return self


class InvoiceDocumentDetachExecutor:
    """Drop one document's link to an invoice and keep the document."""

    def __init__(self, ports_factory: InvoiceDocumentDetachPortsFactory) -> None:
        """Bind the exact-profile capability factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[InvoiceDocumentDetachRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Refuse an unknown invoice or a document not recorded for it before any write, then unlink."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID)
        attachment_id = str(payload.attachment_id)

        def preflight() -> tuple[InvoiceDocumentDetachPorts, str]:
            ports = self._ports_factory(bucket_id=bucket_id, operation=context.authority_operation)
            # Resolve the selector once and check the document's link before taking the write fence.
            invoice = resolve_catalogue_invoice(
                ports.invoice_reader.load(operation=context.authority_operation), payload.invoice_id
            )
            try:
                manifest = ports.attachment_store.load_manifest(attachment_id)
            except AttachmentNotFoundError:
                raise InvoiceDocumentDetachRefusedError(
                    reason=InvoiceDocumentDetachRefusalReason.DOCUMENT_NOT_FOUND,
                    invoice_id=invoice.invoice_id,
                    attachment_id=attachment_id,
                ) from None
            if invoice.invoice_id not in manifest.linked_invoice_ids:
                raise InvoiceDocumentDetachRefusedError(
                    reason=InvoiceDocumentDetachRefusalReason.NOT_ATTACHED,
                    invoice_id=invoice.invoice_id,
                    attachment_id=attachment_id,
                )
            return ports, invoice.invoice_id

        async def commit() -> str:
            ports, invoice_id = await asyncio.to_thread(preflight)
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    was_linked = await asyncio.to_thread(ports.dissociate, payload.attachment_id, invoice_id)
                except (InvoiceLookupRefusedError, AttachmentNotFoundError, LedgerPersistenceConflictError):
                    await context.events.effect(OperationEffect.NONE)
                    raise
                if not was_linked:
                    # Another writer removed the link between the preflight and the write.
                    await context.events.effect(OperationEffect.NONE)
                    raise InvoiceDocumentDetachRefusedError(
                        reason=InvoiceDocumentDetachRefusalReason.NOT_ATTACHED,
                        invoice_id=invoice_id,
                        attachment_id=attachment_id,
                    )
                await context.events.effect(OperationEffect.UPDATED)
                return await context.operands.put(
                    InvoiceDocumentDetachExecutionResult(
                        result=InvoiceDocumentDetachProjection(
                            profile_id=payload.profile_id,
                            invoice_id=invoice_id,
                            attachment_id=payload.attachment_id,
                        )
                    ),
                    written_at=now(),
                )

        return await await_cancellation_complete(commit(), task_name="ledger-invoice-detach-document")


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not InvoiceDocumentDetachExecutionResult:
        raise ValueError("invalid invoice document detach result")
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.result.profile_id)),
        effect=OperationEffect.UPDATED,
        message="invoice document detach has an incompatible terminal receipt",
    )
    return result.result


def build_invoice_document_detach_definition(ports_factory: InvoiceDocumentDetachPortsFactory) -> OperationDefinition:
    """Declare one bounded exact-profile custody operation that unlinks an invoice's document.

    The link is a set member of the document's manifest, so the removal is
    addressed by content and the document's bytes are never touched.
    """
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
        request_type=InvoiceDocumentDetachRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoiceDocumentDetachExecutionResult,
        executor_type=InvoiceDocumentDetachExecutor,
        build=lambda: InvoiceDocumentDetachExecutor(ports_factory),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        public_error_detail=True,
    )


def resolve_invoice_document_detach_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile tax-value disclosure and COMMIT, as attaching a document does."""
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID,
        request_type=InvoiceDocumentDetachRequest,
    )


def build_invoice_document_detach_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, whole-profile access and exact receipt projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceDocumentDetachProjection,
        result_projector=_project_result,
        access_resolver=resolve_invoice_document_detach_access,
    )


__all__ = [
    "INVOICE_DOCUMENT_DETACH_OPERATION_DEFINITION_ID",
    "InvoiceDocumentDetachExecutionResult",
    "InvoiceDocumentDetachExecutor",
    "InvoiceDocumentDetachPorts",
    "InvoiceDocumentDetachPortsFactory",
    "InvoiceDocumentDetachProjection",
    "InvoiceDocumentDetachRefusalReason",
    "InvoiceDocumentDetachRefusedError",
    "InvoiceDocumentDetachRequest",
    "build_invoice_document_detach_definition",
    "build_invoice_document_detach_registration",
    "resolve_invoice_document_detach_access",
]
