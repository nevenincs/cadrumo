"""Guarded removal of one canonical invoice inside profile worker custody."""

from __future__ import annotations

import asyncio
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect
from ...core.time.clock import now
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .catalogue_lifecycle import remove_catalogue_invoice
from .catalogue_lifecycle_ports import CatalogueLifecyclePortsFactory
from .catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex

INVOICE_REMOVE_OPERATION_DEFINITION_ID = "ledger.invoice.remove"


class InvoiceRemoveRequest(BaseModel):
    """Exact profile and selected record or unambiguous prefix."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)


class InvoiceRemoveResult(BaseModel):
    """Committed record snapshot, held as an encrypted operation operand."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str
    invoice: CatalogueInvoiceSnapshot

    @model_validator(mode="after")
    def _identity(self) -> InvoiceRemoveResult:
        if (
            not self.invoice_id.strip()
            or not self.invoice.invoice_id.startswith(self.invoice_id.strip())
            or (self.invoice.bucket_id is not None and self.invoice.bucket_id != str(self.profile_id))
        ):
            raise ValueError("removed invoice differs from requested identity")
        return self


class InvoiceRemoveExecutor:
    """Use the existing lifecycle service under the runtime commit fence."""

    def __init__(self, factory: CatalogueLifecyclePortsFactory) -> None:
        """Retain the worker's lifecycle port composition."""
        self._factory = factory

    async def execute(self, request: OperationRequest[InvoiceRemoveRequest], context: OperationExecutorContext) -> str:
        """Keep the commit fence through deletion and encrypted receipt publication."""
        payload = request.payload
        profile = str(payload.profile_id)
        if request.definition_id != INVOICE_REMOVE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(INVOICE_REMOVE_OPERATION_DEFINITION_ID)

        def remove() -> InvoiceRemoveResult:
            ports = self._factory(bucket_id=profile, operation=context.authority_operation)
            removed = remove_catalogue_invoice(bucket_id=profile, invoice_id=payload.invoice_id, ports=ports)
            return InvoiceRemoveResult(
                profile_id=payload.profile_id,
                invoice_id=payload.invoice_id,
                invoice=CatalogueInvoiceSnapshot.from_invoice(
                    removed.invoice,
                    documents=InvoiceDocumentIndex.read(ports.documents, (removed.invoice.invoice_id,)),
                    authority=context.authority_operation,
                ),
            )

        async def commit() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                result = await asyncio.to_thread(remove)
                await context.events.effect(OperationEffect.UPDATED)
                return await context.operands.put(result, written_at=now())

        return await await_cancellation_complete(commit(), task_name="invoice-remove-publication")


def build_invoice_remove_definition(factory: CatalogueLifecyclePortsFactory) -> OperationDefinition:
    """Declare one durable, guarded removal with honest uncertain effects."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=INVOICE_REMOVE_OPERATION_DEFINITION_ID,
        request_type=InvoiceRemoveRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoiceRemoveResult,
        executor_type=InvoiceRemoveExecutor,
        build=lambda: InvoiceRemoveExecutor(factory),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        # A refused removal names the movements that link the invoice and the
        # unlink door, so its words reach the person rather than a bare code.
        public_error_detail=True,
    )


def resolve_invoice_remove_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile ledger rights and a fresh commit fence."""
    return resolve_ledger_request_commit_access(
        request, context, definition_id=INVOICE_REMOVE_OPERATION_DEFINITION_ID, request_type=InvoiceRemoveRequest
    )


def build_invoice_remove_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Enroll exact request and result schemas at the canonical registry."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceRemoveResult,
        access_resolver=resolve_invoice_remove_access,
    )
