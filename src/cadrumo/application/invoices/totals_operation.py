"""Registered read of what the invoices of one kind issued between two dates add up to; it writes nothing.

The total is of documents, by issue date, whatever their payment state. It is not the figure of
any modelo, and the result says so in its own words. An invoice whose euro value or whose change
cannot be known is counted and left out, never added at a guess.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.decimal.constants import ZERO
from ...core.external_constants import DEFAULT_CURRENCY, DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.parsing.codes import IsoCurrencyCode
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_boundary import GovernedValidationMemo
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.invoices.catalogue import StoredInvoiceCatalogue
from ...domain.invoices.enums import invoice_class_rectificativa
from ...domain.invoices.models import Invoice
from ...domain.invoices.rectification_modification import (
    DerivedRectificationModification,
    RectificationModificationRefusal,
    derive_rectification_modification,
)
from ...domain.iva.schema import InvoiceKind
from ..aggregation.invoice_devengo import devengo_date_of
from ..ledger.read_access import resolve_ledger_request_read_access
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationRequest,
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.public_scalar import PublicDecimal, project_scalar
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .inspection_read_ports import BoundInvoiceCatalogueReader, InvoiceInspectionReadPortsFactory
from .source_observations import is_unconverted_foreign_invoice, rectified_invoices

LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID: Final = "ledger.invoice.totals"

_ROWS_READ_AT_ONCE: Final = 500


class LedgerInvoiceTotalsRequest(CredentialFreeOperationRequest):
    """The invoices to add up: one kind, issued between two dates, both included.

    All three are required. Issued and received invoices never share a sum, and a total without
    both dates would read every invoice stored. ``output_language`` is the language of the
    sentences the result carries.
    """

    profile_id: UUID
    kind: InvoiceKind = Field(
        description="Which invoices to add up. Issued and received invoices are never added together."
    )
    issued_from: date = Field(description="First issue date, included. Required.")
    issued_to: date = Field(description="Last issue date, included. Required.")
    output_language: OutputLanguage = Field(
        default=DEFAULT_OUTPUT_LANGUAGE, description="Language of the sentences in the result."
    )

    @model_validator(mode="after")
    def _dates_run_forward(self) -> Self:
        if self.issued_to < self.issued_from:
            raise ValueError("issued_to must not precede issued_from")
        return self


class LedgerInvoiceTotalsResult(BaseModel):
    """What the invoices of one kind issued between two dates add up to. Not the figure of any modelo.

    The amounts are in euros, at the rate stored on each invoice, over the ``included_count``
    invoices only; ``total_eur`` adds what each invoice comes to, base, IVA, recargo and suplido
    together, with no retención taken off. Each invoice's total is converted once, as the invoice
    itself states it in euros, so with another currency it can differ by cents from the sum of the
    parts, each of which is rounded on its own. A corrective invoice counts as the signed change it
    makes, so an amount may be negative. ``count`` is every invoice found, and what
    ``included_count`` lacks of it is split between ``unconverted_count`` (another currency, no
    stored rate), ``rectifying_unresolved_count``
    (a correction whose change cannot be worked out) and ``unreadable_count`` (a stored record that
    could not be read, or that full validation refuses); ``complete`` is false when any was left out,
    and ``left_out`` says it in words.
    ``accrued_outside_dates_count`` counts the invoices found whose accrual date is outside the
    dates; those that accrue inside the dates and were issued outside them are not seen here, as
    ``accrual_note`` says. ``basis_note`` says what is added and that it is not a modelo's figure.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    kind: InvoiceKind
    issued_from: date
    issued_to: date
    date_basis: Literal["issued_at"] = "issued_at"
    count: NonNegativeInt
    included_count: NonNegativeInt
    complete: bool
    base_eur: PublicDecimal
    iva_eur: PublicDecimal
    recargo_eur: PublicDecimal
    suplido_eur: PublicDecimal
    total_eur: PublicDecimal
    currencies: tuple[IsoCurrencyCode, ...]
    converted_count: NonNegativeInt
    unconverted_count: NonNegativeInt
    rectifying_count: NonNegativeInt
    rectifying_unresolved_count: NonNegativeInt
    unreadable_count: NonNegativeInt
    accrued_outside_dates_count: NonNegativeInt
    basis_note: str = Field(min_length=1)
    accrual_note: str = Field(min_length=1)
    left_out: str = Field(min_length=1)
    words_language: OutputLanguage

    @model_validator(mode="after")
    def _every_invoice_is_accounted_for(self) -> Self:
        left_out = self.unconverted_count + self.rectifying_unresolved_count + self.unreadable_count
        if self.count != self.included_count + left_out or self.complete is not (left_out == 0):
            raise ValueError("every invoice found must be in the total or in one count of what was left out")
        return self


