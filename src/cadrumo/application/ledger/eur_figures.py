"""The euro base and cuota one ledger write leaves on a foreign-currency row.

A write states the pair, asks for it to be derived from the stored rate
(LIVA art. 79.Once), or leaves it alone. A pair left alone stays while the
facts it answers for stand; once the native base, tipo, cuota, recargo,
currency or devengo moves, it describes another operation and is withdrawn,
kept in the row's history like every pair the row has carried.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ...core.external_constants import DEFAULT_CURRENCY
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.eur_tax_substrate import (
    EurTaxSubstrate,
    derive_eur_tax_substrate,
    stated_eur_tax_substrate,
)
from ...domain.transactions.models import Transaction

__all__ = ["EurFiguresRequest", "EurFiguresWrite", "eur_figures_after_write"]


@dataclass(frozen=True, slots=True)
class EurFiguresRequest:
    """What one write asks of the euro figures.

    ``stated`` is the pair the person states, ``(None, None)`` withdrawing it;
    ``None`` when the write states nothing about it.
    """

    stated: tuple[Decimal | None, Decimal | None] | None = None
    derive: bool = False


@dataclass(frozen=True, slots=True)
class EurFiguresWrite:
    """The row's euro figures after the write, as the facts it is written with."""

    currency: str
    taxable_base: Decimal | None
    iva_rate: Decimal | None
    iva_amount: Decimal | None
    recargo_amount: Decimal | None
    devengo_date: date


def eur_figures_after_write(
    current: Transaction | None,
    request: EurFiguresRequest,
    written: EurFiguresWrite,
) -> tuple[EurTaxSubstrate | None, tuple[EurTaxSubstrate, ...]]:
    """Return the current euro figures and their history once ``written`` is stored.

    ``current`` is the stored row the write replaces, ``None`` for a new row.

    Raises:
        TransactionValidationError: A derivation was asked for and the stored
            rate cannot give the figures, or a stated pair is not a pair of
            euro amounts.
    """
    previous = None if current is None else current.eur_tax_substrate
    history = () if current is None else current.eur_tax_substrate_history
    replacement = _requested_figures(current, request, written)
    if isinstance(replacement, _Unchanged):
        if previous is not None and (written.currency == DEFAULT_CURRENCY or _answers_other_facts(current, written)):
            return None, history
        return previous, history
    if replacement is None:
        return None, history
    if replacement == previous:
        return previous, history
    return replacement, (*history, replacement)


class _Unchanged:
    """The write says nothing about the euro figures."""


_UNCHANGED = _Unchanged()


def _requested_figures(
    current: Transaction | None, request: EurFiguresRequest, written: EurFiguresWrite
) -> EurTaxSubstrate | _Unchanged | None:
    if request.derive:
        stored = current if current is not None and current.raw.currency == written.currency else None
        return derive_eur_tax_substrate(
            currency=written.currency,
            taxable_base=written.taxable_base,
            iva_rate=written.iva_rate,
            recargo_amount=written.recargo_amount,
            fx_rate=None if stored is None else stored.fx_rate,
            rate_date=None if stored is None else stored.rate_date,
            rate_source=None if stored is None else stored.rate_source,
            devengo_date=written.devengo_date,
        )
    if request.stated is None:
        return _UNCHANGED
    base, cuota = request.stated
    if base is None or cuota is None:
        return None
    return stated_eur_tax_substrate(taxable_base_eur=base, iva_amount_eur=cuota)


def _answers_other_facts(current: Transaction | None, written: EurFiguresWrite) -> bool:
    if current is None:
        return False
    return (
        current.raw.currency != written.currency
        or current.taxable_base != written.taxable_base
        or current.iva_rate != written.iva_rate
        or current.iva_amount != written.iva_amount
        or current.recargo_amount != written.recargo_amount
        or transaction_operation_date(current) != written.devengo_date
    )
