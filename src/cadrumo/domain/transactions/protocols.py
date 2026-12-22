"""Domain-level repository Protocol for the transaction catalogue.

Application-layer code that persists or loads the :class:`TransactionCatalogue`
depends on :class:`TransactionCatalogueRepositoryProtocol`, not on the concrete
adapter-backed :class:`TransactionCatalogueRepository`. This keeps the domain
layer free of adapter imports while still providing a typed port surface.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Protocol, runtime_checkable

from ..calculations.registry.authority import PinnedAuthorityOperation
from .date_partition import LedgerDatePartition
from .delegated_reads import KeyedTransactionReads
from .models import TransactionCatalogue


@runtime_checkable
class TransactionCatalogueRepositoryProtocol(KeyedTransactionReads, Protocol):
    """Narrow domain-facing repository contract for the transaction catalogue.

    Every read names the rows it concerns: a set of ids, a date window, a
    keyed fact or one page of a walk. No read returns the whole ledger, so
    the cost of an operation follows the rows it concerns and never the rows
    the profile holds. The concrete secure-object-backed implementation is
    :class:`TransactionCatalogueRepository`.
    """

    @property
    def bucket_id(self) -> str:
        """Return the profile bucket id this repository is bound to."""
        ...

    def exists(self, *, operation: PinnedAuthorityOperation) -> bool:
        """Return whether this bucket's transaction catalogue has been persisted."""
        ...

    def load_for_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return the persisted catalogue filtered to ``[start, end]`` inclusive.

        Implementations MAY use a non-sensitive routing index to select
        candidate rows before decrypting, but MUST always return exactly the
        stored rows whose filing date lies in the window.

        Args:
            start: Inclusive lower bound of the filing-date window.
            end: Inclusive upper bound of the filing-date window.
            operation: The pinned authority operation the caller holds.
        """
        ...

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        """Return only the encrypted rows addressed by ``transaction_ids``.

        Missing identifiers are omitted, while every returned row still
        passes schema and addressed-row identity validation.
        """
        ...

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Split the persisted catalogue into an in-window half and an out-of-window remainder.

        Implementations MAY use a non-sensitive routing index to decide the
        split without decrypting the out-of-window half, but MUST always
        return every stored row whose eligible date span overlaps the window
        as the in-window half. They MUST also represent every remaining
        catalogue transaction (regardless of any other field) either as
        row-level out-of-window index entries during migration or as the compact
        count/date-span summary -- never silently omit one from either half.
        Summary payloads must carry only
        plaintext date-index facts, never decrypted transaction fields.

        Args:
            start: Inclusive lower bound of the filing-date window.
            end: Inclusive upper bound of the filing-date window.
            operation: The pinned authority operation the caller holds.
        """
        ...

    def save(self, catalogue: TransactionCatalogue, *, operation: PinnedAuthorityOperation) -> None:
        """Persist ``catalogue`` in the encrypted database object store.

        Args:
            catalogue: The :class:`TransactionCatalogue` to persist.
            operation: The pinned authority operation the caller holds.
        """
        ...


__all__ = ["TransactionCatalogueRepositoryProtocol"]