class LedgerInvoiceTotalsExecutionResult(BaseModel):
    """Worker-side envelope of the answer."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result: LedgerInvoiceTotalsResult


@dataclass(frozen=True, slots=True)
class _Amounts:
    """One invoice's signed amounts in euros."""

    base: Decimal
    iva: Decimal
    recargo: Decimal
    suplido: Decimal
    total: Decimal


@dataclass(slots=True)
class _Tally:
    """What the invoices read so far add up to, and what was left out of it."""

    included: list[_Amounts] = field(default_factory=list[_Amounts])
    currencies: Counter[str] = field(default_factory=Counter[str])
    converted: int = 0
    unconverted: int = 0
    rectifying: int = 0
    unresolved: int = 0
    unreadable: int = 0
    accrued_outside: int = 0

    def add(self, amounts: _Amounts | None, *, currency: str) -> None:
        """Add one invoice, or count it as unconverted when it has no euro amounts."""
        if amounts is None:
            self.unconverted += 1
            return
        self.included.append(amounts)
        self.converted += currency != DEFAULT_CURRENCY


def _own_ports(
    factory: InvoiceInspectionReadPortsFactory, profile: str, operation: PinnedAuthorityOperation
) -> BoundInvoiceCatalogueReader:
    ports = factory(bucket_id=profile, operation=operation)
    if ports.bucket_id != profile or ports.invoices.bucket_id != profile:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return ports.invoices


def _own(stored: StoredInvoiceCatalogue, profile: str) -> StoredInvoiceCatalogue:
    if stored.attributed_bucket_ids() - {profile}:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return stored


def _issued_ids(invoices: BoundInvoiceCatalogueReader, issued_from: date, issued_to: date) -> Iterator[tuple[str, ...]]:
    """Yield the ids of the invoices issued between the dates, from the index, a bounded number at a time."""
    after: tuple[date, str] | None = None
    while page := invoices.invoice_page(
        limit=_ROWS_READ_AT_ONCE, after=after, issued_from=issued_from, issued_to=issued_to
    ):
        yield tuple(invoice_id for _, invoice_id in page)
        after = page[-1]


def _ordinary_amounts(invoice: Invoice) -> _Amounts | None:
    base, iva = invoice.line_amount_eur(invoice.base_total), invoice.line_amount_eur(invoice.iva_total)
    recargo = invoice.line_amount_eur(invoice.recargo_amount or ZERO)
    suplido = invoice.line_amount_eur(invoice.suplido_amount or ZERO)
    total = invoice.grand_total_eur
    if base is None or iva is None or recargo is None or suplido is None or total is None:
        return None
    return _Amounts(base=base, iva=iva, recargo=recargo, suplido=suplido, total=total)


def _correction_amounts(correction: Invoice, derived: DerivedRectificationModification) -> _Amounts | None:
    change = derived.modification
    if change is None or is_unconverted_foreign_invoice(correction):
        return None
    base, iva = correction.line_amount_eur(change.base), correction.line_amount_eur(change.cuota)
    recargo = correction.line_amount_eur(change.recargo or ZERO)
    total = correction.line_amount_eur(change.base + change.cuota + (change.recargo or ZERO))
    if base is None or iva is None or recargo is None or total is None:
        return None
    return _Amounts(base=base, iva=iva, recargo=recargo, suplido=ZERO, total=total)


def _suplido_is_unchanged(correction: Invoice, original: Invoice | None) -> bool:
    """Whether the correction leaves the suplido as it was; no rule says what sign a changed one takes."""
    return (correction.suplido_amount or ZERO) == ((original.suplido_amount if original is not None else None) or ZERO)


