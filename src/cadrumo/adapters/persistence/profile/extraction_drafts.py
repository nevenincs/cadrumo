"""Encrypted persistence adapter for pending ledger extraction drafts, one row per evidence reference."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Final, override

from ....application.ledger.extraction_draft_repository import ExtractionDraftRepositoryProtocol
from ....application.ledger.extraction_draft_store import ExtractionDraftDocument, StoredExtractionDraft
from ....core.config import Settings
from ..storage.errors import SecureObjectRevisionConflictError
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.secure_object_namespaces import LEDGER_EXTRACTION_DRAFT_NAMESPACE
from .keyed_rows import KeyedRowLayout, KeyedRowStore, keyed_row_namespace_object_key

__all__ = ["ExtractionDraftRepository", "extraction_draft_namespace_object_key"]

_DRAFT_LAYOUT: Final = KeyedRowLayout(
    definition=LEDGER_EXTRACTION_DRAFT_NAMESPACE,
    store="extraction_drafts",
    row_type=StoredExtractionDraft,
    prefix="draft",
    id_field="evidence_reference",
    row_bucket=lambda _row: None,
    routes=lambda _row: (),
    legacy_type=ExtractionDraftDocument,
    legacy_field="drafts",
)
#: How many times a draft write is retried when another write of the profile's drafts lands between its read and
#: its commit; each retry rereads, so the draft replaces whatever was stored by then.
_PUT_ATTEMPTS: Final = 3


def extraction_draft_namespace_object_key(payload: bytes, bucket_id: str) -> str:
    """Return the key a decrypted object of the draft namespace is stored under."""
    return keyed_row_namespace_object_key(payload, bucket_id, layout=_DRAFT_LAYOUT)


class ExtractionDraftRepository(ExtractionDraftRepositoryProtocol):
    """Store one bucket's pending drafts, one encrypted row each, with the counted head."""

    def __init__(
        self,
        *,
        bucket_id: str,
        settings: Settings | None,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """Bind the repository to ``bucket_id`` through the storage runtime."""
        self._rows = KeyedRowStore(
            objects=secure_object_repository_for_bucket(bucket_id, settings),
            layout=_DRAFT_LAYOUT,
            bucket_id=bucket_id,
            mutation_writer=mutation_writer,
        )

    @override
    def get(self, evidence_reference: str) -> StoredExtractionDraft | None:
        """Return the draft read from ``evidence_reference``, read by its key, or ``None``."""
        return self._rows.get(evidence_reference)

    @override
    def get_many(self, evidence_references: Collection[str]) -> Mapping[str, StoredExtractionDraft]:
        """Return the drafts among ``evidence_references`` by key, one read per batch; absent ones are left out."""
        return self._rows.get_many(evidence_references)

    @override
    def page(self, *, before_row_id: int | None, limit: int) -> tuple[tuple[int, StoredExtractionDraft], ...]:
        """Return at most ``limit`` drafts stored before ``before_row_id``, newest first, with their row ids."""
        return self._rows.page(before_row_id=before_row_id, limit=limit)

    @override
    def load_all(self) -> tuple[StoredExtractionDraft, ...]:
        """Return every draft, oldest first, read a bounded batch at a time."""
        return self._rows.load_all()

    @override
    def put(self, draft: StoredExtractionDraft) -> None:
        """Store ``draft``, replacing the one stored for the same evidence reference.

        A draft is keyed by the document it was read from, so a second write
        for one reference is a re-read or a correction and replaces the first.
        """
        for attempt in range(_PUT_ATTEMPTS):
            revision = self._rows.mutation_revision()
            stored = self._rows.get(draft.evidence_reference) is not None
            try:
                self._rows.commit_if_revision(
                    inserted=() if stored else (draft,),
                    replaced=(draft,) if stored else (),
                    expected_revision_id=revision,
                )
            except SecureObjectRevisionConflictError:
                if attempt == _PUT_ATTEMPTS - 1:
                    raise
            else:
                return

    def row_count(self) -> int:
        """Return how many drafts the profile holds, as the store's head counts them."""
        return self._rows.row_count()

    def adopt_stored_layout(self) -> None:
        """Turn a stored one-document draft store into one row per draft, once; see :class:`KeyedRowStore`."""
        self._rows.adopt_stored_layout()
