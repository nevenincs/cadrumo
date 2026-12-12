"""Keyed and paged reads of an evidence repository double, derived from its ``load``.

A unit test's repository double states only the records it holds; these reads
answer from them as the row store answers, so a double implements the whole
read protocol without restating it.
"""

from __future__ import annotations

from ..evidence import PurchaseInvoiceEvidence


class EvidenceRowReads:
    """The repository protocol's keyed and paged reads over the double's ``load``."""

    def load(self, *, bucket_id: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        raise NotImplementedError

    def page(
        self, *, bucket_id: str, before_row_id: int | None, limit: int
    ) -> tuple[tuple[int, PurchaseInvoiceEvidence], ...]:
        rows = [(index + 1, row) for index, row in enumerate(self.load(bucket_id=bucket_id))]
        newest_first = [pair for pair in reversed(rows) if before_row_id is None or pair[0] < before_row_id]
        return tuple(newest_first[:limit])

    def get(self, *, bucket_id: str, evidence_id: str) -> PurchaseInvoiceEvidence | None:
        return next((row for row in self.load(bucket_id=bucket_id) if row.evidence_id == evidence_id), None)

    def holding_source(self, *, bucket_id: str, source_sha256: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        return tuple(row for row in self.load(bucket_id=bucket_id) if row.source_sha256 == source_sha256)

    def row_count(self, *, bucket_id: str) -> int:
        return len(self.load(bucket_id=bucket_id))


__all__ = ["EvidenceRowReads"]
