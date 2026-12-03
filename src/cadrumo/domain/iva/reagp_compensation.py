"""The dated REAGP compensation percentages of LIVA art. 130.Cinco.

A purchase from a farmer, forester or fisher under the régimen especial de la
agricultura, ganadería y pesca carries no IVA: the buyer pays a compensación a tanto
alzado instead, the sale price times "el porcentaje que proceda", and deducts it as a
cuota soportada (art. 134.Uno). The percentage depends on the activity whose products
are sold and is "el vigente en el momento en que nazca el derecho a percibir la
compensación", so it is read off the governed fact on the operation's own date. Each
percentage is keyed by its activity, which is how a stated rate names the activity
without the activity being guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ..calculations.registry.schema_base import DateAxis
from .errors import IvaValidationError

if TYPE_CHECKING:
    from ..calculations.registry.governed_fact_scope import GovernedFactSource

REAGP_COMPENSATION_FACT_ID: Final = "liva-art-130-reagp-compensation-percentages"
_ACTIVITY_ORDER_KEY: Final = "activity.order"
_RATE_PREFIX: Final = "rate."


@dataclass(frozen=True, slots=True)
class ReagpCompensationPercentage:
    """One activity's compensation percentage, as a fraction of the sale price."""

    activity: str
    rate: Decimal


def reagp_compensation_percentages(
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> tuple[ReagpCompensationPercentage, ...]:
    """Return the compensation percentages in force on ``effective_date``, in declared order."""
    resolved = authority.resolve_governed_fact(
        MappingFactQuery(
            fact_id=REAGP_COMPENSATION_FACT_ID,
            date_axis=DateAxis.DEVENGO_DATE,
            effective_date=effective_date,
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise IvaValidationError("the REAGP compensation percentages must resolve as a mapping fact")
    entries = {str(entry.key): entry.value for entry in resolved.payload.entries}
    order = entries.get(_ACTIVITY_ORDER_KEY)
    if not isinstance(order, str) or not order.strip():
        raise IvaValidationError(f"the REAGP compensation percentages declare no {_ACTIVITY_ORDER_KEY!r}")
    activities = tuple(token.strip() for token in order.split(","))
    if any(not activity for activity in activities) or len(set(activities)) != len(activities):
        raise IvaValidationError("the REAGP compensation activity order must name distinct activities")
    percentages: list[ReagpCompensationPercentage] = []
    for activity in activities:
        rate = entries.get(f"{_RATE_PREFIX}{activity}")
        if not isinstance(rate, Decimal) or not (Decimal("0") < rate < Decimal("1")):
            raise IvaValidationError(
                f"the REAGP compensation percentage for {activity!r} must be a decimal fraction of the sale price",
            )
        percentages.append(ReagpCompensationPercentage(activity=activity, rate=rate))
    if len({percentage.rate for percentage in percentages}) != len(percentages):
        raise IvaValidationError("two REAGP compensation activities share one percentage, so a rate names neither")
    return tuple(percentages)


def reagp_compensation_activity_for_rate(
    rate: Decimal,
    *,
    effective_date: date,
    authority: GovernedFactSource,
) -> ReagpCompensationPercentage | None:
    """Return the activity whose dated percentage ``rate`` is, or ``None`` when it is none of them."""
    try:
        percentages = reagp_compensation_percentages(effective_date=effective_date, authority=authority)
    except RegistryValidationError as exc:
        raise IvaValidationError(str(exc)) from exc
    return next((percentage for percentage in percentages if percentage.rate == rate), None)


__all__ = [
    "REAGP_COMPENSATION_FACT_ID",
    "ReagpCompensationPercentage",
    "reagp_compensation_activity_for_rate",
    "reagp_compensation_percentages",
]
