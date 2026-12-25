"""Guarded update of one canonical invoice inside profile worker custody."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.aggregation import IntracomOperationType
from ...core.async_cleanup import await_cancellation_complete
from ...core.errors.hierarchy import InternalInvariantError
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect
from ...core.period import Period
from ...core.time.clock import now
from ...domain.invoices.enums import PaymentStatus
from ...domain.invoices.party_limits import INVOICE_COUNTERPARTY_NAME_MAX_LENGTH
from ..ledger.persistence_ports import LedgerPersistenceConflictError
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.first_write_effect import FirstWriteEffectAnnouncement
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.public_scalar import PublicDecimal, require_stated_decimal
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .catalogue_add_contracts import DeclaredFxRate
from .catalogue_lifecycle import CatalogueInvoicePatch, update_catalogue_invoice
from .catalogue_lifecycle_ports import CatalogueLifecyclePortsFactory
from .catalogue_read_projection import CatalogueInvoiceSnapshot

INVOICE_UPDATE_OPERATION_DEFINITION_ID = "ledger.invoice.update"

_PERSON_FRONTEND_ACTOR = "runtime"


class InvoiceUpdateValues(BaseModel):
    """Wire-safe correction values; selection is carried by the patch field mask."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    counterparty_name: str | None = Field(default=None, max_length=INVOICE_COUNTERPARTY_NAME_MAX_LENGTH)
    counterparty_country: str | None = None
    notes: str | None = None
    payment_status: PaymentStatus | None = None
    iva_category: str | None = Field(default=None, min_length=1)
    operation_type: IntracomOperationType | None = None
    operation_date: date | None = None
    retention_rate: PublicDecimal | None = None
    retention_amount: PublicDecimal | None = None
    series: str | None = None
    invoice_class: str | None = Field(default=None, min_length=1)
    rectifies_invoice_number: str | None = None
    #: The rectification facts, as the stable tokens the registry declares and
    #: the lifecycle patch projects; a received-side reception date beside them.
    rectification_method: str | None = Field(default=None, min_length=1)
    rectification_cause: str | None = Field(default=None, min_length=1)
    rectification_direction: str | None = Field(default=None, min_length=1)
    document_received_on: date | None = None
    #: The recorded elections and the art. 80.Tres attestation. Each elected
    #: period crosses the wire as the canonical ``"YYYY <code>"`` display form
    #: of :class:`~cadrumo.core.period.Period`, the way every other typed value
    #: here travels in its wire-safe shape.
    issuer_increase_election: str | None = Field(default=None, min_length=1)
    issuer_minoracion_election: str | None = Field(default=None, min_length=1)
    issuer_minoracion_regularisation_period: str | None = Field(default=None, min_length=1)
    recipient_increase_period: str | None = Field(default=None, min_length=1)
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: str | None = Field(default=None, min_length=1)
    payment_id: str | None = None
    declared_fx_rate: DeclaredFxRate = None
    taxable_base: PublicDecimal | None = None
    iva_rate: PublicDecimal | None = None
    iva_amount: PublicDecimal | None = None
    total: PublicDecimal | None = None

    _stated_decimals = field_validator("*")(require_stated_decimal)


#: The correction fields that cross the wire as explicit decimals.
_DECIMAL_FIELDS = (
    "retention_rate",
    "retention_amount",
    "declared_fx_rate",
    "taxable_base",
    "iva_rate",
    "iva_amount",
    "total",
)
#: The correction fields that cross the wire as a period's display form.
_PERIOD_FIELDS = (
    "issuer_minoracion_regularisation_period",
    "recipient_increase_period",
    "exercised_deduction_period",
)


class InvoiceUpdatePatch(BaseModel):
    """Explicit field mask preserves omitted values through full wire serialization."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    values: InvoiceUpdateValues
    fields: frozenset[str]

    @model_validator(mode="after")
    def _field_mask(self) -> InvoiceUpdatePatch:
        if not self.fields or not self.fields <= CatalogueInvoicePatch.model_fields.keys():
            raise ValueError("invoice patch must select supported correction fields")
        if any(value is not None and name not in self.fields for name, value in self.values.model_dump().items()):
            raise ValueError("invoice patch contains an unselected value")
        return self

    @classmethod
    def from_patch(cls, patch: CatalogueInvoicePatch) -> InvoiceUpdatePatch:
        """Capture the caller's intentional fields before transport expands defaults."""
        values = patch.model_dump(exclude_unset=True)
        for name in _DECIMAL_FIELDS:
            value = values.get(name)
            if value is not None:
                values[name] = PublicDecimal(decimal=str(value))
        for name in _PERIOD_FIELDS:
            period = getattr(patch, name)
            if period is not None:
                values[name] = str(period)
        return cls(values=InvoiceUpdateValues.model_validate(values), fields=frozenset(patch.model_fields_set))

    def to_patch(self) -> CatalogueInvoicePatch:
        """Restore canonical lifecycle omission semantics after transport."""
        values = self.values.model_dump(include=set(self.fields))
        for name in _DECIMAL_FIELDS:
            value = getattr(self.values, name)
            if name in self.fields and value is not None:
                values[name] = Decimal(value.decimal)
        for name in _PERIOD_FIELDS:
            displayed = getattr(self.values, name)
            if name in self.fields and displayed is not None:
                values[name] = Period.from_string(displayed)
        return CatalogueInvoicePatch.model_validate(values)


