"""Whether the amounts a movement states agree with each other, and which field to look at when they do not.

The ledger takes a movement as it is written. One whose figures disagree is marked
here, and every declaration leaves it out and names it until they agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ...core.money.rounding import CENT, round_to_cents
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from .eur_tax_substrate import EurTaxSubstrateOrigin
from .gross_validation import AmountInconsistency, gross_inconsistency
from .models import Transaction
from .retencion_facts import retencion_effective_date

CUOTA_DISAGREES_LOCALE_KEY = "aggregation.iva_ledger.errors.cuota_disagrees_with_rate"
"""The sentence said for a cuota that is not its base at its tipo; it names the four figures."""

CUOTA_FIELD = "iva_amount"
"""The field a cuota disagreement names."""

EURO_CUOTA_FIELD = "iva_amount_eur"
"""The field named when a stated euro cuota contradicts the movement's own."""

EURO_RECARGO_FIELD = "recargo_amount_eur"
"""The field named when a euro recargo is stated for a movement that carries none."""

EURO_CUOTA_CONTRADICTED_LOCALE_KEY = "errors.transaction.eur_figures.stated_cuota_contradicted"
EURO_RECARGO_CONTRADICTED_LOCALE_KEY = "errors.transaction.eur_figures.stated_recargo_contradicted"


@dataclass(frozen=True, slots=True)
class CuotaDisagreement:
    """One row's recorded cuota set beside the cuota its base and tipo give."""

    base: Decimal
    rate: Decimal
    expected: Decimal
    declared: Decimal


def cuota_disagreement(transaction: Transaction) -> CuotaDisagreement | None:
    """Return the row's figures when its cuota is not its base at its tipo beyond one cent.

    Recargo de equivalencia is left out: its own tipo is not carried on the row,
    only its amount, so only the IVA cuota is recomputed. A row without a base,
    a cuota or a tipo has nothing to compare.
    """
    taxable_base = transaction.taxable_base
    iva_amount = transaction.iva_amount
    iva_rate = transaction.iva_rate
    if taxable_base is None or iva_amount is None or iva_rate is None:
        return None
    expected_cuota = (taxable_base * iva_rate).quantize(Decimal("0.0001"))
    if abs(iva_amount - expected_cuota) <= CENT:
        return None
    return CuotaDisagreement(
        base=taxable_base, rate=iva_rate, expected=round_to_cents(expected_cuota), declared=iva_amount
    )


def eur_figure(amount: Decimal) -> str:
    """An amount as the operator reads it: two decimals and the currency, whatever scale it was stored at."""
    return f"{round_to_cents(amount):.2f} EUR"


def percent_figure(rate: Decimal) -> str:
    """A fractional tipo as a percentage without trailing zeros, ``0.21`` as ``21%`` and ``0.055`` as ``5.5%``."""
    percent = (rate * 100).normalize()
    return f"{percent:f}%"


def cuota_inconsistency(transaction: Transaction) -> AmountInconsistency | None:
    """Describe a cuota that is not its base at its tipo, or ``None`` when it is or too little is stated."""
    disagreement = cuota_disagreement(transaction)
    if disagreement is None:
        return None
    return AmountInconsistency(
        field=CUOTA_FIELD,
        locale_key=CUOTA_DISAGREES_LOCALE_KEY,
        context={
            "base": eur_figure(disagreement.base),
            "rate": percent_figure(disagreement.rate),
            "declared": eur_figure(disagreement.declared),
            "expected": eur_figure(disagreement.expected),
        },
    )


def stated_euro_inconsistency(transaction: Transaction) -> AmountInconsistency | None:
    """Describe a euro cuota or recargo the person stated that the movement's own cuota or recargo contradicts.

    A cuota and its euro figure are the same tax in two currencies, so one is
    zero exactly when the other is (LIVA art. 79.Once converts, it does not
    create or remove a cuota); the same holds for a recargo de equivalencia.
    """
    stated = transaction.eur_tax_substrate
    if stated is None or stated.origin is not EurTaxSubstrateOrigin.STATED or transaction.taxable_base is None:
        return None
    cuota = transaction.iva_amount
    if cuota is None and transaction.iva_rate is not None:
        cuota = transaction.taxable_base * transaction.iva_rate
    if cuota is not None and (cuota == 0) != (stated.iva_amount_eur == 0):
        return AmountInconsistency(field=EURO_CUOTA_FIELD, locale_key=EURO_CUOTA_CONTRADICTED_LOCALE_KEY, context={})
    recargo = transaction.recargo_amount or Decimal(0)
    stated_recargo = stated.recargo_amount_eur or Decimal(0)
    if recargo == 0 and stated_recargo != 0:
        return AmountInconsistency(
            field=EURO_RECARGO_FIELD, locale_key=EURO_RECARGO_CONTRADICTED_LOCALE_KEY, context={}
        )
    return None


def amount_inconsistency(transaction: Transaction, *, authority: GovernedFactSource) -> AmountInconsistency | None:
    """Describe the first disagreement among a movement's own amounts, or ``None`` when they agree.

    A movement that states too little to compare is incomplete, not inconsistent.
    """
    euros = stated_euro_inconsistency(transaction)
    if euros is not None or transaction.taxable_base is None or transaction.iva_amount is None:
        return euros
    return gross_inconsistency(
        raw_amount=transaction.raw.amount,
        taxable_base=transaction.taxable_base,
        iva_amount=transaction.iva_amount,
        recargo_amount=transaction.recargo_amount,
        iva_category=transaction.iva_category,
        direction=transaction.direction,
        category_id=transaction.category_id,
        irpf_category=transaction.irpf_category,
        effective_date=retencion_effective_date(
            value_date=transaction.raw.value_date,
            booked_date=transaction.raw.booked_date,
        ),
        authority=authority,
    ) or cuota_inconsistency(transaction)
