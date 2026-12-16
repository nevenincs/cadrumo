"""Recorded, exact-profile search over a profile's movements, invoices and documents for the desktop palette.

``ledger.search`` reads the profile's own ledger records inside its custody and
looks a query up in the words each record carries: a movement's counterparty,
description, date and amount; an invoice's series and number, counterparty,
date and total; a stored document's supplier, printed number and date and its
file name. It returns ranked hits, each with the words the window shows for it,
the record it opens and the period that holds its day. It keeps no index: the
documents it ranks are built for one query and dropped with it, through the
same search service the workbench palette uses. It writes nothing and settles
with no effect. Movements are searched among the newest ledger rows
(:data:`~cadrumo.application.ledger.recent_movements.RECENT_MOVEMENT_WINDOW`),
so ``total_matches`` counts matches within that window; an older movement is
found by opening its period.

The query is what the person typed, often a counterparty's name, so the request
is kept by secure reference and never in the plain operation journal, and the
request never repeats it in its representation.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, SecretStr, field_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.errors.hierarchy import InternalInvariantError, pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.parsing.codes import IsoCurrencyCodeText
from ...core.period import Period, PeriodError, PeriodKind
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.models import Invoice
from ...domain.transactions.models import Transaction
from ..ledger.actions_common import display_decimal
from ..ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceService
from ..ledger.evidence_ports import LedgerEvidencePortsFactory
from ..ledger.manual_read import ledger_transaction_payload
from ..ledger.read_access import resolve_ledger_read_access
from ..ledger.read_ports import LedgerReadPortsFactory
from ..ledger.recent_movements import read_recent_movements
from ..ledger.review_projection import ledger_transaction_review_status
from ..ledger.transaction_projection import LedgerTransactionProjection
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES
from ..operations.host_path_name import host_path_file_name
from ..operations.models import OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_profile_operation_identity
from ..operations.public_period import PublicPeriod
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..review.filter import LedgerReviewStatus
from ..user_profile.access_errors import ProfileAccessRefusedError
from .workbench import (
    WorkbenchDestinationAdmission,
    WorkbenchDestinationAdmissionState,
    WorkbenchSearchDocument,
    WorkbenchSearchKind,
    WorkbenchSearchLabelKey,
    WorkbenchSearchQuery,
    WorkbenchSearchRequest,
    WorkbenchSearchService,
    WorkbenchSearchSource,
    WorkbenchSearchStatus,
    workbench_search_document_identity,
)

LEDGER_SEARCH_OPERATION_DEFINITION_ID = "ledger.search"

_DESTINATION = "workbench.ledger"
_MAX_HITS = 100
_MAX_WORDS = 1_024


class LedgerSearchHitKind(StrEnum):
    """Which ledger record a hit is, and so which Ledger section opens it."""

    MOVEMENT = "movement"
    INVOICE = "invoice"
    DOCUMENT = "document"


class LedgerSearchRequest(BaseModel):
    """The exact profile, the language the hits are said in, and what to look for."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    output_language: OutputLanguage
    query: WorkbenchSearchQuery = Field(repr=False)
    limit: Annotated[int, Field(gt=0, le=_MAX_HITS)] = 20

    @field_validator("query")
    @classmethod
    @pydantic_validation_boundary
    def _query_has_searchable_words(cls, value: str) -> str:
        return WorkbenchSearchRequest(query=value).query


class LedgerSearchHitV1(BaseModel):
    """One matching record: the words shown for it, the record it opens and the period holding its day."""

    model_config = STRICT_FROZEN_CONFIG

    #: Zero-based position in the ranking.
    rank: NonNegativeInt
    score: float = Field(gt=0.0, allow_inf_nan=False)
    kind: LedgerSearchHitKind
    #: The movement's, invoice's or document's own id, which the Ledger selects it by.
    record_id: str = Field(min_length=1, max_length=64)
    #: What the hit is shown under: a counterparty, a supplier, or the record's own words where it names none.
    title: str = Field(min_length=1, max_length=_MAX_WORDS)
    #: What else tells the record apart: a movement's description, an invoice's or document's number.
    detail: str | None = Field(default=None, max_length=_MAX_WORDS)
    #: The record's day: a movement's date, an invoice's issue date, a document's printed date when it reads as one.
    day: date | None = None
    #: The amount as stored, without a sign: direction is a fact of its own.
    amount: str | None = None
    currency: IsoCurrencyCodeText | None = None
    #: The quarter holding ``day``, which the Ledger shows the record in.
    period: PublicPeriod | None = None


