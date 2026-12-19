"""Which stored invoice a document may already be.

A likely duplicate is a question for the person, not a refusal: the invoice id folds
exact identity, and this asks what a differently spelled number or a second copy of
one purchase would still share.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from ..iva.schema import InvoiceKind
from .models import Invoice

_NOT_COMPARED: Final = re.compile(r"[^A-Z0-9]+")

type DuplicateBasis = Literal["number", "party_day_total"]


@dataclass(frozen=True)
class LikelyDuplicate:
    """The stored invoice found, and what it shares with the document.

    ``same_number`` is false when only the party, day and total match: one side states no number,
    and ``matched_invoice_number`` is the stored invoice's own, possibly blank.
    """

    invoice_id: str
    basis: DuplicateBasis
    matched_invoice_number: str
    same_number: bool


def _folded(text: str | None) -> str:
    return _NOT_COMPARED.sub("", (text or "").upper())


def likely_duplicate_invoice(
    invoices: Iterable[Invoice],
    *,
    kind: InvoiceKind,
    invoice_number: str | None,
    counterparty_tax_id: str | None,
    invoice_date: date | None,
    grand_total: Decimal | None,
) -> LikelyDuplicate | None:
    """Return the first of ``invoices`` this document may already be.

    The same kind and number with no disagreeing tax id comes first. Only where none has
    it, the same kind, tax id, date and total, where the document or the stored invoice states
    no number: a number is unique within its series for its issuer (RD 1619/2012 art. 6.1.a),
    so two stated numbers that differ are two invoices. Numbers and tax ids compare without
    case, spaces or punctuation. A fact the document does not state matches nothing. Each
    answer carries the stored invoice's own number and whether it is the document's number.
    """
    same_kind = tuple(invoice for invoice in invoices if invoice.kind == kind)
    tax_id = _folded(counterparty_tax_id)
    number = _folded(invoice_number)
    return _same_number(same_kind, number, tax_id) or _same_party_day_total(
        same_kind, number, tax_id, invoice_date, grand_total
    )


def invoice_with_same_issuer_number(
    invoices: Iterable[Invoice],
    *,
    kind: InvoiceKind,
    series: str | None,
    invoice_number: str,
    counterparty_tax_id: str | None,
    counterparty_name: str,
    excluding_invoice_id: str,
) -> Invoice | None:
    """Return the first of ``invoices`` that already carries this series and number for this issuer.

    A number is unique within its series for its issuer (RD 1619/2012 art. 6.1.a), whatever the
    currency or date. The same kind, the same series and number, and the same counterparty: by tax
    id where both state one, else by name. All compare without case, spaces or punctuation.
    ``excluding_invoice_id`` is the document's own identity, which is not another record of it.
    """
    wanted = (_folded(series), _folded(invoice_number))
    tax_id = _folded(counterparty_tax_id)
    name = _folded(counterparty_name)
    for invoice in invoices:
        if invoice.kind != kind or invoice.invoice_id == excluding_invoice_id:
            continue
        if (_folded(invoice.series), _folded(invoice.invoice_number)) != wanted:
            continue
        theirs = _folded(invoice.counterparty_tax_id)
        if (tax_id == theirs) if tax_id and theirs else (name == _folded(invoice.counterparty_name)):
            return invoice
    return None


def _same_number(invoices: tuple[Invoice, ...], number: str, tax_id: str) -> LikelyDuplicate | None:
    if not number:
        return None
    for invoice in invoices:
        theirs = _folded(invoice.counterparty_tax_id)
        if _folded(invoice.invoice_number) == number and (not tax_id or not theirs or tax_id == theirs):
            return LikelyDuplicate(
                invoice_id=invoice.invoice_id,
                basis="number",
                matched_invoice_number=invoice.invoice_number,
                same_number=True,
            )
    return None


def _same_party_day_total(
    invoices: tuple[Invoice, ...], number: str, tax_id: str, invoice_date: date | None, grand_total: Decimal | None
) -> LikelyDuplicate | None:
    if not tax_id or invoice_date is None or grand_total is None:
        return None
    for invoice in invoices:
        if number and _folded(invoice.invoice_number):
            continue
        if (
            _folded(invoice.counterparty_tax_id) == tax_id
            and invoice.issued_at == invoice_date
            and invoice.grand_total == grand_total
        ):
            return LikelyDuplicate(
                invoice_id=invoice.invoice_id,
                basis="party_day_total",
                matched_invoice_number=invoice.invoice_number,
                same_number=False,
            )
    return None


__all__ = ["DuplicateBasis", "LikelyDuplicate", "invoice_with_same_issuer_number", "likely_duplicate_invoice"]
