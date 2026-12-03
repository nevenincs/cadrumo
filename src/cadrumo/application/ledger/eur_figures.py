"""The euro base and cuota one ledger write leaves on a foreign-currency row.

A write states the figures (the base and cuota, and the recargo de
equivalencia when the row carries one), asks for them to be derived from the
stored rate (LIVA art. 79.Once), or leaves them alone. A pair left alone stays while the
facts it answers for stand. Once the native base, tipo, cuota, recargo,
currency or devengo moves, a derived pair is derived again from the stored
rate, or withdrawn when the rate can no longer give it; a pair the person
stated is their own fact and stays, unless the edit contradicts it, which is
refused. A row moved into euros keeps no euro pair. Every pair the row has
carried stays in its history, and :func:`eur_figures_effect` names what a
write did to a pair it did not ask about, so nothing changes unannounced.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.parsing.codes import IsoCurrencyCode
from ...domain.iva.recargo_equivalencia import recargo_rate_record_for_applied_rate
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.eur_tax_substrate import (
    EurTaxSubstrate,
    EurTaxSubstrateOrigin,
    derive_eur_tax_substrate,
    stated_eur_figures,
)
from ...domain.transactions.models import Transaction
from ..aggregation.iva_recargo_screen import within_published_recargo

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

__all__ = [
    "EurFiguresEffect",
    "EurFiguresRequest",
    "EurFiguresWrite",
    "eur_figures_after_write",
    "eur_figures_effect",
]


class EurFiguresEffect(StrEnum):
    """What a write that did not ask about the euro figures did to the pair the row held."""

    REDERIVED = "rederived"
    WITHDRAWN = "withdrawn"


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
            rate cannot give the figures, a stated pair is not a pair of euro
            amounts, or the write contradicts a pair the person stated.
    """
    previous = None if current is None else current.eur_tax_substrate
    history = () if current is None else current.eur_tax_substrate_history
    replacement = _requested_figures(current, request, written, operation)
    if isinstance(replacement, _Unchanged):
        replacement = _held_figures(current, previous, written, operation)
    if replacement is None:
        return None, history
    if replacement == previous:
        return previous, history
    return replacement, (*history, replacement)


def eur_figures_effect(before: Transaction, after: Transaction, *, asked: bool) -> EurFiguresEffect | None:
    """Name what a write did to the euro pair ``before`` held, when the write did not ask about it.

    ``asked`` is whether the write stated euro figures or asked for their
    derivation; what it asked for is its own answer and is not reported again.
    """
    held = before.eur_tax_substrate
    if asked or held is None or after.eur_tax_substrate == held:
        return None
    return EurFiguresEffect.WITHDRAWN if after.eur_tax_substrate is None else EurFiguresEffect.REDERIVED


def _held_figures(
    current: Transaction | None,
    previous: EurTaxSubstrate | None,
    written: EurFiguresWrite,
    operation: PinnedAuthorityOperation | None,
) -> EurTaxSubstrate | None:
    """Return the pair a write that says nothing about the euro figures leaves on the row."""
    if previous is None or current is None:
        return previous
    if written.currency == DEFAULT_CURRENCY:
        return None
    if previous.origin is EurTaxSubstrateOrigin.STATED:
        _refuse_contradicted_statement(previous, written)
        return previous
    if not _answers_other_facts(current, written):
        return previous
    try:
        return _derived_figures(current, written, operation)
    except TransactionValidationError:
        return None


def _refuse_contradicted_statement(stated: EurTaxSubstrate, written: EurFiguresWrite) -> None:
    """Refuse a write whose native figures contradict the euro pair the person stated.

    A cuota and its euro figure are the same tax in two currencies, so one is
    zero exactly when the other is (LIVA art. 79.Once converts, it does not
    create or remove a cuota); the same holds for a recargo de equivalencia.
    """
    native_cuota = written.iva_amount
    if native_cuota is None and written.iva_rate is not None and written.taxable_base is not None:
        native_cuota = written.taxable_base * written.iva_rate
    if native_cuota is not None and (native_cuota == 0) != (stated.iva_amount_eur == 0):
        raise TransactionValidationError(
            "the stated euro cuota contradicts the row's cuota",
            translated_message="errors.transaction.eur_figures.stated_cuota_contradicted",
        )
    native_recargo = written.recargo_amount or Decimal(0)
    stated_recargo = stated.recargo_amount_eur or Decimal(0)
    if native_recargo == 0 and stated_recargo != 0:
        raise TransactionValidationError(
            "the stated euro recargo contradicts the row's recargo",
            translated_message="errors.transaction.eur_figures.stated_recargo_contradicted",
        )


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
        return _derived_figures(current, written, operation)
    if request.stated is None:
        return _UNCHANGED
    base, cuota, recargo = request.stated
    return stated_eur_figures(taxable_base_eur=base, iva_amount_eur=cuota, recargo_amount_eur=recargo)


def _derived_figures(
    current: Transaction | None, written: EurFiguresWrite, operation: PinnedAuthorityOperation | None
) -> EurTaxSubstrate:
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