class LedgerSearchResultV1(BaseModel):
    """Ranked hits for one query over one profile's ledger records."""

    model_config = STRICT_FROZEN_CONFIG

    result_version: Literal[1]
    profile_id: UUID
    output_language: OutputLanguage
    hits: tuple[LedgerSearchHitV1, ...] = Field(default=(), max_length=_MAX_HITS)
    #: How many records matched, which may exceed the hits returned. Movements are
    #: counted among the newest ledger window searched, not the whole ledger.
    total_matches: NonNegativeInt = 0


@dataclass(frozen=True, slots=True)
class _Shown:
    """What a hit says about the record a search document was built from."""

    kind: LedgerSearchHitKind
    record_id: str
    title: str
    detail: str | None
    day: date | None
    amount: str | None
    currency: IsoCurrencyCodeText | None


@dataclass(frozen=True, slots=True)
class _Candidate:
    shown: _Shown
    kind: WorkbenchSearchKind
    status: WorkbenchSearchStatus
    terms: tuple[str, ...]


_ADMISSION = WorkbenchDestinationAdmission(destination=_DESTINATION, state=WorkbenchDestinationAdmissionState.AVAILABLE)
_FAMILY: dict[WorkbenchSearchKind, tuple[WorkbenchSearchSource, WorkbenchSearchLabelKey]] = {
    WorkbenchSearchKind.LEDGER_ENTRY: (WorkbenchSearchSource.LEDGER_ENTRY, WorkbenchSearchLabelKey.LEDGER_ENTRY),
    WorkbenchSearchKind.INVOICE: (WorkbenchSearchSource.INVOICE, WorkbenchSearchLabelKey.INVOICE),
    WorkbenchSearchKind.LEDGER_EVIDENCE: (
        WorkbenchSearchSource.LEDGER_EVIDENCE,
        WorkbenchSearchLabelKey.LEDGER_EVIDENCE,
    ),
}
_MOVEMENT_STATUS: dict[LedgerReviewStatus, WorkbenchSearchStatus] = {
    LedgerReviewStatus.PENDING: WorkbenchSearchStatus.LEDGER_ENTRY_NEEDS_REVIEW,
    LedgerReviewStatus.REVIEWED: WorkbenchSearchStatus.LEDGER_ENTRY_CLASSIFIED,
    LedgerReviewStatus.SKIPPED: WorkbenchSearchStatus.LEDGER_ENTRY_CLASSIFIED,
    LedgerReviewStatus.EXCLUDED: WorkbenchSearchStatus.LEDGER_ENTRY_CLASSIFIED,
}


def _words(*values: str | None) -> tuple[str, ...]:
    return tuple(value.strip() for value in values if value is not None and value.strip())


