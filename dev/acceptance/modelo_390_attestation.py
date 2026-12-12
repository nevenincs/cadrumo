"""When an acceptance journey observes the Modelo 390 attestation of a year's last Modelo 303 period.

The application owns the first day that attestation may be observed
(:func:`modelo_390_attestation_first_day`), for a Modelo 303 period. The
journeys attest the year's last period, which closes with the year itself, so
they observe at noon UTC on the first day the owning rule admits for the year's
last quarter. A monthly filer's last month closes on the same day.
"""

from __future__ import annotations

from datetime import UTC, datetime, time

from cadrumo.application.modelo.m303_exonerado_390_applicability_attestation import modelo_390_attestation_first_day
from cadrumo.core.period import Period, StandardPeriodCode

_OBSERVATION_TIME = time(12, tzinfo=UTC)


def year_end_attestation_observed_at(year: int) -> datetime:
    """Return noon UTC on the first day the owning rule admits an attestation of ``year``'s last period."""
    closing_period = Period.from_year_and_code(year, StandardPeriodCode.Q4)
    return datetime.combine(modelo_390_attestation_first_day(closing_period), _OBSERVATION_TIME)


def year_end_attestation_observed_at_text(year: int) -> str:
    """Return :func:`year_end_attestation_observed_at` as the ISO 8601 text the CLI's ``--observed-at`` takes."""
    return year_end_attestation_observed_at(year).isoformat()
