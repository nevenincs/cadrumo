"""Publish a selected saved calculation as an explicitly labeled local review workbook."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.external_constants import OutputLanguage
from ...core.hex import Hex64Str
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operations import (
    OperationEffect,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CalculationRevisionState
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..modelo.export_sink import LocalFileExportReceipt, LocalFileExportSink
from ..modelo.local_file_export_publication import LOCAL_FILE_EXPORT_CAPABILITIES, publish_local_file_export
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationIdentity,
    OperationRequest,
    OperationTerminalReceipt,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_payload, require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..storage.calc_sheets.review_labels import ReviewWorkbookLabels
from ..storage.calc_sheets.review_workbook import build_review_workbook, review_invoice_name
from ..storage.calc_sheets.workbook_export import SheetWorkbookMaterializer
from ..user_profile.access_errors import ProfileAccessRefusedError
from .review_snapshot import CalculationReviewSelection, ReviewSnapshot
from .terminal_result_validation import terminal_receipt_has_result_only

CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID = "export.calculation-review-xlsx"


class CalculationReviewXlsxRequest(CredentialFreeOperationRequest):
    """Exact saved selection and an operator-chosen absolute destination."""

    model_config = STRICT_FROZEN_CONFIG
    profile_id: UUID
    calculation_revision_id: CalculationRevisionId
    filing_record_id: Hex64Str | None = None
    output_path: str = Field(min_length=1, max_length=4096, pattern=r"\S")
    replace_existing: bool = False
    report_language: OutputLanguage = OutputLanguage.ES

    @model_validator(mode="after")
    def _absolute_path(self) -> Self:
        if not Path(self.output_path).is_absolute():
            raise ValueError("review output path must be resolved by the requesting frontend")
        return self


class CalculationReviewXlsxResult(BaseModel):
    """Published-byte identity and the saved calculation's lifecycle, without taxpayer values."""

    model_config = STRICT_FROZEN_CONFIG
    profile_id: UUID
    calculation_revision_id: CalculationRevisionId
    work_unit_id: WorkUnitId
    output_path: str = Field(min_length=1)
    byte_size: NonNegativeInt
    file_sha256: ContentDigest
    snapshot_digest: ContentDigest
    title: str = Field(min_length=1)
    calculation_state: CalculationRevisionState


class CalculationReviewXlsxExecutionResult(BaseModel):
    """Private settlement bound to the invocation that published the local artifact."""

    model_config = STRICT_FROZEN_CONFIG
    identity: OperationIdentity
    result: CalculationReviewXlsxResult


@dataclass(frozen=True, slots=True)
class CalculationReviewXlsxPorts:
    """Local custody and materializer bound to one profile and authority operation.

    ``load_invoices`` reads the profile's invoice catalogue by id, so the review
    names each linked invoice by its number and counterparty.
    """

    profile_id: UUID
    operation: PinnedAuthorityOperation
    load_snapshot: Callable[[CalculationRevisionId, Hex64Str | None], ReviewSnapshot]
    load_invoices: Callable[[], Mapping[str, Invoice]]
    materialize: SheetWorkbookMaterializer


class CalculationReviewXlsxPortsFactory(Protocol):
    """Compose encrypted saved-revision reads and the local-only workbook transport."""

    def __call__(self, *, profile_id: UUID, operation: PinnedAuthorityOperation) -> CalculationReviewXlsxPorts:
        """Bind local custody to the exact admitted profile and authority."""
        ...