def _bounded(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    return value.strip()[:_MAX_WORDS]


def _iso_day(value: str | None) -> date | None:
    """Read a stored day; a document's printed date that is not one stays out of ``day``."""
    if value is None:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _movement(transaction: Transaction, *, authority: GovernedFactSource) -> _Candidate:
    row = LedgerTransactionProjection.from_payload(ledger_transaction_payload(transaction, authority=authority))
    counterparty = _bounded(row.counterparty)
    description = _bounded(row.description)
    title = counterparty or description or row.date
    return _Candidate(
        shown=_Shown(
            kind=LedgerSearchHitKind.MOVEMENT,
            record_id=row.transaction_id,
            title=title,
            detail=description if counterparty is not None else None,
            day=_iso_day(row.date),
            amount=row.amount,
            currency=row.currency,
        ),
        kind=WorkbenchSearchKind.LEDGER_ENTRY,
        status=_MOVEMENT_STATUS[ledger_transaction_review_status(transaction)],
        terms=_words(row.counterparty, row.description, row.date, row.amount, row.currency),
    )


def _invoice_number(invoice: Invoice) -> str:
    """The series and number as the invoice prints them, the series once."""
    series = invoice.series
    if series is not None and series != "" and not invoice.invoice_number.startswith(series):
        return f"{series} {invoice.invoice_number}"
    return invoice.invoice_number


def _invoice(invoice: Invoice) -> _Candidate:
    number = _invoice_number(invoice)
    total = display_decimal(invoice.grand_total)
    return _Candidate(
        shown=_Shown(
            kind=LedgerSearchHitKind.INVOICE,
            record_id=invoice.invoice_id,
            title=invoice.counterparty_name[:_MAX_WORDS],
            detail=number[:_MAX_WORDS],
            day=invoice.issued_at,
            amount=total,
            currency=invoice.currency,
        ),
        kind=WorkbenchSearchKind.INVOICE,
        status=WorkbenchSearchStatus.INVOICE_RECORDED,
        terms=_words(
            number,
            invoice.invoice_number,
            invoice.counterparty_name,
            invoice.issued_at.isoformat(),
            total,
            invoice.currency,
        ),
    )


def _document(record: PurchaseInvoiceEvidence) -> _Candidate:
    file_name = host_path_file_name(record.source_path)
    supplier = _bounded(record.supplier)
    number = _bounded(record.invoice_number)
    title = supplier or number or file_name or record.evidence_id
    return _Candidate(
        shown=_Shown(
            kind=LedgerSearchHitKind.DOCUMENT,
            record_id=record.evidence_id,
            title=title[:_MAX_WORDS],
            detail=number if supplier is not None else _bounded(file_name) if number is not None else None,
            day=_iso_day(record.invoice_date),
            amount=None,
            currency=None,
        ),
        kind=WorkbenchSearchKind.LEDGER_EVIDENCE,
        status=WorkbenchSearchStatus.LEDGER_EVIDENCE_CAPTURED,
        terms=_words(record.supplier, record.invoice_number, record.invoice_date, file_name),
    )


def _order(candidates: list[_Candidate]) -> list[_Candidate]:
    """Newest first among equally good matches; a record with no day after those that have one."""
    return sorted(
        candidates,
        key=lambda candidate: (
            candidate.shown.day is None,
            -(candidate.shown.day.toordinal() if candidate.shown.day is not None else 0),
            candidate.shown.kind.value,
            candidate.shown.record_id,
        ),
    )


def _quarter(day: date | None) -> PublicPeriod | None:
    """The quarter holding ``day``; none for a day no period is named for, such as a misread printed year."""
    if day is None:
        return None
    try:
        return PublicPeriod.from_period(Period.containing(day, PeriodKind.QUARTERLY))
    except PeriodError:
        return None


def project_ledger_search(
    payload: LedgerSearchRequest,
    *,
    transactions: Iterable[Transaction],
    invoices: Iterable[Invoice],
    documents: Iterable[PurchaseInvoiceEvidence],
    authority: GovernedFactSource,
) -> LedgerSearchResultV1:
    """Rank one profile's movements, invoices and documents against the query, best match first."""
    candidates = _order(
        [
            *(_movement(transaction, authority=authority) for transaction in transactions),
            *(_invoice(invoice) for invoice in invoices),
            *(_document(record) for record in documents),
        ]
    )
    shown_by_identity: dict[str, _Shown] = {}
    search_documents: list[WorkbenchSearchDocument] = []
    for precedence, candidate in enumerate(candidates):
        source, label_key = _FAMILY[candidate.kind]
        document = WorkbenchSearchDocument(
            kind=candidate.kind,
            source=source,
            status=candidate.status,
            label_key=label_key,
            admission=_ADMISSION,
            identity_basis=SecretStr(candidate.shown.record_id),
            content_terms=candidate.terms,
            precedence=precedence,
        )
        search_documents.append(document)
        shown_by_identity[workbench_search_document_identity(document)] = candidate.shown
    response = WorkbenchSearchService(search_documents).search(
        WorkbenchSearchRequest(query=payload.query, limit=payload.limit)
    )
    hits: list[LedgerSearchHitV1] = []
    for result in response.results:
        shown = shown_by_identity.get(result.stable_id)
        if shown is None:
            raise InternalInvariantError("a ledger search hit lost the record it was indexed under")
        hits.append(
            LedgerSearchHitV1(
                rank=result.rank,
                score=result.score,
                kind=shown.kind,
                record_id=shown.record_id,
                title=shown.title,
                detail=shown.detail,
                day=shown.day,
                amount=shown.amount,
                currency=shown.currency,
                period=_quarter(shown.day),
            )
        )
    return LedgerSearchResultV1(
        result_version=1,
        profile_id=payload.profile_id,
        output_language=payload.output_language,
        hits=tuple(hits),
        total_matches=response.total_matches,
    )


class LedgerSearchExecutor:
    """Read the profile's ledger records inside its custody and search them for one query."""

    def __init__(self, ports: LedgerReadPortsFactory, evidence_ports: LedgerEvidencePortsFactory) -> None:
        """Retain the exact-profile ledger and evidence port factories."""
        self._ports = ports
        self._evidence_ports = evidence_ports

    async def execute(self, request: OperationRequest[LedgerSearchRequest], context: OperationExecutorContext) -> str:
        """Store one encrypted result without writing ledger state."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        if request.definition_id != LEDGER_SEARCH_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_profile_operation_identity(request, context, payload.profile_id)
        await context.events.phase(LEDGER_SEARCH_OPERATION_DEFINITION_ID)

        def read() -> LedgerSearchResultV1:
            operation = context.authority_operation
            ports = self._ports(bucket_id=bucket_id, operation=operation)
            if ports.transaction_repository.bucket_id != bucket_id or ports.operation is not operation:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            evidence = PurchaseInvoiceEvidenceService(ports=self._evidence_ports(bucket_id=bucket_id))
            documents = evidence.list_all(bucket_id=bucket_id)
            if any(record.bucket_id != bucket_id for record in documents):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            return project_ledger_search(
                payload,
                # No plain index holds a movement's private text, so a query that names no
                # period is answered from the newest window, whatever the ledger's size.
                transactions=read_recent_movements(ports.transaction_repository, operation=operation).values(),
                invoices=(
                    invoice
                    for invoice in ports.invoice_repository.load(operation=operation).values()
                    if invoice.bucket_id in (None, bucket_id)
                ),
                documents=documents,
                authority=operation,
            )

        return await capture_read_result(context, read, task_name="ledger-search")


def build_ledger_search_definition(
    ports: LedgerReadPortsFactory, evidence_ports: LedgerEvidencePortsFactory
) -> OperationDefinition:
    """Declare one read whose request, which carries what the person typed, is kept by secure reference."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_SEARCH_OPERATION_DEFINITION_ID,
        request_type=LedgerSearchRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerSearchResultV1,
        executor_type=LedgerSearchExecutor,
        build=lambda: LedgerSearchExecutor(ports, evidence_ports),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_READ_CAPABILITIES,
    )


def resolve_ledger_search_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile ledger access: a search can name a record of any period."""
    if request.definition_id != LEDGER_SEARCH_OPERATION_DEFINITION_ID or not isinstance(
        request.payload, LedgerSearchRequest
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    return resolve_ledger_read_access(request, context, profile_id=request.payload.profile_id, periods=frozenset())


def build_ledger_search_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Bind the hidden request and its ranked result to whole-profile ledger access."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerSearchResultV1,
        access_resolver=resolve_ledger_search_access,
    )


__all__ = [
    "LEDGER_SEARCH_OPERATION_DEFINITION_ID",
    "LedgerSearchExecutor",
    "LedgerSearchHitKind",
    "LedgerSearchHitV1",
    "LedgerSearchRequest",
    "LedgerSearchResultV1",
    "build_ledger_search_definition",
    "build_ledger_search_registration",
    "project_ledger_search",
    "resolve_ledger_search_access",
]
