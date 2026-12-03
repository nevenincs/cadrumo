"""The euro base and cuota one ledger write leaves on a foreign-currency row.

A write states the figures (the base and cuota, and the recargo de
equivalencia when the row carries one), asks for them to be derived from the
stored rate (LIVA art. 79.Once), or leaves them alone. A pair left alone stays while the
facts it answers for stand; once the native base, tipo, cuota, recargo,
currency or devengo moves, it describes another operation and is withdrawn,
kept in the row's history like every pair the row has carried.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.parsing.codes import IsoCurrencyCode
from ...domain.iva.recargo_equivalencia import recargo_rate_record_for_applied_rate
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.eur_tax_substrate import (
    EurTaxSubstrate,
    derive_eur_tax_substrate,
    stated_eur_tax_substrate,
)
from ...domain.transactions.models import Transaction
from ..aggregation.iva_recargo_screen import within_published_recargo

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

__all__ = ["EurFiguresRequest", "EurFiguresWrite", "eur_figures_after_write"]


@dataclass(frozen=True, slots=True)
class EurFiguresRequest:
    """What one write asks of the euro figures.

    ``stated`` is the base, cuota and recargo the person states, all ``None``
    withdrawing them; ``None`` when the write states nothing about them.
    """

    stated: tuple[Decimal | None, Decimal | None, Decimal | None] | None = None
    derive: bool = False


@dataclass(frozen=True, slots=True)
class EurFiguresWrite:
    """The row's euro figures after the write, as the facts it is written with."""

    currency: IsoCurrencyCode
    taxable_base: Decimal | None
    iva_rate: Decimal | None
    iva_amount: Decimal | None
    recargo_amount: Decimal | None
    devengo_date: date


def eur_figures_after_write(
    current: Transaction | None,
    request: EurFiguresRequest,
    written: EurFiguresWrite,
    *,
    operation: PinnedAuthorityOperation | None = None,
) -> tuple[EurTaxSubstrate | None, tuple[EurTaxSubstrate, ...]]:
    """Return the current euro figures and their history once ``written`` is stored.

    ``current`` is the stored row the write replaces, ``None`` for a new row.
    ``operation`` is the pinned authority a derivation reads the published
    recargo rate from; a write that asks for no derivation needs none.

    Raises:
        TransactionValidationError: A derivation was asked for and the stored
            rate cannot give the figures, or a stated pair is not a pair of
            euro amounts.
    """
    previous = None if current is None else current.eur_tax_substrate
    history = () if current is None else current.eur_tax_substrate_history
    replacement = _requested_figures(current, request, written, operation)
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
    current: Transaction | None,
    request: EurFiguresRequest,
    written: EurFiguresWrite,
    operation: PinnedAuthorityOperation | None,
) -> EurTaxSubstrate | _Unchanged | None:
    if request.derive:
        stored = current if current is not None and current.raw.currency == written.currency else None
        return derive_eur_tax_substrate(
            currency=written.currency,
            taxable_base=written.taxable_base,
            iva_rate=written.iva_rate,
            recargo_amount=written.recargo_amount,
            recargo_rate=_published_recargo_rate(written, operation),
            fx_rate=None if stored is None else stored.fx_rate,
            rate_date=None if stored is None else stored.rate_date,
            rate_source=None if stored is None else stored.rate_source,
            devengo_date=written.devengo_date,
        )
    if request.stated is None:
        return _UNCHANGED
    base, cuota, recargo = request.stated
    if base is None and cuota is None and recargo is None:
        return None
    if base is None or cuota is None:
        raise TransactionValidationError("the euro base and the euro cuota are stated together")
    return stated_eur_tax_substrate(taxable_base_eur=base, iva_amount_eur=cuota, recargo_amount_eur=recargo)


def _published_recargo_rate(written: EurFiguresWrite, operation: PinnedAuthorityOperation | None) -> Decimal | None:
    """Return the published recargo rate that gives the row's native recargo, or ``None``.

    ``None`` when the row carries no recargo, or the registry publishes no rate
    for its tipo at the devengo that the recorded recargo is the product of.
    """
    recargo = written.recargo_amount
    if recargo is None or recargo == Decimal(0) or written.taxable_base is None or written.iva_rate is None:
        return None
    if operation is None:
        raise InternalInvariantError("deriving a recargo's euro figure needs the pinned authority it is published in")
    record = recargo_rate_record_for_applied_rate(written.iva_rate, written.devengo_date, operation=operation)
    if record is None or not within_published_recargo(declared=recargo, base=written.taxable_base, record=record):
        return None
    return record.recargo_rate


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
