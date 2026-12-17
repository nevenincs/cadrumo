"""Where a requested overview calendar range sits against the registry's filing-year envelope.

The envelope is the pinned authority's single support declaration. A calendar
year can present the obligations of its own filing year and, because a filing
window opens in the year after the period it covers, of the year before. No
calendar year is unsupported: a filing year outside the declared span is
answered from the nearest edition.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import BaseModel

from ...core.filing_year import FilingYear
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.schema_references import TemporalSupportEnvelope
from .calendar_models import OverviewCalendarRange


class OverviewCalendarSupportState(StrEnum):
    """How much of a requested calendar range the filing-year envelope serves.

    Attributes:
        SUPPORTED: Every served filing year lies inside the declared span.
        PROJECTED: Some served filing year lies outside the declared span and is
            answered from the nearest edition at calculation grade at most.
    """

    SUPPORTED = "supported"
    PROJECTED = "projected"


def calendar_support_state(
    calendar_range: OverviewCalendarRange, envelope: TemporalSupportEnvelope
) -> OverviewCalendarSupportState:
    """Classify ``calendar_range`` against the envelope's declared floor and authored horizon."""
    if any(year < envelope.floor or year > envelope.horizon for year in calendar_range.covered_years()):
        return OverviewCalendarSupportState.PROJECTED
    return OverviewCalendarSupportState.SUPPORTED


class OverviewCalendarSupport(BaseModel):
    """The envelope a calendar read was served under, and the requested range's place in it.

    ``floor``, ``horizon`` and ``hard_ceiling`` are the pinned authority's
    bounds as its catalogue resolves them; ``hard_ceiling`` is ``None`` when the
    envelope stays open above the horizon.
    """

    model_config = STRICT_FROZEN_CONFIG

    floor: FilingYear
    horizon: FilingYear
    hard_ceiling: FilingYear | None
    state: OverviewCalendarSupportState

    @classmethod
    def for_range(cls, calendar_range: OverviewCalendarRange, envelope: TemporalSupportEnvelope) -> Self:
        """Capture the envelope's bounds and classify ``calendar_range`` against them."""
        return cls(
            floor=envelope.floor,
            horizon=envelope.horizon,
            hard_ceiling=envelope.hard_ceiling,
            state=calendar_support_state(calendar_range, envelope),
        )

    def envelope(self) -> TemporalSupportEnvelope:
        """Rebuild the served envelope from its captured bounds."""
        return TemporalSupportEnvelope(floor=self.floor, horizon=self.horizon, hard_ceiling=self.hard_ceiling)


__all__ = [
    "OverviewCalendarSupport",
    "OverviewCalendarSupportState",
    "calendar_support_state",
]