class _Corrections:
    """Works out the change each corrective invoice makes, reading by number the originals it needs."""

    def __init__(
        self,
        invoices: BoundInvoiceCatalogueReader,
        profile: str,
        operation: PinnedAuthorityOperation,
        memo: GovernedValidationMemo,
    ) -> None:
        self._invoices = invoices
        self._memo = memo
        self._profile = profile
        self._operation = operation

    def add(self, corrections: Mapping[str, Invoice], read: Mapping[str, Invoice | None], tally: _Tally) -> None:
        """Add the change each correction makes, or count why it is left out.

        ``read`` holds the invoices read together with the corrections, so an original among them
        is not read a second time.
        """
        tally.rectifying += len(corrections)
        derived = {
            invoice_id: derive_rectification_modification(correction, authority=self._operation)
            for invoice_id, correction in corrections.items()
        }
        needing = {
            invoice_id: corrections[invoice_id]
            for invoice_id, answer in derived.items()
            if answer.refusal is RectificationModificationRefusal.ORIGINAL_NOT_FOUND
        }
        originals = self._originals(needing, read)
        for invoice_id, correction in corrections.items():
            candidates = originals.get(invoice_id, ())
            answer = (
                derive_rectification_modification(correction, originals=candidates, authority=self._operation)
                if invoice_id in needing
                else derived[invoice_id]
            )
            original = candidates[0] if len(candidates) == 1 else None
            if answer.modification is None or not _suplido_is_unchanged(correction, original):
                tally.unresolved += 1
            else:
                tally.add(_correction_amounts(correction, answer), currency=correction.currency)

    def _originals(
        self, corrections: Mapping[str, Invoice], read: Mapping[str, Invoice | None]
    ) -> dict[str, tuple[Invoice, ...]]:
        """Return, for each correction, the invoices the number it names can stand for."""
        numbers = {
            invoice.rectifies_invoice_number
            for invoice in corrections.values()
            if invoice.rectifies_invoice_number is not None
        }
        if not numbers:
            return {}
        named = self._invoices.invoice_ids_with_numbers(sorted(numbers))
        wanted = list(dict.fromkeys(invoice_id for ids in named.values() for invoice_id in ids))
        found = {invoice_id: read[invoice_id] for invoice_id in wanted if invoice_id in read}
        if unread := [invoice_id for invoice_id in wanted if invoice_id not in found]:
            stored = _own(self._invoices.load_authenticated_by_ids(unread, operation=self._operation), self._profile)
            found |= stored.values_or_refused(authority=self._operation, memo=self._memo)
        readable = {invoice_id: invoice for invoice_id, invoice in found.items() if invoice is not None}
        by_number = {
            number: tuple(readable[invoice_id] for invoice_id in ids)
            for number, ids in named.items()
            # One candidate that cannot be read leaves which invoice was corrected unknown.
            if all(invoice_id in readable for invoice_id in ids)
        }
        return {
            invoice_id: rectified_invoices(
                correction, by_number.get(correction.rectifies_invoice_number or "", ()), authority=self._operation
            )
            for invoice_id, correction in corrections.items()
        }


def _tally(
    payload: LedgerInvoiceTotalsRequest, invoices: BoundInvoiceCatalogueReader, operation: PinnedAuthorityOperation
) -> _Tally:
    profile = str(payload.profile_id)
    tally = _Tally()
    rectificativa = invoice_class_rectificativa(authority=operation)
    memo = GovernedValidationMemo(operation)
    correcting = _Corrections(invoices, profile, operation, memo)
    for ids in _issued_ids(invoices, payload.issued_from, payload.issued_to):
        stored = _own(invoices.load_authenticated_by_ids(ids, operation=operation), profile)
        tally.unreadable += len(ids) - len(stored)
        corrections: dict[str, Invoice] = {}
        read = stored.values_or_refused(kind=payload.kind, authority=operation, memo=memo)
        for invoice_id, invoice in read.items():
            if invoice is None:
                tally.unreadable += 1
                continue
            tally.currencies[invoice.currency] += 1
            accrual = devengo_date_of(issued_at=invoice.issued_at, operation_date=invoice.operation_date)
            tally.accrued_outside += not payload.issued_from <= accrual <= payload.issued_to
            if invoice.invoice_class == rectificativa:
                corrections[invoice_id] = invoice
            else:
                tally.add(_ordinary_amounts(invoice), currency=invoice.currency)
        correcting.add(corrections, read, tally)
    return tally


def _left_out_words(tally: _Tally, locale: str) -> str:
    """Say how many invoices the total lacks and why, or that it lacks none."""
    reasons: list[str] = []
    if tally.unconverted:
        reasons.append(tr("application.invoices.totals.left_out.unconverted", locale=locale, count=tally.unconverted))
    if tally.unresolved:
        reasons.append(tr("application.invoices.totals.left_out.rectifying", locale=locale, count=tally.unresolved))
    if tally.unreadable:
        reasons.append(tr("application.invoices.totals.left_out.unreadable", locale=locale, count=tally.unreadable))
    return " ".join(reasons) or tr("application.invoices.totals.left_out.nothing", locale=locale)


