"""Encrypted persistence adapter for ledger confirmation records, one row per confirmation."""

from __future__ import annotations

from collections.abc import Collection
from typing import Final, override

from ....application.ledger.confirmation_record import ConfirmationRecordDocument, InvoiceConfirmationRecord
from ....application.ledger.confirmation_record_repository import ConfirmationRecordRepositoryProtocol
from ....core.config import Settings
from ....core.secure_object_write import SecureObjectRoute
from ..storage.errors import SecureObjectRevisionConflictError
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.secure_object_namespaces import LEDGER_CONFIRMATION_RECORD_NAMESPACE
from .keyed_rows import KeyedRowLayout, KeyedRowStore, keyed_row_namespace_object_key

__all__ = ["ConfirmationRecordRepository", "confirmation_record_namespace_object_key"]


def _confirmed_route(evidence_reference: str) -> str:
    """Return the lookup text the records confirming one evidence reference are found by."""
    return f"confirmed:{evidence_reference}"


def _invoice_route(invoice_id: str) -> str:
    """Return the lookup text the records confirming into one invoice are found by."""
    return f"confirmation-invoice:{invoice_id}"


_CONFIRMATION_LAYOUT: Final = KeyedRowLayout(
    definition=LEDGER_CONFIRMATION_RECORD_NAMESPACE,
    store="confirmation_records",
    row_type=InvoiceConfirmationRecord,
    prefix="confirmation",
    id_field="confirmation_id",
    row_bucket=lambda row: row.bucket_id,
    routes=lambda row: (
        SecureObjectRoute(lookup_key=_confirmed_route(row.evidence_reference), value=row.confirmation_id),
        SecureObjectRoute(lookup_key=_invoice_route(row.invoice_id), value=row.confirmation_id),
    ),
    legacy_type=ConfirmationRecordDocument,
    legacy_field="records",
)
#: How many times an insert is retried when another confirmation of the profile lands between its read and its
#: commit; each retry rereads, so a record another writer stored under the same id is returned instead.
_INSERT_ATTEMPTS: Final = 3


def confirmation_record_namespace_object_key(payload: bytes, bucket_id: str) -> str:
    """Return the key a decrypted object of the confirmation namespace is stored under."""
    return keyed_row_namespace_object_key(payload, bucket_id, layout=_CONFIRMATION_LAYOUT)


class ConfirmationRecordRepository(ConfirmationRecordRepositoryProtocol):
    """Store one bucket's confirmation provenance, one encrypted row per confirmation."""

    def __init__(self, *, bucket_id: str, settings: Settings | None) -> None:
        """Bind the repository to ``bucket_id`` through the storage runtime."""
        self._rows = KeyedRowStore(
            objects=secure_object_repository_for_bucket(bucket_id, settings),
            layout=_CONFIRMATION_LAYOUT,
            bucket_id=bucket_id,
        )

    @override
    def get(self, confirmation_id: str) -> InvoiceConfirmationRecord | None:
        """Return the record with ``confirmation_id``, read by its key, or ``None``."""
        return self._rows.get(confirmation_id)

    @override
    def insert(self, record: InvoiceConfirmationRecord) -> InvoiceConfirmationRecord:
        """Store ``record`` unless one is stored under its id, and return the stored one."""
        conflicts = 0
        while True:
            existing = self._rows.get(record.confirmation_id)
            if existing is not None:
                return existing
            try:
                self._rows.commit_if_revision(inserted=(record,), expected_revision_id=self._rows.mutation_revision())
            except SecureObjectRevisionConflictError:
                conflicts += 1
                if conflicts == _INSERT_ATTEMPTS:
                    raise
            else:
                return record

    @override
    def confirmed_references(self, evidence_references: Collection[str]) -> frozenset[str]:
        """Return the references among ``evidence_references`` a record confirms, one keyed read per batch."""
        wanted = tuple(dict.fromkeys(evidence_references))
        found = self._rows.routed(tuple(_confirmed_route(reference) for reference in wanted))
        return frozenset(reference for reference in wanted if found.get(_confirmed_route(reference), ()))

    @override
    def for_invoice(self, invoice_id: str) -> tuple[InvoiceConfirmationRecord, ...]:
        """Return the records that confirmed a document into ``invoice_id``, found by its keyed lookup."""
        route = _invoice_route(invoice_id)
        found = self._rows.get_many(self._rows.routed((route,)).get(route, ()))
        return tuple(found[confirmation_id] for confirmation_id in sorted(found))

    def adopt_stored_layout(self) -> None:
        """Turn a stored one-document record store into one row per record, once; see :class:`KeyedRowStore`."""
        self._rows.adopt_stored_layout()
