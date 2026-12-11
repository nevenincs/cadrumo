"""The composed persistence port for pending extraction-draft policy."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Protocol

from ...core.errors.hierarchy import InternalInvariantError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from ...core.config import Settings
    from .extraction_draft_store import StoredExtractionDraft

__all__ = [
    "ExtractionDraftRepositoryFactory",
    "ExtractionDraftRepositoryProtocol",
    "bind_extraction_draft_repository_factory",
    "extraction_draft_repository",
]


class ExtractionDraftRepositoryProtocol(Protocol):
    """One profile's pending extraction drafts, one stored row per evidence reference."""

    def get(self, evidence_reference: str) -> StoredExtractionDraft | None:
        """Return the draft read from ``evidence_reference``, read by its key, or ``None``."""
        ...

    def get_many(self, evidence_references: Collection[str]) -> Mapping[str, StoredExtractionDraft]:
        """Return the drafts among ``evidence_references`` by key, one read per batch; absent ones are left out."""
        ...

    def page(self, *, before_row_id: int | None, limit: int) -> tuple[tuple[int, StoredExtractionDraft], ...]:
        """Return at most ``limit`` drafts stored before ``before_row_id``, newest first, with their row ids."""
        ...

    def load_all(self) -> tuple[StoredExtractionDraft, ...]:
        """Return every draft, oldest first, read a bounded batch at a time."""
        ...

    def put(self, draft: StoredExtractionDraft) -> None:
        """Store ``draft``, replacing the one stored for the same evidence reference."""
        ...


class ExtractionDraftRepositoryFactory(Protocol):
    """Construct a repository port for one bucket and storage configuration."""

    def __call__(self, *, bucket_id: str, settings: Settings) -> ExtractionDraftRepositoryProtocol:
        """Return the encrypted repository for ``bucket_id``."""
        ...


_BOUND_EXTRACTION_DRAFT_REPOSITORY_FACTORY: ContextVar[ExtractionDraftRepositoryFactory] = ContextVar(
    "cadrumo_extraction_draft_repository_factory"
)


@contextmanager
def bind_extraction_draft_repository_factory(
    factory: ExtractionDraftRepositoryFactory,
) -> Generator[ExtractionDraftRepositoryFactory]:
    """Bind one outward-composed repository factory for the host context."""
    token = _BOUND_EXTRACTION_DRAFT_REPOSITORY_FACTORY.set(factory)
    try:
        yield factory
    finally:
        _BOUND_EXTRACTION_DRAFT_REPOSITORY_FACTORY.reset(token)


def extraction_draft_repository(bucket_id: str, settings: Settings) -> ExtractionDraftRepositoryProtocol:
    """Resolve the composed repository for one bucket and storage configuration."""
    try:
        factory = _BOUND_EXTRACTION_DRAFT_REPOSITORY_FACTORY.get()
    except LookupError as error:
        raise InternalInvariantError("extraction-draft persistence has not been composed") from error
    return factory(bucket_id=bucket_id, settings=settings)