class InvoiceUpdateRequest(BaseModel):
    """Exact profile and selected record or unambiguous prefix."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str = Field(min_length=1, max_length=64)
    patch: InvoiceUpdatePatch
    expected_invoice: CatalogueInvoiceSnapshot | None = Field(default=None, exclude_if=lambda value: value is None)


class InvoiceUpdateResult(BaseModel):
    """Committed record snapshot, held as an encrypted operation operand."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    profile_id: UUID
    invoice_id: str
    invoice: CatalogueInvoiceSnapshot
    bucket_event_ids: tuple[str, ...] = Field(min_length=1)
    #: The id the selected invoice had before a corrected base re-identified it;
    #: ``None`` when the invoice kept its id. The selector names this one then.
    corrected_from_invoice_id: str | None = None

    @model_validator(mode="after")
    def _identity(self) -> InvoiceUpdateResult:
        selected = self.invoice.invoice_id if self.corrected_from_invoice_id is None else self.corrected_from_invoice_id
        if (
            not self.invoice_id.strip()
            or not selected.startswith(self.invoice_id.strip())
            or self.corrected_from_invoice_id == self.invoice.invoice_id
            or (self.invoice.bucket_id is not None and self.invoice.bucket_id != str(self.profile_id))
        ):
            raise ValueError("updated invoice differs from requested identity")
        return self


class InvoiceUpdateExecutor:
    """Use the existing lifecycle service under the runtime commit fence."""

    def __init__(
        self,
        factory: CatalogueLifecyclePortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the worker's lifecycle port composition and caller reader."""
        self._factory = factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(self, request: OperationRequest[InvoiceUpdateRequest], context: OperationExecutorContext) -> str:
        """Keep the commit fence through correction and encrypted receipt publication."""
        payload = request.payload
        profile = str(payload.profile_id)
        if request.definition_id != INVOICE_UPDATE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(INVOICE_UPDATE_OPERATION_DEFINITION_ID)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=_PERSON_FRONTEND_ACTOR)

        writes = FirstWriteEffectAnnouncement(context, asyncio.get_running_loop())
        confirmed_write = False
        uncertain_write = False

        def admit_write(write: Callable[[], None]) -> None:
            nonlocal confirmed_write, uncertain_write
            try:
                writes.write(write)
            except LedgerPersistenceConflictError:
                raise
            except BaseException:
                uncertain_write = True
                raise
            else:
                confirmed_write = True

        def update() -> InvoiceUpdateResult:
            ports = self._factory(bucket_id=profile, mutation_writer=admit_write, operation=context.authority_operation)
            if ports.correction_commit is None:
                raise InternalInvariantError("registered invoice update requires a guarded source commit port")
            updated = update_catalogue_invoice(
                bucket_id=profile,
                invoice_id=payload.invoice_id,
                patch=payload.patch.to_patch(),
                ports=ports,
                actor=actor,
                displayed_invoice=payload.expected_invoice,
                authority=context.authority_operation,
            )
            if updated.snapshot is None:
                raise InternalInvariantError("guarded invoice update did not return its commit snapshot")
            return InvoiceUpdateResult(
                profile_id=payload.profile_id,
                invoice_id=payload.invoice_id,
                corrected_from_invoice_id=updated.corrected_from_invoice_id,
                invoice=updated.snapshot,
                bucket_event_ids=updated.bucket_event_ids,
            )

        async def commit() -> str:
            async with context.cancellation.irreversible_section():
                # A correction refused before the first write leaves the effect
                # at none; the first write journals that records may change.
                try:
                    result = await asyncio.to_thread(update)
                except BaseException:
                    if confirmed_write:
                        await context.events.effect(OperationEffect.UPDATED)
                    elif writes.began and not uncertain_write:
                        await context.events.effect(OperationEffect.NONE)
                    raise
                await context.events.effect(OperationEffect.UPDATED)
                return await context.operands.put(result, written_at=now())

        return await await_cancellation_complete(commit(), task_name="invoice-update-publication")


def build_invoice_update_definition(
    factory: CatalogueLifecyclePortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare one durable, guarded update with honest uncertain effects.

    ``execution_caller_reader`` names the frontend and session that admitted an
    execution, so an automation's correction event is recorded under its session's
    label.
    """
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=INVOICE_UPDATE_OPERATION_DEFINITION_ID,
        request_type=InvoiceUpdateRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoiceUpdateResult,
        executor_type=InvoiceUpdateExecutor,
        build=lambda: InvoiceUpdateExecutor(factory, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        public_error_detail=True,
    )


def resolve_invoice_update_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile ledger rights and a fresh commit fence."""
    return resolve_ledger_request_commit_access(
        request, context, definition_id=INVOICE_UPDATE_OPERATION_DEFINITION_ID, request_type=InvoiceUpdateRequest
    )


def build_invoice_update_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Enroll exact request and result schemas at the canonical registry."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoiceUpdateResult,
        access_resolver=resolve_invoice_update_access,
    )
