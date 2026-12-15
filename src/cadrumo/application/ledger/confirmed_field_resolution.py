"""Resolving one confirmed field from the operator's statement and the document.

Extraction is best-effort, so every field a confirm persists may be corrected.
The layering rule is named once here rather than restated per field
(:func:`operator_value_or_reading`): an explicit operator value outranks the
reading, and a field that quietly inverted the order would prefer a misread
document over the person confirming it. The three fields that do NOT simply
layer -- currency, counterparty name, invoice date -- each carry their own
resolver stating why, and a field neither side supplies refuses through
:func:`refuse_an_absent_confirmed_field` rather than reaching the catalogue
empty.

Two resolutions read the document's own per-rate breakdown rather than a single
flat triple, and both are skipped the moment the operator restates any of the
base, rate or cuota (:func:`operator_restated_the_amounts`), because their
figures are then the authority and two authorities on one set of amounts is
exactly the condition that must not arise:

- :func:`domestic_rate_tier_from_the_document` answers which domestic rate tier
  the document charged, against the rates in force on the invoice's own issue
  date, and DECLINES rather than approximating whenever the document does not
  settle it unambiguously.
- :func:`confirmed_lines_from_the_document` preserves WHICH part of the base
  carried which rate, which Modelo 303 needs because it sums cuota devengada per
  tier.

Nothing here persists anything or reaches a model; every function is a pure
resolution over the draft plus the operator's arguments.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import NoReturn

from ...core.external_constants import DEFAULT_CURRENCY
from ...core.parsing.dates import parse_iso8601_date
from ...core.percentage import fraction_of_percentage
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.enums import (
    InvoiceClass,
    invoice_class_ordinaria,
    invoice_class_rectificativa,
)
from ...domain.invoices.models import InvoiceLine
from ...domain.iva.lookup import unique_rate_kind_for_declared_rate
from ...domain.iva.schema import IvaRateKind, spanish_eu_member_state
from ..invoices.catalogue_creation import resolve_iva_rate_slot
from .closure_findings import retention_figures_disagree
from .evidence_errors import PurchaseInvoiceEvidenceInputError
from .invoice_draft_records import InvoiceDraft
from .preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict
from .structured_invoice_ports import StructuredInvoiceClassificationKind

__all__ = ["domestic_rate_tier_from_the_document"]


def operator_value_or_reading[SuppliedT, ReadT](supplied: SuppliedT | None, read: ReadT) -> SuppliedT | ReadT:
    """Return the operator's value when they supplied one, else the document's.

    The layering rule every confirmable field follows, named once rather than
    restated per field. Extraction is best-effort, so an explicit operator value
    always outranks the reading; a field that quietly inverted the order would
    prefer a misread document over the person confirming it.

    The reading carries its own type, so a field the document may not have
    recovered layers to a result that is still absent rather than one this
    function has quietly declared present. Refusing that absence belongs to
    :func:`refuse_an_absent_confirmed_field` at the field that requires it; a
    reading the draft does carry outright keeps its narrowed type through the
    layering.
    """
    return supplied if supplied is not None else read


def refuse_an_absent_confirmed_field(*, field: str) -> NoReturn:
    """Refuse a required field neither the operator nor the document states.

    Stated as a refusal rather than as a value-returning guard so the absence
    is settled where it is proven: the caller tests its own optional value and
    every path beyond that test carries a present one, which a checker
    verifies rather than takes on trust. A guard that answers with a value
    instead reads as present to its caller while its own signature still
    admits absence, and that gap is exactly where an absent taxable base or
    invoice number travels on into a filing-bound record.

    The field is recorded in the verdict, so a surface can tell the operator
    which one to state instead of reporting an unnamed missing field.
    """
    raise PurchaseInvoiceEvidenceInputError(
        translated_message="errors.refused.refused_ledger_evidence_input",
        precondition_verdict=ledger_no_recovery_verdict(
            LedgerPreconditionCondition.EVIDENCE_REQUIRED_FIELD_AVAILABLE,
            facts={"required_field_available": False, "required_field": field},
        ),
    )


def confirmed_currency(supplied: str | None, read: str | None) -> str:
    """Return the ISO-4217 code the invoice is minted in.

    Same override-on-extraction layering as every other field: an explicit
    operator value wins, else the currency actually printed on the document,
    else euro. Preferring the extracted code over the euro default is what stops
    a foreign-currency invoice being minted at its face value in euro. Falsy
    rather than ``None`` handling is deliberate here -- an empty printed code
    carries no more information than an absent one.
    """
    return (supplied or read or DEFAULT_CURRENCY).strip().upper()


def confirmed_counterparty_name(supplied: str | None, read: str | None) -> str:
    """Return the counterparty display name, refusing when neither side states one.

    Unlike the tax id there is no extraction heuristic strong enough to stand
    alone, so a document naming nobody plus an operator supplying nothing is a
    refusal rather than an empty name reaching the catalogue.
    """
    resolved = (supplied or read or "").strip()
    if not resolved:
        raise PurchaseInvoiceEvidenceInputError(
            translated_message="errors.refused.refused_ledger_evidence_input",
            precondition_verdict=ledger_no_recovery_verdict(
                LedgerPreconditionCondition.EVIDENCE_REQUIRED_FIELD_AVAILABLE,
                facts={"counterparty_name_available": False},
            ),
        )
    return resolved


def resolve_confirmed_invoice_date(invoice_date: date | None, draft: InvoiceDraft) -> date:
    if invoice_date is not None:
        return invoice_date
    if draft.invoice_date is not None:
        parsed = parse_iso8601_date(draft.invoice_date)
        if parsed is not None:
            return parsed
    raise PurchaseInvoiceEvidenceInputError(
        translated_message="errors.refused.refused_ledger_evidence_input",
        precondition_verdict=ledger_no_recovery_verdict(
            LedgerPreconditionCondition.EVIDENCE_INVOICE_DATE_AVAILABLE,
            facts={"invoice_date_available": False},
        ),
    )


def resolve_invoice_class(
    draft: InvoiceDraft,
    *,
    invoice_class: InvoiceClass | None,
    rectifies_invoice_number: str | None,
    authority: GovernedFactSource,
) -> InvoiceClass:
    """Resolve Facturae class, preserving explicit operator and rectification facts."""
    if invoice_class is not None:
        return invoice_class
    declared_class = draft.facturae_invoice_class
    if declared_class is not None and declared_class.kind is StructuredInvoiceClassificationKind.ORDINARY:
        return invoice_class_ordinaria(authority=authority)
    if declared_class is not None and declared_class.kind is StructuredInvoiceClassificationKind.CORRECTIVE:
        return invoice_class_rectificativa(authority=authority)
    return (
        invoice_class_rectificativa(authority=authority)
        if rectifies_invoice_number is not None
        else invoice_class_ordinaria(authority=authority)
    )


def confirmed_retention(
    draft: InvoiceDraft,
    *,
    stated_rate: Decimal | None,
    stated_amount: Decimal | None,
) -> tuple[Decimal | None, Decimal | None]:
    """Return the retention rate as a fraction and its amount, statement over reading.

    Each figure layers like any sibling. The draft reads a rate in points and the
    invoice holds a fraction, so the crossing goes through the one owner of it and
    normalises, leaving a printed ``15.00`` and a stated ``15`` the same value.

    A reading whose own figures disagree has been answered at the review gate to
    reach this point. With no statement of the operator's, the invoice keeps what
    the document says was withheld and leaves out the rate its amount contradicts.
    Disagreement arising from a base the operator restated is not that case: it
    reaches the invoice's own refusal rather than quietly losing the rate.
    """
    read_rate = draft.retencion_rate
    read_fraction = None if read_rate is None else fraction_of_percentage(read_rate).normalize()
    amount = operator_value_or_reading(stated_amount, draft.retencion_amount)
    rate = operator_value_or_reading(stated_rate, read_fraction)
    reading_disagrees = (
        stated_rate is None
        and stated_amount is None
        and read_rate is not None
        and draft.retencion_amount is not None
        and draft.taxable_base is not None
        and retention_figures_disagree(
            rate_points=read_rate,
            amount=draft.retencion_amount,
            base=draft.taxable_base,
        )
    )
    return (None if reading_disagrees else rate), amount


def operator_restated_the_amounts(
    *,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
) -> bool:
    """Return whether the operator restated the invoice totals themselves.

    Any one of the three is a statement about the WHOLE invoice, which is why
    this single predicate gates both the rate tier the establishment ladder is
    handed and the per-rate line split. Two disagreeing authorities on the same
    figures is exactly the condition it exists to prevent, so the two decisions
    must never drift onto separately-derived answers.
    """
    return taxable_base is not None or iva_rate is not None or iva_amount is not None


def domestic_rate_tier_from_the_document(
    draft: InvoiceDraft, *, invoice_date: date, operation: PinnedAuthorityOperation
) -> IvaRateKind | None:
    """Return the domestic rate tier the document's own lines charged, or ``None``.

    **A tier, not a category.** This resolution used to end in a domestic
    :class:`~domain.iva.schema.IvaCategory`, which made it a second classifier sitting
    ahead of the rule table and reaching it never -- and it reached that
    category through :func:`~domain.iva.classification.domestic_categories_by_rate_kind`, the
    exact mapping the table's own ``R05`` rule consults. Stopping at the tier
    keeps every one of the declines below and hands the answer to the table as
    a criteria axis, so the mapping is applied once, where the law is.

    :func:`~domain.iva.lookup.unique_rate_kind_for_declared_rate` resolves the
    registered rate records at that date and returns a tier only when the
    published authority selects exactly one.

    The date is load-bearing and is the invoice's own issue date, not today's.
    A tier's rate changes by statute, so resolving a 2024 document against
    today's table would answer about a rate it was never charged at.

    Declines, rather than approximating, in three cases:

    - **More than one rate.** One invoice carries one category field and a
      two-tier document has two answers. Picking either declares part of the
      base under a rate it was not charged at, and picking by size is an
      invention. Which tier a multi-rate invoice takes is a modelling
      decision this resolution does not make.
    - **A recargo de equivalencia.** The rate resolves cleanly, but a supply
      carrying a recargo may belong to the ordinary domestic tier or to the
      recargo category, and the decomposition contract accepts BOTH -- so a
      wrong pick would be caught nowhere downstream. That is exactly the shape
      that must not be guessed.
    - **An unregistered or ambiguous rate.** A rate that was not a registered
      Spanish rate on the issue date is a real refusal rather than a lookup
      failure, and a rate matching two tiers is the ambiguity the tuple exists
      to surface.

    Declining is visible: the criteria carry no tier, the rule table refuses the
    domestic branch that needs one, and the resolution reports the operation
    unresolved. A guess would not be.

    Args:
        draft: The re-run extraction being confirmed.
        invoice_date: The resolved issue date the rate must be read against.
        operation: Generation-pinned authority operation.

    Returns:
        The resolved :class:`~domain.iva.schema.IvaRateKind`, or ``None`` when the
        document does not settle it unambiguously.
    """
    if len(draft.iva_breakdown) != 1:
        return None
    entry = draft.iva_breakdown[0]
    if entry.iva_rate is None:
        return None
    if entry.recargo_amount is not None or draft.recargo_amount is not None:
        return None
    # The lookup takes the rate as a FRACTION, matching how a transaction stores
    # it; the draft carries the bare percentage the document prints.
    rate_kind = unique_rate_kind_for_declared_rate(
        spanish_eu_member_state(effective_date=invoice_date, authority=operation),
        entry.iva_rate / Decimal("100"),
        invoice_date,
        operation=operation,
    )
    return rate_kind


def rate_tier_the_document_charged(
    draft: InvoiceDraft,
    *,
    invoice_date: date | None,
    operator_restated_amounts: bool,
    operation: PinnedAuthorityOperation,
) -> IvaRateKind | None:
    """Return the domestic rate tier to hand the establishment ladder, or ``None``.

    Resolved here and handed in, rather than left for the classification
    apparatus to re-read: which tier a document charged is the reading stage's
    business, and re-deciding it inside the classifier would be a second
    authority on the same lines. Skipped when the operator restated the amounts,
    for the same reason the per-rate split is -- their figures are the
    authority, not the reader's -- and skipped when no date resolves, because
    the tier is only meaningful against the rates in force on a given day.
    """
    if operator_restated_amounts or invoice_date is None:
        return None
    return domestic_rate_tier_from_the_document(draft, invoice_date=invoice_date, operation=operation)


def _document_breakdown_lines(
    *,
    draft: InvoiceDraft,
    invoice_number: str,
    devengo_date: date,
    taxable_base: Decimal,
    authority: GovernedFactSource,
) -> tuple[InvoiceLine, ...] | None:
    """Build lines only when every document breakdown entry is fully priced."""
    priced = [
        (entry, entry.taxable_base, entry.iva_amount)
        for entry in draft.iva_breakdown
        if entry.taxable_base is not None and entry.iva_amount is not None
    ]
    if len(priced) != len(draft.iva_breakdown):
        return None
    return tuple(
        InvoiceLine(
            description=f"{invoice_number or 'Invoice'} - IVA {entry.iva_rate}%",
            quantity=Decimal("1"),
            unit_price=taxable_base,
            subtotal=taxable_base,
            iva_rate=resolve_iva_rate_slot(entry.iva_rate, devengo_date, authority=authority),
            iva_amount=iva_amount,
        )
        for entry, taxable_base, iva_amount in priced
    )


def _flat_confirmed_line(
    *,
    invoice_number: str,
    devengo_date: date,
    taxable_base: Decimal,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    authority: GovernedFactSource,
) -> tuple[InvoiceLine, ...] | None:
    """Build the single fallback line when a printed cuota is available."""
    if iva_amount is None:
        return None
    return (
        InvoiceLine(
            description=invoice_number or "Invoice",
            quantity=Decimal("1"),
            unit_price=taxable_base,
            subtotal=taxable_base,
            # The SAME resolver the writer applies to the same value, so an
            # unrepresentable percentage refuses identically whether or not
            # the document printed a cuota.
            iva_rate=resolve_iva_rate_slot(iva_rate, devengo_date, authority=authority),
            iva_amount=iva_amount,
        ),
    )


def confirmed_lines_from_the_document(
    *,
    draft: InvoiceDraft,
    invoice_number: str,
    devengo_date: date,
    taxable_base: Decimal,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    operator_overrode_the_amounts: bool,
    authority: GovernedFactSource,
) -> tuple[InvoiceLine, ...] | None:
    """Build the confirmed lines from what the document itself declared.

    Returns ``None`` when nothing better than the writer's own base-times-rate
    derivation is available, which is the correct outcome for a text or vision
    reader: those recover printed totals, not a tax breakdown.

    The per-rate breakdown is used whenever the document states one, at ANY
    length. A single entry is not the harmless case it looks like: the
    breakdown is the document's own per-rate statement, and the draft's flat
    ``iva_rate`` is only a convenience copy of it that a several-rate document
    leaves unset. A one-rate document read without its breakdown would reach the
    writer with no rate at all and resolve to the base-only EXEMPT slot --
    minting a zero-cuota invoice out of a document that plainly charged one.
    Reading the breakdown at length one recovers that rate; reading it at length
    two or more is additionally what preserves WHICH part of the base carried
    which rate, since Modelo 303 sums cuota devengada per tier.

    Args:
        draft: The re-run extraction being confirmed.
        invoice_number: Resolved invoice number, used to label the lines.
        devengo_date: Explicit date selecting the IVA rate fact.
        taxable_base: Resolved taxable base the lines must sum back to.
        iva_rate: Resolved IVA percentage, or ``None``.
        iva_amount: The operator-supplied printed cuota, or ``None``.
        operator_overrode_the_amounts: Whether the operator restated any of the
            base, rate or cuota.
        authority: Generation-pinned governed-fact source the rate slots resolve under.

    Returns:
        The lines to hand the writer, or ``None`` to let it derive one line.
    """
    if draft.iva_breakdown and not operator_overrode_the_amounts:
        lines = _document_breakdown_lines(
            draft=draft,
            invoice_number=invoice_number,
            devengo_date=devengo_date,
            taxable_base=taxable_base,
            authority=authority,
        )
        if lines is not None:
            return lines
    return _flat_confirmed_line(
        invoice_number=invoice_number,
        devengo_date=devengo_date,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        authority=authority,
    )
