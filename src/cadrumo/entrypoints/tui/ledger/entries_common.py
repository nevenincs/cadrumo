"""Shared wording and typed parsing for the Records entry tools."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation

from textual.widgets import Select

from ....application.ledger.transaction_projection import LedgerTransactionProjection
from ....application.modelo.value_presentation import date_words, money_figure
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import lookup_translation, output_language, tr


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


def selected_value(select: Select[str]) -> str | None:
    """The chosen value of a select, or ``None`` when it is blank."""
    return None if select.is_blank() else str(select.value)


def joined(lines: Iterable[str]) -> str:
    """Join non-empty lines for one multi-line status."""
    return "\n".join(line for line in lines if line)


__all__ = [
    "classification_label",
    "direction_label",
    "entry_label",
    "joined",
    "lifecycle_label",
    "selected_value",
    "short_id",
]