class CalculationReviewXlsxExecutor:
    """Render before publication, recheck admission and retain truthful effect state."""

    def __init__(self, factory: CalculationReviewXlsxPortsFactory) -> None:
        """Retain the composition factory without opening custody or a transport."""
        self._factory = factory

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        """Publish only the exact saved baseline named by the admitted request."""
        payload = require_access_request_payload(
            request,
            definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
            payload_type=CalculationReviewXlsxRequest,
        )
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID)
        ports = self._factory(profile_id=payload.profile_id, operation=context.authority_operation)
        if ports.profile_id != payload.profile_id or ports.operation is not context.authority_operation:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        sink = LocalFileExportSink(path=Path(payload.output_path), replace_existing=payload.replace_existing)
        sink.require_writable()
        snapshot = await asyncio.to_thread(
            ports.load_snapshot, payload.calculation_revision_id, payload.filing_record_id
        )
        selection = snapshot.selection
        if (
            not isinstance(selection, CalculationReviewSelection)
            or selection.profile_id != payload.profile_id
            or selection.calculation_revision_id != payload.calculation_revision_id
            or snapshot.calculation_lifecycle is None
            or (
                payload.filing_record_id is not None
                and snapshot.calculation_lifecycle.filing_record_id != payload.filing_record_id
            )
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
        lifecycle = snapshot.calculation_lifecycle
        linked = {row.invoice_id for row in snapshot.ledger_rows if row.invoice_id is not None}
        # The catalogue is read only when a movement names an invoice.
        invoices: Mapping[str, Invoice] = dict[str, Invoice]()
        if linked:
            invoices = await asyncio.to_thread(ports.load_invoices)
        plan = build_review_workbook(
            snapshot,
            publication_id=uuid4(),
            exported_at=now(),
            label=ReviewWorkbookLabels(payload.report_language),
            language=payload.report_language,
            invoice_names={key: review_invoice_name(invoices[key]) for key in linked if key in invoices},
            authority=ports.operation,
        )
        data = await asyncio.to_thread(ports.materialize, plan)

        def published_result(receipt: LocalFileExportReceipt) -> CalculationReviewXlsxExecutionResult:
            result = CalculationReviewXlsxResult(
                profile_id=payload.profile_id,
                calculation_revision_id=payload.calculation_revision_id,
                work_unit_id=selection.work_unit_id,
                output_path=str(receipt.path),
                byte_size=receipt.byte_size,
                file_sha256=receipt.sha256,
                snapshot_digest=snapshot.snapshot_digest,
                title=plan.metadata.title,
                calculation_state=lifecycle.state,
            )
            return CalculationReviewXlsxExecutionResult(identity=context.identity, result=result)

        return await publish_local_file_export(
            request,
            context,
            profile_id=payload.profile_id,
            sink=sink,
            data=data,
            result=published_result,
            task_name="calculation-review-xlsx-publication",
        )


def build_calculation_review_xlsx_definition(factory: CalculationReviewXlsxPortsFactory) -> OperationDefinition:
    """Enroll local review exports for saved drafts and historical sealed calculations."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
        request_type=CalculationReviewXlsxRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=CalculationReviewXlsxExecutionResult,
        executor_type=CalculationReviewXlsxExecutor,
        build=lambda: CalculationReviewXlsxExecutor(factory),
        capabilities=LOCAL_FILE_EXPORT_CAPABILITIES,
        # The request names a saved calculation and a destination, nothing the
        # person typed, so a workbook that cannot be built says why in words.
        public_error_detail=True,
    )


def _resolve_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    return resolve_ledger_request_commit_access(
        request,
        context,
        definition_id=CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID,
        request_type=CalculationReviewXlsxRequest,
    )


def _project_result(value: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(value) is not CalculationReviewXlsxExecutionResult:
        raise ValueError("invalid local calculation review result")
    if (
        receipt.identity != value.identity
        or receipt.identity.definition_id != CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID
        or receipt.identity.subject_ref != profile_operation_subject(str(value.result.profile_id))
        or receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.effect is not OperationEffect.UPDATED
        or not terminal_receipt_has_result_only(receipt)
    ):
        raise ValueError("local calculation review result differs from its terminal receipt")
    return value.result


def build_calculation_review_xlsx_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Expose only the settled review publication receipt through admitted local clients."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=CalculationReviewXlsxResult,
        access_resolver=_resolve_access,
        result_projector=_project_result,
    )
