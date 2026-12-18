"""Purchase invoice evidence through one retained installed TUI session."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel

from cadrumo.application.ledger.evidence import MediaKind, media_kind_for_path
from cadrumo.application.ledger.evidence_add_operation import (
    LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    LedgerEvidenceAddProjection,
    LedgerEvidenceAddRequest,
)
from cadrumo.application.ledger.evidence_page_contracts import (
    EVIDENCE_PAGE_MIN_WIDTH,
    LEDGER_EVIDENCE_PAGE_OPERATION_DEFINITION_ID,
    LedgerEvidencePageProjection,
    LedgerEvidencePageRequest,
)
from cadrumo.application.ledger.evidence_read_operation import (
    LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
    LedgerEvidenceListProjection,
    LedgerEvidenceListRequest,
    LedgerEvidenceRecordProjection,
)
from cadrumo.application.ledger.invoice_evidence_confirm_operation import (
    LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    LedgerEvidenceConfirmProjection,
    LedgerEvidenceConfirmRequest,
)
from cadrumo.application.ledger.invoice_evidence_extract_operation import (
    LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
    LedgerEvidenceExtractProjection,
    LedgerEvidenceExtractRequest,
)
from cadrumo.application.operations.frontend_projection import OperationPublicProjectionV1
from cadrumo.application.operations.page_contract import PAGE_LIMIT_MAX
from cadrumo.application.operations.public_scalar import PublicDecimal
from cadrumo.core.hex import is_hex16, is_hex64
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.entrypoints.tui.ledger.models import (
    LedgerEvidenceConfirmationV1,
    LedgerEvidenceConfirmedV1,
    LedgerEvidenceDraftV1,
    LedgerEvidenceRecordRowV1,
    LedgerEvidenceRecordStatus,
)
from cadrumo_client.commands.page_batches import page_items
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frontend_client import FrontendClient

from .operations.runtime_profile_session import RuntimeProfileSession

_ResultT = TypeVar("_ResultT", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class _ReviewedEvidence:
    """The opaque review binding retained for one exact TUI session."""

    profile_id: UUID
    session_id: UUID
    evidence_id: str
    source_sha256: str
    draft_review_sha256: str


def _require_review(
    reviewed: _ReviewedEvidence | None,
    *,
    profile_id: UUID,
    session_id: UUID,
    evidence_id: str,
) -> _ReviewedEvidence:
    if (
        reviewed is None
        or reviewed.profile_id != profile_id
        or reviewed.session_id != session_id
        or reviewed.evidence_id != evidence_id
    ):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    return reviewed


def _validate_confirmation_projection(
    projection: LedgerEvidenceConfirmProjection,
    reviewed: _ReviewedEvidence,
    confirmation: LedgerEvidenceConfirmationV1,
    profile_id: UUID,
) -> None:
    if (
        projection.profile_id != profile_id
        or projection.evidence_id != confirmation.evidence_id
        or projection.attachment_id is not None
        or projection.source_sha256 != reviewed.source_sha256
        or projection.reviewed_draft_sha256 != reviewed.draft_review_sha256
    ):
        raise RefusalError(RefusalCode.INVALID_FRAME)


def _validate_confirmed_invoice(
    projection: LedgerEvidenceConfirmProjection,
    reviewed: _ReviewedEvidence,
    confirmation: LedgerEvidenceConfirmationV1,
    profile_id: UUID,
) -> None:
    invoice = projection.confirmation.invoice
    if (
        invoice.bucket_id is None
        or str(invoice.bucket_id) != str(profile_id)
        or invoice.kind is not confirmation.kind
        or invoice.counterparty_country != confirmation.country_code
        or invoice.source_sha256 != reviewed.source_sha256
    ):
        raise RefusalError(RefusalCode.INVALID_FRAME)


def _confirmed_result(projection: LedgerEvidenceConfirmProjection) -> LedgerEvidenceConfirmedV1:
    invoice = projection.confirmation.invoice
    discrepancy = projection.confirmation.total_discrepancy
    return LedgerEvidenceConfirmedV1(
        invoice_id=invoice.invoice_id,
        invoice_number=invoice.invoice_number,
        grand_total=Decimal(invoice.grand_total.decimal),
        currency=invoice.currency,
        created=projection.confirmation.created,
        printed_total_disagrees=discrepancy is not None and Decimal(discrepancy.difference.decimal) != 0,
    )


class RuntimeEvidenceTuiDoorV1:
    """Submit registered evidence operations under the original TUI profile lease."""

    def __init__(self, client: FrontendClient, *, profile_label: str) -> None:
        """Pin the exact authenticated client and start with no reviewed draft."""
        self._review: _ReviewedEvidence | None = None
        self._session = RuntimeProfileSession(client, profile_label=profile_label, on_expired=self._drop_review)
        self._profile_id = self._session.profile_id

    def _drop_review(self) -> None:
        self._review = None

    def list_records(self) -> tuple[LedgerEvidenceRecordRowV1, ...]:
        """Read every record, newest first, following the list's pages on the caller's background thread."""
        return tuple(self._record_row(row) for row in page_items(self._list_page))

    def _list_page(self, cursor: str | None) -> LedgerEvidenceListProjection:
        projection = self._call_sync(
            LedgerEvidenceListRequest(profile_id=self._profile_id, limit=PAGE_LIMIT_MAX, cursor=cursor),
            definition_id=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
            result_type=LedgerEvidenceListProjection,
            success_effect=OperationEffect.NONE,
        )
        if projection.total < len(projection.items):
            raise RefusalError(RefusalCode.INVALID_FRAME)
        return projection

    async def add(self, source_path: str) -> LedgerEvidenceRecordRowV1:
        """Register one file and correlate its typed result with the durable receipt."""
        expected_kind = media_kind_for_path(source_path) or MediaKind.PDF

        def correlate(projection: LedgerEvidenceAddProjection) -> None:
            record = projection.record
            if (
                projection.profile_id != self._profile_id
                or len(projection.bucket_event_ids) != 1
                or not is_hex64(projection.bucket_event_ids[0])
                or record.bucket_id != str(self._profile_id)
                or record.source_path != source_path
                or record.media_kind is not expected_kind
                or record.attachment_id != record.source_sha256
                or not is_hex16(record.evidence_id)
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME)

        projection = await self._execute(
            LedgerEvidenceAddRequest(
                profile_id=self._profile_id,
                source_path=source_path,
                source_directory=str(Path.cwd()),
            ),
            definition_id=LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
            result_type=LedgerEvidenceAddProjection,
            success_effect=OperationEffect.UPDATED,
            correlate=correlate,
        )
        return self._record_row(projection.record)

    async def extract(self, evidence_id: str) -> LedgerEvidenceDraftV1:
        """Extract locally and retain only digests needed to bind a later confirmation."""
        # The binding check reads the session over IPC; it never runs on the event loop.
        await asyncio.to_thread(self._session.require_binding)
        self._review = None

        def correlate(projection: LedgerEvidenceExtractProjection) -> None:
            if (
                projection.profile_id != self._profile_id
                or projection.evidence_id != evidence_id
                or projection.attachment_id is not None
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME)

        projection = await self._execute(
            LedgerEvidenceExtractRequest(profile_id=self._profile_id, evidence_id=evidence_id),
            definition_id=LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
            result_type=LedgerEvidenceExtractProjection,
            request_version=2,
            result_version=4,
            success_effect=OperationEffect.NONE,
            correlate=correlate,
            # A refused read raises its recorded reason, with the verdict naming the setup it needs.
            explain_failure=True,
        )
        self._review = _ReviewedEvidence(
            profile_id=self._profile_id,
            session_id=self._session.session_id,
            evidence_id=evidence_id,
            source_sha256=projection.source_sha256,
            draft_review_sha256=projection.draft_review_sha256,
        )
        return self._draft(projection, evidence_id=evidence_id)

    async def page(self, evidence_id: str) -> LedgerEvidencePageProjection:
        """Read what the runtime serves of page one of one stored document, correlated to that record."""

        def correlate(projection: LedgerEvidencePageProjection) -> None:
            if projection.evidence_id != evidence_id or projection.page != 1:
                raise RefusalError(RefusalCode.INVALID_FRAME)

        return await self._execute(
            # The terminal draws no image, so the smallest drawing the read allows is asked for.
            LedgerEvidencePageRequest(
                profile_id=self._profile_id,
                evidence_id=evidence_id,
                page=1,
                max_width=EVIDENCE_PAGE_MIN_WIDTH,
            ),
            definition_id=LEDGER_EVIDENCE_PAGE_OPERATION_DEFINITION_ID,
            result_type=LedgerEvidencePageProjection,
            success_effect=OperationEffect.NONE,
            correlate=correlate,
            # A refused read raises its recorded reason, so the screen says it in the refusal's own words.
            explain_failure=True,
        )

    async def confirm(self, confirmation: LedgerEvidenceConfirmationV1) -> LedgerEvidenceConfirmedV1:
        """Re-read and confirm only the exact source and draft reviewed in this session."""
        # The binding check reads the session over IPC; it never runs on the event loop.
        await asyncio.to_thread(self._session.require_binding)
        reviewed = _require_review(
            self._review,
            profile_id=self._profile_id,
            session_id=self._session.session_id,
            evidence_id=confirmation.evidence_id,
        )
        # Confirmation is a one-shot use of the review. A refusal, uncertain
        # receipt, or successful write all require the operator to review again.
        self._review = None

        def correlate(projection: LedgerEvidenceConfirmProjection) -> None:
            _validate_confirmation_projection(projection, reviewed, confirmation, self._profile_id)
            _validate_confirmed_invoice(projection, reviewed, confirmation, self._profile_id)

        projection = await self._execute(
            LedgerEvidenceConfirmRequest(
                profile_id=self._profile_id,
                evidence_id=confirmation.evidence_id,
                expected_source_sha256=reviewed.source_sha256,
                expected_draft_review_sha256=reviewed.draft_review_sha256,
                kind=confirmation.kind,
                counterparty_country=confirmation.country_code,
                counterparty_name=confirmation.counterparty_name,
            ),
            definition_id=LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
            result_type=LedgerEvidenceConfirmProjection,
            result_version=2,
            success_effect=OperationEffect.UPDATED,
            correlate=correlate,
        )
        return _confirmed_result(projection)

    def _call_sync[ResultT: BaseModel](
        self,
        request: BaseModel,
        *,
        definition_id: str,
        result_type: type[ResultT],
        success_effect: OperationEffect,
    ) -> ResultT:
        """Run a sync protocol method on the screen's worker thread."""
        return asyncio.run(
            self._execute(
                request,
                definition_id=definition_id,
                result_type=result_type,
                success_effect=success_effect,
            )
        )

    async def _execute[ResultT: BaseModel](
        self,
        request: BaseModel,
        *,
        definition_id: str,
        result_type: type[ResultT],
        request_version: int = 1,
        result_version: int = 1,
        success_effect: OperationEffect,
        correlate: Callable[[ResultT], None] = lambda _result: None,
        explain_failure: bool = False,
    ) -> ResultT:
        """Submit, observe, disclose and correlate one terminal receipt.

        ``correlate`` refuses a result its request does not account for. It
        runs inside the session's settlement, so a refused result after a
        receipt that saved something reads as an unknown outcome there. With
        ``explain_failure``, a stopped operation that recorded a registered
        error raises that error with its verdict.
        """

        def admit(terminal: OperationPublicProjectionV1) -> None:
            if (
                terminal.effect is not success_effect
                or terminal.refusal_ref is not None
                or terminal.failure_error_code is not None
                or terminal.diagnostic_ref is not None
                or terminal.result_ref is None
            ):
                raise RefusalError(RefusalCode.INVALID_FRAME)

        def settle(
            result: ResultT,
            _condition: OperationTerminalCondition,
            _terminal: OperationPublicProjectionV1,
            _operation_id: str,
        ) -> None:
            if getattr(result, "profile_id", None) != self._profile_id:
                raise RefusalError(RefusalCode.INVALID_FRAME)
            correlate(result)

        return await self._session.run_operation(
            request,
            definition_id=definition_id,
            result_type=result_type,
            settle=settle,
            admit=admit,
            request_version=request_version,
            result_version=result_version,
            explain_failure=explain_failure,
        )

    @staticmethod
    def _record_row(record: LedgerEvidenceRecordProjection) -> LedgerEvidenceRecordRowV1:
        """Expose only the filename and fields the current evidence screen declares."""
        return LedgerEvidenceRecordRowV1(
            evidence_id=record.evidence_id,
            media_kind=record.media_kind.value,
            file_name=Path(record.source_path).name,
            supplier=record.supplier,
            invoice_number=record.invoice_number,
            created_at=record.created_at.isoformat(),
            status=LedgerEvidenceRecordStatus.UNMEASURED,
        )

    @staticmethod
    def _draft(projection: LedgerEvidenceExtractProjection, *, evidence_id: str) -> LedgerEvidenceDraftV1:
        """Map the review screen's display fields from the complete canonical draft."""
        draft = projection.draft
        return LedgerEvidenceDraftV1(
            evidence_id=evidence_id,
            supplier_name=draft.supplier_name,
            supplier_tax_id=draft.supplier_tax_id,
            invoice_number=draft.invoice_number,
            invoice_date=draft.invoice_date,
            taxable_base=_decimal_text(draft.taxable_base),
            iva_rate=_decimal_text(draft.iva_rate),
            iva_amount=_decimal_text(draft.iva_amount),
            grand_total=_decimal_text(draft.grand_total),
            currency=draft.currency,
            suggested_kind=draft.suggested_kind,
            discrepancies=len(draft.discrepancies),
            label_reading_fallback=(
                None if projection.label_reading_fallback is None else projection.label_reading_fallback.to_fallback()
            ),
            full_projection=draft,
        )


def _decimal_text(value: PublicDecimal | None) -> str | None:
    return None if value is None else value.decimal


__all__ = ["RuntimeEvidenceTuiDoorV1"]
