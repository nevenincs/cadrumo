"""Domain-level repository Protocol for the bucket-event-history catalogue.

Application-layer code that persists or loads bucket event catalogues
depends on :class:`BucketEventHistoryRepositoryProtocol`, not on the concrete
secure-object-backed :class:`BucketEventHistoryRepository`. This keeps callers
typed against the narrow port while the concrete repository owns the adapter
integration.

:class:`BucketEventHistoryRepositoryProtocol` abstracts ``exists`` / ``load`` /
``save`` operations over :class:`BucketEventHistoryCatalogue`, allowing
services to emit :class:`BucketEvent` history without importing the concrete
:class:`BucketEventHistoryRepository`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ...core.secure_object_write import SecureObjectWrite
from .event import BucketEvent, BucketEventHistoryCatalogue


@runtime_checkable
class BucketEventHistoryRepositoryProtocol(Protocol):
    """Narrow domain-facing repository contract for the bucket-event-history catalogue.

    Any object that provides ``exists``, ``load``, and ``save`` over a
    per-bucket :class:`BucketEventHistoryCatalogue` satisfies this protocol. The
    production implementation is :class:`BucketEventHistoryRepository`.
    """

    def exists(self) -> bool:
        """Return whether an event-history catalogue has been persisted."""
        ...

    def load(self) -> BucketEventHistoryCatalogue:
        """Return the persisted catalogue or an empty catalogue if absent.

        Returns:
            The :class:`BucketEventHistoryCatalogue` loaded from storage.
        """
        ...

    def save(self, catalogue: BucketEventHistoryCatalogue) -> None:
        """Persist ``catalogue`` in the encrypted database object store.

        Args:
            catalogue: The :class:`BucketEventHistoryCatalogue` to persist.
        """
        ...

    def to_secure_object_write(
        self,
        catalogue: BucketEventHistoryCatalogue,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        """Return the :class:`SecureObjectWrite` for ``catalogue`` without committing it.

        The port a caller uses to commit an event in the same unit of work as the
        state change it records: pair it with
        :func:`~domain.buckets.event_repository.build_bucket_event` and
        :func:`~domain.buckets.event_repository.append_bucket_event`, then pass the returned write
        to the owning catalogue repository's ``save_with_secure_object_writes``.
        """
        ...


@runtime_checkable
class BucketEventAppendRepositoryProtocol(Protocol):
    """Capability of a history repository that stores an append as an object of its own.

    Such an append reads and rewrites nothing recorded, so its cost does not
    grow with the history and no earlier event can be discarded by it.
    """

    def append_write(self, events: tuple[BucketEvent, ...]) -> SecureObjectWrite:
        """Return the write storing ``events``, for the caller's own atomic commit."""
        ...

    def append_events(self, events: tuple[BucketEvent, ...]) -> None:
        """Store ``events`` as one committed unit."""
        ...


@dataclass(frozen=True, slots=True)
class BucketEventPage:
    """One page of the events some keyed lookups find, newest recorded first.

    ``next_before`` is the position to ask for the page after this one, and
    ``None`` after the last. A position is the store's own; a caller hands it
    back unchanged.
    """

    events: tuple[BucketEvent, ...]
    next_before: int | None


@runtime_checkable
class BucketEventKeyedReaderProtocol(Protocol):
    """Capability of a history repository that pages the events of named objects without reading the rest."""

    def page_events(
        self,
        *,
        object_ids: Collection[str],
        named_transaction_ids: Collection[str],
        keep: Callable[[BucketEvent], bool],
        before: int | None,
        limit: int,
    ) -> BucketEventPage:
        """Return at most ``limit`` kept events anchored on ``object_ids`` or naming ``named_transaction_ids``.

        Events are served newest recorded first, each once, before position
        ``before`` or from the newest when it is ``None``.
        """
        ...


__all__ = [
    "BucketEventAppendRepositoryProtocol",
    "BucketEventHistoryRepositoryProtocol",
    "BucketEventKeyedReaderProtocol",
    "BucketEventPage",
]