def _result(payload: LedgerInvoiceTotalsRequest, tally: _Tally) -> LedgerInvoiceTotalsResult:
    base = sum((one.base for one in tally.included), ZERO)
    iva = sum((one.iva for one in tally.included), ZERO)
    recargo = sum((one.recargo for one in tally.included), ZERO)
    suplido = sum((one.suplido for one in tally.included), ZERO)
    total = sum((one.total for one in tally.included), ZERO)
    left_out = tally.unconverted + tally.unresolved + tally.unreadable
    locale = payload.output_language.value
    return LedgerInvoiceTotalsResult(
        profile_id=payload.profile_id,
        kind=payload.kind,
        issued_from=payload.issued_from,
        issued_to=payload.issued_to,
        count=len(tally.included) + left_out,
        included_count=len(tally.included),
        complete=left_out == 0,
        base_eur=project_scalar(base),
        iva_eur=project_scalar(iva),
        recargo_eur=project_scalar(recargo),
        suplido_eur=project_scalar(suplido),
        total_eur=project_scalar(total),
        currencies=tuple(sorted(tally.currencies)),
        converted_count=tally.converted,
        unconverted_count=tally.unconverted,
        rectifying_count=tally.rectifying,
        rectifying_unresolved_count=tally.unresolved,
        unreadable_count=tally.unreadable,
        accrued_outside_dates_count=tally.accrued_outside,
        basis_note=tr("application.invoices.totals.basis_note", locale=locale),
        accrual_note=tr("application.invoices.totals.accrual_note", locale=locale, count=tally.accrued_outside),
        left_out=_left_out_words(tally, locale),
        words_language=payload.output_language,
    )


class LedgerInvoiceTotalsExecutor:
    """Add up the exact profile's invoices of one kind issued between two dates."""

    def __init__(self, factory: InvoiceInspectionReadPortsFactory) -> None:
        """Retain the declared invoice reader."""
        self._factory = factory

    async def execute(
        self,
        request: OperationRequest[LedgerInvoiceTotalsRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Check the exact profile, then read only the invoices of the dates and the originals they correct."""
        payload = request.payload
        if request.definition_id != LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        operation = context.authority_operation
        await context.events.phase(LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID)

        def read() -> LedgerInvoiceTotalsExecutionResult:
            with validating_governed_facts(operation):
                invoices = _own_ports(self._factory, str(payload.profile_id), operation)
                return LedgerInvoiceTotalsExecutionResult(result=_result(payload, _tally(payload, invoices, operation)))

        return await capture_read_result(context, read, task_name="ledger-invoice-totals")


def _project_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    if type(result) is not LedgerInvoiceTotalsExecutionResult:
        raise ValueError("invalid ledger invoice totals result")
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(result.result.profile_id)),
        effect=OperationEffect.NONE,
        message="ledger invoice totals has an incompatible terminal receipt",
    )
    return result.result


def build_ledger_invoice_totals_definition(factory: InvoiceInspectionReadPortsFactory) -> OperationDefinition:
    """Declare the exact-profile read of a period's invoice totals."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
        request_type=LedgerInvoiceTotalsRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerInvoiceTotalsExecutionResult,
        executor_type=LedgerInvoiceTotalsExecutor,
        build=lambda: LedgerInvoiceTotalsExecutor(factory),
        capabilities=EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    )


def resolve_ledger_invoice_totals_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Bind the read to the exact profile, as every ledger read is."""
    return resolve_ledger_request_read_access(
        request,
        context,
        definition_id=LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID,
        request_type=LedgerInvoiceTotalsRequest,
    )


def build_ledger_invoice_totals_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind bounded schemas, exact-profile access and receipt projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerInvoiceTotalsResult,
        result_projector=_project_result,
        access_resolver=resolve_ledger_invoice_totals_access,
    )


__all__ = [
    "LEDGER_INVOICE_TOTALS_OPERATION_DEFINITION_ID",
    "LedgerInvoiceTotalsExecutionResult",
    "LedgerInvoiceTotalsExecutor",
    "LedgerInvoiceTotalsRequest",
    "LedgerInvoiceTotalsResult",
    "build_ledger_invoice_totals_definition",
    "build_ledger_invoice_totals_registration",
    "resolve_ledger_invoice_totals_access",
]
