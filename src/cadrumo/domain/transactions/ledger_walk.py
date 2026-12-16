"""The walk over every stored transaction, for the explicit operations that concern all of them.

A period, a page or a set of ids is read through the bounded reads of the
transaction reader; no other operation reads or writes the whole ledger. The
walk has exactly two callers, the operations whose subject is the whole
ledger because the operator asks for all of it:

- the ledger reset (``application.ledger.actions_lifecycle``), which removes
  every row and releases what each one holds, so no row may be left out;
- the portable export of the whole profile (``application.user_profile.bundle``),
  which carries every row out of the profile.

Both read the ledger a page at a time. The export streams the pages; the
reset gathers them into one catalogue, because the events it records are
derived from every row together.

It works with :class:`Transaction`, :class:`TransactionCatalogue`.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Final, Protocol

from ..calculations.registry.authority import PinnedAuthorityOperation
from .loaded_catalogue import catalogue_from_loaded_transactions
from .models import Transaction, TransactionCatalogue

__all__ = ["LEDGER_WALK_PAGE_SIZE", "FiledPagesReader", "every_transaction", "walk_transactions"]

LEDGER_WALK_PAGE_SIZE: Final = 512
"""Rows decrypted per page of a walk: enough to keep the page reads few, small enough to bound what one page holds."""


class FiledPagesReader(Protocol):
    """The paged read a walk is made of."""

    def iter_filed_pages(
        self,
        *,
        page_size: int,
        start: date = date.min,
        end: date = date.max,
        descending: bool = False,
        fully_validated: bool = False,
        operation: PinnedAuthorityOperation,
    ) -> Iterator[tuple[Transaction, ...]]:
        """Yield the transactions filed in ``[start, end]`` in filing-date then id order, ``page_size`` at a time."""
        ...


def walk_transactions(
    reader: FiledPagesReader, *, operation: PinnedAuthorityOperation, fully_validated: bool = False
) -> Iterator[Transaction]:
    """Yield every stored transaction in filing-date then id order, holding one page at a time."""
    for page in reader.iter_filed_pages(
        page_size=LEDGER_WALK_PAGE_SIZE, fully_validated=fully_validated, operation=operation
    ):
        yield from page


def every_transaction(
    reader: FiledPagesReader, *, operation: PinnedAuthorityOperation, fully_validated: bool = False
) -> TransactionCatalogue:
    """Walk the ledger into one catalogue, for a question whose answer needs every row at once.

    Its cost is the size of the ledger. Only a question no date, id or keyed
    fact can narrow asks it.
    """
    return catalogue_from_loaded_transactions(
        walk_transactions(reader, operation=operation, fully_validated=fully_validated)
    )
