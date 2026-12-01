"""The filing years and period words the ledger's entry-options read serves, rendered and nothing more.

The backend owns how a period is named. The entry-options operation serves, for
one year, every period with its words alone (``name_words``) and with its year
(``label_words``), and the filing years the pinned authority admits. A screen
offers those years and periods as choices and writes a period it shows by
looking up the served ``label_words``; it never builds period words itself.

``ServedYearSelect`` offers the served filing years, newest first, and
``ServedPeriodPicker`` a served year beside the served periods; every form that
asks for a filing year uses one of them, so no screen takes a typed year. When
the read is refused the choice stays empty and the refusal is said through the
callback the screen passes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import override
from uuid import UUID

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Select

from ....application.ledger.period_options import LedgerPeriodsProjection, LedgerPeriodsQuery
from ....application.operations.public_period import PublicPeriod
from ....core.errors.error_codes import resolve_error_message
from ....core.errors.hierarchy import CadrumoError, InternalInvariantError
from ....core.i18n.render import output_language, tr
from ....core.period import Period, PeriodError
from .controller import LedgerWorkspaceController
from .link_picker import LedgerLinkOptionsDoorV1


def year_choices(periods: LedgerPeriodsProjection) -> tuple[tuple[str, str], ...]:
    """The served filing years as choices, newest first; each submits its year."""
    return tuple((str(year), str(year)) for year in reversed(periods.filing_years))


def period_choices(periods: LedgerPeriodsProjection) -> tuple[tuple[str, str], ...]:
    """The served periods as choices in their served words; each submits its period code."""
    return tuple((served.name_words, served.period.code) for served in periods.periods)


def served_options(controller: LedgerWorkspaceController) -> LedgerLinkOptionsDoorV1:
    """The workspace's entry-options read, which every Ledger tool's years and period words come from.

    Raises:
        InternalInvariantError: When the workspace was injected without it.
    """
    door = controller.link_options_door
    if door is None:
        raise InternalInvariantError("the Ledger workspace was injected without its entry-options read")
    return door


def _same_profile(held: UUID | None, answered: UUID) -> UUID:
    """The profile an answer is for, once it is the one already held.

    Raises:
        InternalInvariantError: When the read answers for another profile than the one held.
    """
    if held is not None and answered != held:
        raise InternalInvariantError("the entry options answered for another profile")
    return answered


def chosen_period(year: str | None, code: str | None, *, required: bool = False) -> PublicPeriod | None:
    """The period a chosen served year and a chosen served period code name.

    Both or neither must be chosen; a required period refuses neither.

    Raises:
        ValueError: With operator copy when only one half is chosen, or none is and one is required.
    """
    if year is None and code is None:
        if required:
            raise ValueError(tr("tui.ledger.entry_tools.period.required"))
        return None
    if year is None or code is None:
        raise ValueError(tr("tui.ledger.entry_tools.period.pair"))
    try:
        return PublicPeriod.from_period(Period.from_year_and_code(int(year), code))
    except (PeriodError, ValueError):
        raise ValueError(tr("tui.ledger.entry_tools.period.invalid")) from None


class ServedPeriodWords:
    """The served words of every period a screen shows, read once per year and language.

    ``fetch`` asks the entry-options read for the years of the periods given that
    are not yet held in the current language; ``label`` then writes a period in
    the words served for it with its year, and ``name`` in its words alone.
    """

    def __init__(self, door: LedgerLinkOptionsDoorV1, *, profile_id: UUID | None = None) -> None:
        """Bind the read to the exact profile the screen works for.

        A screen that holds no profile identity of its own leaves ``profile_id``
        out: the first answer's profile is then held, and every later answer must
        be for the same one.
        """
        self._door = door
        self._profile_id = profile_id
        self._labels: dict[tuple[str, int], Mapping[str, tuple[str, str]]] = {}

    async def fetch(self, periods: Iterable[PublicPeriod | Period | None]) -> None:
        """Hold the served words of the years ``periods`` fall in, in the current language.

        Raises:
            CadrumoError: When the entry-options read refuses.
            InternalInvariantError: When the read answers for another profile or another year.
        """
        language = output_language()
        years = sorted({period.filing_year for period in periods if period is not None})
        for year in years:
            if (language, year) in self._labels:
                continue
            options = await self._door(LedgerPeriodsQuery(year=year))
            self._profile_id = _same_profile(self._profile_id, options.profile_id)
            if options.periods.year != year:
                raise InternalInvariantError("the entry options answered for another year")
            self._labels[language, year] = {
                served.period.code: (served.name_words, served.label_words) for served in options.periods.periods
            }

    def holds(self, periods: Iterable[PublicPeriod | Period | None]) -> bool:
        """Whether the served words of every one of ``periods`` are held in the current language."""
        language = output_language()
        return all(
            period is None or period.code in self._labels.get((language, period.filing_year), {}) for period in periods
        )

    def label(self, period: PublicPeriod | Period | None) -> str:
        """Write ``period`` in its served words, or say that every period is included.

        Raises:
            InternalInvariantError: When the period's year was not read first.
        """
        if period is None:
            return tr("tui.ledger.entry_tools.period.all")
        return self._served(period)[1]

    def name(self, period: PublicPeriod | Period) -> str:
        """Write ``period`` in its served words without its year.

        Raises:
            InternalInvariantError: When the period's year was not read first.
        """
        return self._served(period)[0]

    def _served(self, period: PublicPeriod | Period) -> tuple[str, str]:
        held = self._labels.get((output_language(), period.filing_year))
        words = None if held is None else held.get(period.code)
        if words is None:
            raise InternalInvariantError("a period was shown before its served words were read")
        return words


class ServedYearSelect(Select[str]):
    """A choice of the filing years the entry-options read serves, newest first; never a typed year."""

    def __init__(
        self,
        door: LedgerLinkOptionsDoorV1,
        *,
        prompt_key: str,
        refused: Callable[[str], None],
        profile_id: UUID | None = None,
        id: str | None = None,
        year: int | None = None,
        reads: bool = True,
        starts_at_served_year: bool = False,
        offered: Callable[[], None] | None = None,
    ) -> None:
        """Read the years once mounted; ``year`` is chosen when it is one of them, ``refused`` hears a refusal.

        A select that ``reads`` nothing is offered its years by the picker that holds it. Without
        ``profile_id`` the first answer's profile is held and every later answer must match it.
        A select that ``starts_at_served_year`` chooses the served current year when no other year is
        chosen or asked for; ``offered`` hears each time the years arrive.
        """
        super().__init__((), prompt=tr(prompt_key), id=id)
        self._prompt_key = prompt_key
        self._door = door
        self._profile_id = profile_id
        self._refused = refused
        self._wanted = year
        self._reads = reads
        self._offered = offered
        self._starts_at_served_year = starts_at_served_year

    def on_mount(self) -> None:
        """Ask for the served years off the loop."""
        if self._reads:
            self.run_worker(self._offer(), group=f"served-years-{self.id}", exclusive=True)

    async def _offer(self) -> None:
        try:
            options = await self._door()
        except CadrumoError as error:
            self._refused(resolve_error_message(error))
            return
        self._profile_id = _same_profile(self._profile_id, options.profile_id)
        self.offer(options.periods)

    def offer(self, periods: LedgerPeriodsProjection) -> None:
        """Offer the served years, keeping the year already chosen, else the one asked for."""
        kept = self.chosen_year() or self._wanted
        if kept is None and self._starts_at_served_year:
            kept = periods.year
        self.set_options(year_choices(periods))
        if kept is not None and kept in periods.filing_years:
            self.value = str(kept)
        if self._offered is not None:
            self._offered()

    def reword(self) -> None:
        """Say the prompt in the current language; the years themselves are digits."""
        self.prompt = tr(self._prompt_key)

    @override
    def clear(self) -> None:
        """Choose no year, and forget any year asked for before the years arrived."""
        self._wanted = None
        super().clear()

    def choose(self, year: int) -> None:
        """Choose ``year`` once it is offered; a year the read does not serve stays unchosen."""
        self._wanted = year
        if any(value == str(year) for _, value in self._options if isinstance(value, str)):
            self.value = str(year)

    def chosen_year(self) -> int | None:
        """The chosen year, or ``None`` while none is."""
        return None if self.is_blank() else int(str(self.value))


class ServedPeriodPicker(Horizontal):
    """A served filing year beside the served periods of the ledger, both chosen from what the read serves."""

    def __init__(
        self,
        door: LedgerLinkOptionsDoorV1,
        *,
        refused: Callable[[str], None],
        prefix: str,
        profile_id: UUID | None = None,
        classes: str | None = None,
    ) -> None:
        """Lay out the two choices as ``prefix-year`` and ``prefix-period`` inside ``prefix-when``.

        Without ``profile_id`` the first answer's profile is held and every later answer must match it.
        """
        super().__init__(id=f"{prefix}-when", classes=classes)
        self._prefix = prefix
        self._door = door
        self._profile_id = profile_id
        self._refused = refused
        self._wanted_code: str | None = None
        self._offered_codes: frozenset[str] = frozenset()

    @override
    def compose(self) -> ComposeResult:
        yield ServedYearSelect(
            self._door,
            profile_id=self._profile_id,
            prompt_key="tui.ledger.entry_tools.field.year",
            refused=self._refused,
            id=f"{self._prefix}-year",
            reads=False,
        )
        yield Select[str]((), prompt=tr("tui.ledger.entry_tools.period.any"), id=f"{self._prefix}-period")

    def on_mount(self) -> None:
        """Ask for the served periods off the loop."""
        self.run_worker(self.reword(), group=f"served-periods-{self.id}", exclusive=True)

    async def reword(self) -> None:
        """Read the served years and periods in the current language and offer them, keeping what is chosen."""
        try:
            options = await self._door()
        except CadrumoError as error:
            self._refused(resolve_error_message(error))
            return
        self._profile_id = _same_profile(self._profile_id, options.profile_id)
        self.query_one(f"#{self._prefix}-year", ServedYearSelect).offer(options.periods)
        period: Select[str] = self.query_one(f"#{self._prefix}-period", Select)
        kept = self._wanted_code if period.is_blank() else str(period.value)
        period.set_options(period_choices(options.periods))
        self._offered_codes = frozenset(served.period.code for served in options.periods.periods)
        if kept is not None and kept in self._offered_codes:
            period.value = kept
        period.prompt = tr("tui.ledger.entry_tools.period.any")

    def choose(self, period: PublicPeriod | None) -> None:
        """Show ``period`` as chosen, or no period."""
        year = self.query_one(f"#{self._prefix}-year", ServedYearSelect)
        code: Select[str] = self.query_one(f"#{self._prefix}-period", Select)
        if period is None:
            self._wanted_code = None
            year.clear()
            code.clear()
            return
        year.choose(period.filing_year)
        self._wanted_code = period.code
        if period.code in self._offered_codes:
            code.value = period.code

    def chosen(self, *, required: bool = False) -> PublicPeriod | None:
        """The chosen period, or ``None`` when none is.

        Raises:
            ValueError: With operator copy when only one half is chosen, or none is and one is required.
        """
        year = self.query_one(f"#{self._prefix}-year", ServedYearSelect).chosen_year()
        code: Select[str] = self.query_one(f"#{self._prefix}-period", Select)
        return chosen_period(
            None if year is None else str(year), None if code.is_blank() else str(code.value), required=required
        )


__all__ = [
    "ServedPeriodPicker",
    "ServedPeriodWords",
    "ServedYearSelect",
    "chosen_period",
    "period_choices",
    "served_options",
    "year_choices",
]
