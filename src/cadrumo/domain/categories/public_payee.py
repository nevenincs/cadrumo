"""Registry-owned recognition of public payees a bank statement names.

The registry lists a few public bodies whose debit a statement shows as its
counterparty, each with the spending category and classification its payment
is offered. A counterparty matches a payee when one of the payee's names
appears in it as whole words, after folding case and accents; free text
elsewhere on the movement is never read. The match is an offer for the person
to accept or reject, never a classification.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final

from ...core.text_fold import fold_printed_phrase
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.facts.resolution import required_mapping_entry, unique_mapping_tokens
from ..calculations.registry.facts.string_mapping import (
    MappingValueWhitespace,
    StringMappingFact,
    StringMappingPolicy,
)
from ..calculations.registry.facts.variants import FactSelector
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.schema_base import DateAxis
from ..transactions.enums import BusinessClassification, TransactionDirection
from .spending_category import SpendingCategory
from .spending_category_catalogue import require_spending_category

_ENTRY_SUBJECT: Final = "public payee recognition"
_ORDER_KEY: Final = "public_payee.order"
_PREFIX: Final = "public_payee."
_WORD = re.compile(r"\w+")

_ENTRIES_FACT = StringMappingFact(
    fact_id="categories.profile",
    date_axis=DateAxis.FILING_PERIOD,
    policy=StringMappingPolicy(subject=_ENTRY_SUBJECT, value_whitespace=MappingValueWhitespace.PRESERVE),
    selectors=(FactSelector(name="scope", value="public_payee_recognition"),),
)


def payee_words(text: str) -> tuple[str, ...]:
    """The words of ``text`` a payee name is matched against: case and accents folded, punctuation dropped."""
    return tuple(match.group() for match in _WORD.finditer(fold_printed_phrase(text)))


@dataclass(frozen=True, slots=True)
class PublicPayee:
    """One registry-declared public payee and what its payment is offered."""

    token: str
    names: tuple[tuple[str, ...], ...]
    direction: TransactionDirection
    category: SpendingCategory
    classification: BusinessClassification

    def named_by(self, counterparty: str) -> bool:
        """Whether one of the payee's names appears in ``counterparty`` as whole words."""
        words = payee_words(counterparty)
        return any(words[start : start + len(name)] == name for name in self.names for start in range(len(words)))


def _payee(
    entries: Mapping[str, str], token: str, *, effective_date: date, authority: GovernedFactSource
) -> PublicPayee:
    prefix = f"{_PREFIX}{token}."
    names = tuple(
        payee_words(name) for name in unique_mapping_tokens(entries, f"{prefix}names", subject=_ENTRY_SUBJECT)
    )
    if not all(names):
        raise RegistryValidationError(f"public payee {token!r} declares a name with no word")
    try:
        direction = TransactionDirection(required_mapping_entry(entries, f"{prefix}direction", subject=_ENTRY_SUBJECT))
        classification = BusinessClassification(
            required_mapping_entry(entries, f"{prefix}classification", subject=_ENTRY_SUBJECT)
        )
    except ValueError as exc:
        raise RegistryValidationError(
            f"public payee {token!r} declares an unknown direction or classification"
        ) from exc
    return PublicPayee(
        token=token,
        names=names,
        direction=direction,
        category=require_spending_category(
            required_mapping_entry(entries, f"{prefix}category", subject=_ENTRY_SUBJECT),
            effective_date=effective_date,
            authority=authority,
        ),
        classification=classification,
    )


def resolve_public_payees(*, effective_date: date, authority: GovernedFactSource) -> tuple[PublicPayee, ...]:
    """Resolve the dated public payees through the facts authority, in their declared order."""
    selected = require_governed_fact_authority(authority, subject=_ENTRY_SUBJECT)
    entries = _ENTRIES_FACT.resolve_entries(selected, effective_date=effective_date)
    return tuple(
        _payee(entries, token, effective_date=effective_date, authority=selected)
        for token in unique_mapping_tokens(entries, _ORDER_KEY, subject=_ENTRY_SUBJECT)
    )


class DatedPublicPayees:
    """The public payees in force on each date asked, resolved once per date for this reader's life.

    A listing reads the payees for every row it serves; a page's rows share few
    dates, so each date's payees are resolved once rather than once per row.
    """

    __slots__ = ("_authority", "_by_date")

    def __init__(self, authority: GovernedFactSource) -> None:
        """Read every date through ``authority``."""
        self._authority = authority
        self._by_date: dict[date, tuple[PublicPayee, ...]] = {}

    def on(self, effective_date: date) -> tuple[PublicPayee, ...]:
        """The public payees in force on ``effective_date``, in their declared order."""
        payees = self._by_date.get(effective_date)
        if payees is None:
            payees = resolve_public_payees(effective_date=effective_date, authority=self._authority)
            self._by_date[effective_date] = payees
        return payees


def recognised_public_payee(
    counterparty: str | None,
    direction: TransactionDirection,
    *,
    effective_date: date,
    payees: DatedPublicPayees,
) -> PublicPayee | None:
    """The first public payee ``counterparty`` names for a movement flowing in ``direction``; else ``None``."""
    if counterparty is None:
        return None
    return next(
        (payee for payee in payees.on(effective_date) if payee.direction is direction and payee.named_by(counterparty)),
        None,
    )


__all__ = ["DatedPublicPayees", "PublicPayee", "payee_words", "recognised_public_payee", "resolve_public_payees"]
