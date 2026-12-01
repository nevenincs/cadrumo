"""Shared wording and typed parsing for the Records entry tools."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

from textual.widgets import Select

from ....application.ledger.transaction_projection import LedgerTransactionProjection
from ....application.modelo.finding_message_text import FindingFactKind, fact_text
from ....application.modelo.value_presentation import date_words, money_figure
from ....application.operations.public_period import PublicPeriod
from ....core.external_constants import OutputLanguage
from ....core.filing_year import four_digit_year_in
from ....core.i18n.render import lookup_translation, output_language, tr
from ....core.period import INSTALMENT_PERIOD_CODES, Period, PeriodError, StandardPeriodCode

#: The period codes an operator can choose: quarters, the annual period and months. The instalment
#: codes identify payment events and span no ledger dates, so a ledger filter leaves them out.
PERIOD_CODES: Final[tuple[str, ...]] = tuple(
    code.value for code in StandardPeriodCode if code not in INSTALMENT_PERIOD_CODES
)


def _ledger_word(prefix: str, token: str) -> str:
    """The ledger grid's word for a stored token, the word the desktop and the readable export say; else the token."""
    return lookup_translation(f"{prefix}{token.lower()}", locale=output_language()) or token


def direction_label(token: str) -> str:
    """Name a stored direction the way the ledger grid does; a token outside the closed set is shown as stored."""
    return _ledger_word("desktop.ledger.direction.", token)


def entry_date_words(text: str) -> str:
    """Write an entry's stored ISO day as every other screen writes a date; other text as stored."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return text
    return date_words(day, OutputLanguage(output_language()))


def entry_amount_words(amount: str, currency: str) -> str:
    """Write an entry's stored figure in the language's marks, as the readable export does, then its currency.

    The figure is the movement's magnitude; which way the money moved is the
    direction column's to say. Text that is no figure is shown as stored.
    """
    try:
        figure = Decimal(amount)
    except InvalidOperation:
        return f"{amount} {currency}"
    return f"{money_figure(figure, OutputLanguage(output_language()))} {currency}"


def classification_label(token: str) -> str:
    """Name a stored business classification the way the ledger grid does; an unknown token is shown as stored."""
    return _ledger_word("desktop.ledger.classification.", token)


def lifecycle_label(token: str) -> str:
    """Name a stored lifecycle state the way the ledger grid does; an unknown token is shown as stored."""
    return _ledger_word("desktop.ledger.lifecycle.", token)


def entry_label(transaction: LedgerTransactionProjection) -> str:
    """Name one entry the way the operator recorded it: date, amount and description."""
    return tr(
        "tui.ledger.entry_tools.entry_label",
        date=transaction.date,
        amount=transaction.amount,
        currency=transaction.currency,
        description=transaction.description,
    )


def short_id(transaction_id: str) -> str:
    """The first twelve characters of an identifier, enough to tell entries apart."""
    return transaction_id[:12]


def period_code_words(code: str) -> str:
    """Name a period code the way the operator reads it ("anual", "1.er trimestre"), never as the registry's code."""
    return fact_text(FindingFactKind.PERIOD, code, OutputLanguage(output_language()), box_words={}) or code


def period_options() -> tuple[tuple[str, str], ...]:
    """The period choices in words; each still submits its AEAT code."""
    return tuple((period_code_words(code), code) for code in PERIOD_CODES)


def selected_value(select: Select[str]) -> str | None:
    """The chosen value of a select, or ``None`` when it is blank."""
    return None if select.is_blank() else str(select.value)


def read_period(year_text: str, code: str | None, *, required: bool = False) -> PublicPeriod | None:
    """Parse a typed filing year and a chosen period code into the operation's period.

    Both or neither must be given; a required period refuses neither.

    Raises:
        ValueError: With operator copy when only one half is given, the year is
            not a number, or the pair names no period.
    """
    year_text = year_text.strip()
    if not year_text and code is None:
        if required:
            raise ValueError(tr("tui.ledger.entry_tools.period.required"))
        return None
    if not year_text or code is None:
        raise ValueError(tr("tui.ledger.entry_tools.period.pair"))
    year = four_digit_year_in(year_text)
    if year is None:
        raise ValueError(tr("tui.ledger.entry_tools.period.invalid"))
    try:
        return PublicPeriod.from_period(Period.from_year_and_code(year, code))
    except (PeriodError, ValueError):
        raise ValueError(tr("tui.ledger.entry_tools.period.invalid")) from None


def period_label(period: PublicPeriod | Period | None) -> str:
    """Name a period in words with its year ("2.º trimestre de 2026"), or say that every period is included."""
    if period is None:
        return tr("tui.ledger.entry_tools.period.all")
    return tr("tui.ledger.entry_tools.period.named", year=period.filing_year, period=period_code_words(period.code))


def joined(lines: Iterable[str]) -> str:
    """Join non-empty lines for one multi-line status."""
    return "\n".join(line for line in lines if line)


__all__ = [
    "PERIOD_CODES",
    "classification_label",
    "direction_label",
    "entry_label",
    "joined",
    "lifecycle_label",
    "period_code_words",
    "period_label",
    "period_options",
    "read_period",
    "selected_value",
    "short_id",
]
