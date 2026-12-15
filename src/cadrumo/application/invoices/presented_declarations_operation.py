"""Registered read naming the declarations registered as presented that an invoice's dates fall in.

Which declarations a date touches is decided here, from the profile's filing
records: a :class:`CalculationRevision` registered as presented (``PRESENTADO``, not superseded)
whose invoice comparison scope holds the invoice's devengo date (LIVA art. 75:
the operation date, else the issue date). That is the scope the sealed
revision's invoice fingerprint is compared over, so a saved invoice the editor
warned about is the one that declaration then reports as no longer matching
its records. It writes nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.bucket_pointer import require_active_bucket_id
from ...core.external_constants import OutputLanguage
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from ...domain.modelos.work_unit import WorkUnit, WorkUnitState
from ..aggregation.invoice_devengo import devengo_date_of
from ..aggregation.invoice_filing_fingerprint import iva_screen_scope_contains
from ..ledger.read_access import resolve_ledger_request_read_access
from ..modelo.period_wording import filing_period_words
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_succeeded_terminal_receipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .presented_declarations_contracts import (
    INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID,
    InvoiceDates,
    InvoicePresentedDeclaration,
    InvoicePresentedDeclarationsExecutionResult,
    InvoicePresentedDeclarationsRequest,
    InvoicePresentedDeclarationsResult,
)


@dataclass(frozen=True, slots=True)
class PresentedFilingRecords:
    """One profile's work units, by id, and its calculation revisions, by id."""

    work_units: Mapping[str, WorkUnit]
    revisions: Mapping[str, CalculationRevision]


type PresentedFilingRecordsReader = Callable[[str, PinnedAuthorityOperation], PresentedFilingRecords]
"""Read one profile's filing records under the read's pinned authority."""


def presented_declarations_touched(
    *,
    bucket_id: str,
    dates: Iterable[InvoiceDates],
    records: PresentedFilingRecords,
    operation: PinnedAuthorityOperation,
    language: OutputLanguage,
) -> tuple[InvoicePresentedDeclaration, ...]:
    """Name every declaration of ``bucket_id`` registered as presented whose invoice scope holds a date's devengo.

    A work unit of another profile, or one discarded, is no declaration of this one.
    """
    devengos = {devengo_date_of(issued_at=item.issued_at, operation_date=item.operation_date) for item in dates}
    touched: list[InvoicePresentedDeclaration] = []
    for revision in records.revisions.values():
        if revision.state is not CalculationRevisionState.PRESENTADO:
            continue
        work_unit = records.work_units.get(revision.work_unit_id)
        if work_unit is None or work_unit.bucket_id != bucket_id or work_unit.state is WorkUnitState.DESCARTADO:
            continue
        registry_revision = operation.revision(work_unit.modelo, work_unit.revision_id)
        if not any(
            iva_screen_scope_contains(registry_revision, work_unit=work_unit, devengo=devengo, authority=operation)
            for devengo in devengos
        ):
            continue
        touched.append(
            InvoicePresentedDeclaration(
                modelo=str(work_unit.modelo),
                filing_year=work_unit.filing_year,
                period=work_unit.period.registry_token,
                period_words=filing_period_words(work_unit.period, locale=language.value),
                calculation_revision_id=revision.calculation_revision_id,
            ),
        )
    return tuple(
        sorted(
            touched,
            key=lambda item: (item.modelo, item.filing_year, item.period, item.calculation_revision_id),
        ),
    )


class InvoicePresentedDeclarationsExecutor:
    """Answer one invoice's dates inside the exact profile's worker."""

    def __init__(self, reader: PresentedFilingRecordsReader) -> None:
        """Retain the composition-owned reader of the profile's filing records."""
        self._reader = reader

    async def execute(
        self,
        request: OperationRequest[InvoicePresentedDeclarationsRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Check the exact profile, then answer from its filing records; nothing is written."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        subject = profile_operation_subject(bucket_id)
        if (
            request.definition_id != INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID
            or context.identity.definition_id != INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID
            or request.subject_ref != subject
            or context.identity.subject_ref != subject
            or require_active_bucket_id() != bucket_id
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        await context.events.phase(INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID)
        operation = context.authority_operation

        def answer() -> InvoicePresentedDeclarationsResult:
            with validating_governed_facts(operation):
                declarations = presented_declarations_touched(
                    bucket_id=bucket_id,
                    dates=payload.dates,
                    records=self._reader(bucket_id, operation),
                    operation=operation,
                    language=payload.output_language,
                )
            return InvoicePresentedDeclarationsResult(
                profile_id=payload.profile_id,
                output_language=payload.output_language,
                declarations=declarations,
            )

        result = await asyncio.to_thread(answer)
        return await context.operands.put(InvoicePresentedDeclarationsExecutionResult(result=result), written_at=now())


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not InvoicePresentedDeclarationsExecutionResult:
        raise ValueError("invalid invoice presented declarations result")
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.result.profile_id)),
        effect=OperationEffect.NONE,
        message="invoice presented declarations has an incompatible terminal receipt",
    )
    return result.result


def build_invoice_presented_declarations_definition(reader: PresentedFilingRecordsReader) -> OperationDefinition:
    """Declare the exact-profile read; the dates stay in encrypted custody."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID,
        request_type=InvoicePresentedDeclarationsRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=InvoicePresentedDeclarationsExecutionResult,
        executor_type=InvoicePresentedDeclarationsExecutor,
        build=lambda: InvoicePresentedDeclarationsExecutor(reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES,
    )


def resolve_invoice_presented_declarations_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Bind the read to the exact profile, as every ledger read is."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=INVOICE_PRESENTED_DECLARATIONS_OPERATION_DEFINITION_ID,
        request_type=InvoicePresentedDeclarationsRequest,
    )


def build_invoice_presented_declarations_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, exact-profile access and receipt projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=InvoicePresentedDeclarationsResult,
        result_projector=_project_result,
        access_resolver=resolve_invoice_presented_declarations_access,
    )


__all__ = [
    "InvoicePresentedDeclarationsExecutor",
    "PresentedFilingRecords",
    "PresentedFilingRecordsReader",
    "build_invoice_presented_declarations_definition",
    "build_invoice_presented_declarations_registration",
    "presented_declarations_touched",
    "resolve_invoice_presented_declarations_access",
]
