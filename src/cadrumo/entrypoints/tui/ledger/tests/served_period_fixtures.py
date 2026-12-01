"""The entry-options read a screen's served years and period words come from, answered from the bundled authority."""

from __future__ import annotations

from functools import cache
from uuid import UUID

from textual.pilot import Pilot

from .....application.ledger.entry_options_operation import LedgerEntryOptionsProjection, ledger_entry_options
from .....application.ledger.period_options import LedgerPeriodsQuery
from .....core.errors.hierarchy import CadrumoError
from .....core.external_constants import OutputLanguage
from .....core.i18n.render import output_language
from .....domain.calculations.registry.authority import bundled_indexed_authority
from ...tests.settling import settle_until
from ..served_periods import ServedYearSelect


@cache
def served_entry_options(profile_id: UUID, year: int | None, language: OutputLanguage) -> LedgerEntryOptionsProjection:
    """The entry options the worker serves for ``profile_id``, with ``year``'s periods, in ``language``."""
    with bundled_indexed_authority().operation() as operation:
        return ledger_entry_options(
            profile_id, operation=operation, periods=LedgerPeriodsQuery(year=year), language=language
        )


class ServedOptionsDoor:
    """The entry-options door over the real read, recording each period query and refusing when told to."""

    def __init__(self, profile_id: UUID) -> None:
        """Answer for ``profile_id``; nothing has been asked yet."""
        self.profile_id = profile_id
        self.queries: list[LedgerPeriodsQuery | None] = []
        self.refusal: CadrumoError | None = None

    async def __call__(self, periods: LedgerPeriodsQuery | None = None) -> LedgerEntryOptionsProjection:
        """Serve the options for the asked year in the current language, as the worker would."""
        self.queries.append(periods)
        if self.refusal is not None:
            raise self.refusal
        year = None if periods is None else periods.year
        return served_entry_options(self.profile_id, year, OutputLanguage(output_language()))


async def choose_served_year[ResultT](pilot: Pilot[ResultT], choice: ServedYearSelect, year: int) -> None:
    """Choose ``year`` in ``choice`` once the served years are offered, as an operator would."""
    await settle_until(pilot, lambda: bool(choice._options[1:]), "the served filing years")
    choice.choose(year)


__all__ = ["ServedOptionsDoor", "choose_served_year", "served_entry_options"]
