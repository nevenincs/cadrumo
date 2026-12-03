"""Read the earlier ejercicio a ledger movement regularises.

A charge its body regularises after the year ends (a RETA cuota under TRLGSS
art. 308) is paid or refunded in a later year, and the movement names the year
it settles as provenance. This module admits that statement at the ledger
write boundary; where the regularisation lands is the registry's routing.
"""

from __future__ import annotations

from ...core.filing_year import four_digit_year_in
from ...domain.transactions.errors import TransactionRegularizedYearError


def regularized_year_value(value: str, *, movement_year: int) -> int | None:
    """Return the ejercicio ``value`` names for a movement booked in ``movement_year``, ``None`` when blank.

    Raises:
        TransactionRegularizedYearError: ``value`` is not a four-digit year, or
            not a year before the one the movement is booked in.
    """
    if not value.strip():
        return None
    year = four_digit_year_in(value)
    if year is None or year >= movement_year:
        raise TransactionRegularizedYearError(
            f"regularized year {value!r} is not an ejercicio before {movement_year}",
            context={"value": value.strip(), "movement_year": movement_year},
        )
    return year


__all__ = ["regularized_year_value"]
