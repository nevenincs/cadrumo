"""Concrete persistence bindings for the ledger evidence application ports.

Core types:
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Final, override

from ....application.ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceDocument
from ....application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from ....application.ledger.evidence_ports import (
    EvidenceAttachmentIngestRequest,
    ProfileBoundEvidenceAttachmentIngestorProtocol,
    RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol,
)
from ....application.ledger.preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict
from ....core.hashing import sha256_hex
from ....core.identity.digest import ContentDigest
from ....core.secure_object_write import SecureObjectRoute, SecureObjectWrite
from ....domain.attachments.enums import AttachmentKind, AttachmentSource
from ....domain.attachments.service import (
    AttachmentBytesContent,
    AttachmentFileContent,
    AttachmentIngestionRequest,
    add_attachment,
)
from ..storage.attachment import AttachmentStore
from ..storage.secure_object_namespaces import LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE
from .keyed_rows import KeyedRowLayout, KeyedRowStore, keyed_row_namespace_object_key

if TYPE_CHECKING:
    from ..storage.sql.secure_objects import SecureObjectRepository

_EVIDENCE_LAYOUT: Final = KeyedRowLayout(
    definition=LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE,
    store="evidence",
    row_type=PurchaseInvoiceEvidence,
    prefix="evidence",
    id_field="evidence_id",
    row_bucket=lambda row: row.bucket_id,
    routes=lambda row: (SecureObjectRoute(lookup_key=_source_route(row.source_sha256), value=row.evidence_id),),
    legacy_type=PurchaseInvoiceEvidenceDocument,
    legacy_field="records",
)


def _source_route(source_sha256: str) -> str:
    """Return the lookup text the records of one source document are found by."""
    return f"evidence-source:{source_sha256}"


def evidence_namespace_object_key(payload: bytes, bucket_id: str) -> str:
    """Return the key a decrypted object of the evidence namespace is stored under."""
    return keyed_row_namespace_object_key(payload, bucket_id, layout=_EVIDENCE_LAYOUT)


class LedgerEvidenceRepositoryAdapter(RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol):
    """One encrypted row per evidence record, newest first by the row's storage id.

    Every mutation rewrites the store's head guarded on the revision its
    caller read, so mutations of one profile are serialised, while a read of
    one record, a batch or one page reads only those rows. A store written
    before records had their own rows is refused until
    :meth:`adopt_stored_layout` turns its document into rows, once, when the
    profile is opened.
    """

    def __init__(
        self, *, objects: SecureObjectRepository, mutation_writer: Callable[[Callable[[], None]], None] | None = None
    ) -> None:
        """Bind the encrypted purchase-evidence object repository."""
        self._objects = objects
        self._mutation_writer = mutation_writer
        self._stores: dict[str, KeyedRowStore[PurchaseInvoiceEvidence]] = {}

    @property
    def secure_object_repository(self) -> SecureObjectRepository:
        """Return the secure-object backend shared with sibling profile repositories."""
        return self._objects

    def _rows(self, bucket_id: str) -> KeyedRowStore[PurchaseInvoiceEvidence]:
        store = self._stores.get(bucket_id)
        if store is None:
            store = KeyedRowStore(
                objects=self._objects,
                layout=_EVIDENCE_LAYOUT,
                bucket_id=bucket_id,
                mutation_writer=self._mutation_writer,
            )
            self._stores[bucket_id] = store
        return store

    @override
    def page(
        self, *, bucket_id: str, before_row_id: int | None, limit: int
    ) -> tuple[tuple[int, PurchaseInvoiceEvidence], ...]:
        """Return at most ``limit`` records stored before ``before_row_id``, newest first, with their row ids."""
        return self._rows(bucket_id).page(before_row_id=before_row_id, limit=limit)

    @override
    def load(self, *, bucket_id: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return every record of the bucket, oldest first."""
        return self._rows(bucket_id).load_all()

    @override
    def get(self, *, bucket_id: str, evidence_id: str) -> PurchaseInvoiceEvidence | None:
        """Return the record with ``evidence_id``, read by its key, or ``None``."""
        return self._rows(bucket_id).get(evidence_id)

    def get_many(self, *, bucket_id: str, evidence_ids: Collection[str]) -> Mapping[str, PurchaseInvoiceEvidence]:
        """Return the stored records among ``evidence_ids`` by key, one read per batch; absent ids are left out."""
        return self._rows(bucket_id).get_many(evidence_ids)

    def keeping_documents(self, *, bucket_id: str, digests: Collection[str]) -> Mapping[str, PurchaseInvoiceEvidence]:
        """Return, for each of ``digests`` some record keeps the bytes of, the oldest such record.

        Every digest is found by its keyed lookup, in one read per batch, and
        the records it finds are read by key in one read per batch.
        """
        rows = self._rows(bucket_id)
        wanted = tuple(dict.fromkeys(digests))
        routed = rows.routed(tuple(_source_route(digest) for digest in wanted))
        records = rows.get_many({evidence_id for found in routed.values() for evidence_id in found})
        kept: dict[str, PurchaseInvoiceEvidence] = {}
        for digest in wanted:
            holders = [
                records[evidence_id] for evidence_id in routed.get(_source_route(digest), ()) if evidence_id in records
            ]
            if holders:
                kept[digest] = min(holders, key=lambda record: (record.created_at, record.evidence_id))
        return kept

    @override
    def holding_source(self, *, bucket_id: str, source_sha256: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return the records of one source document, found by its keyed lookup."""
        rows = self._rows(bucket_id)
        found = rows.get_many(rows.routed((_source_route(source_sha256),))[_source_route(source_sha256)])
        return tuple(found.values())

    @override
    def row_count(self, *, bucket_id: str) -> int:
        """Return how many records the bucket holds, as the store's head counts them."""
        return self._rows(bucket_id).row_count()

    @override
    def mutation_revision(self, *, bucket_id: str) -> str:
        """Return the head's revision, which the next mutation is guarded on."""
        return self._rows(bucket_id).mutation_revision()

    @override
    def commit_if_revision(
        self,
        *,
        bucket_id: str,
        inserted: Sequence[PurchaseInvoiceEvidence] = (),
        replaced: Sequence[PurchaseInvoiceEvidence] = (),
        removed: Sequence[str] = (),
        expected_revision_id: str,
        extra_writes: tuple[SecureObjectWrite, ...],
    ) -> None:
        """Commit row changes and sibling writes iff the head is still at ``expected_revision_id``."""
        self._rows(bucket_id).commit_if_revision(
            inserted=inserted,
            replaced=replaced,
            removed=removed,
            expected_revision_id=expected_revision_id,
            extra_writes=extra_writes,
        )

    def adopt_stored_layout(self, *, bucket_id: str) -> None:
        """Turn a stored one-document catalogue into one row per record, once; see :class:`KeyedRowStore`."""
        self._rows(bucket_id).adopt_stored_layout()


class LedgerEvidenceAttachmentIngestor(ProfileBoundEvidenceAttachmentIngestorProtocol):
    """Translate application ingestion facts into attachment-service inputs."""

    def __init__(self, *, store: AttachmentStore) -> None:
        """Bind the attachment store used for evidence ingestion."""
        self._store = store

    @property
    @override
    def secure_object_repository(self) -> SecureObjectRepository | None:
        """Expose the store's injected backend so workers can verify profile custody."""
        return self._store.objects

    @override
    def ingest(self, request: EvidenceAttachmentIngestRequest) -> ContentDigest:
        """Ingest one evidence file and return its content digest."""
        if request.media_kind == "pdf":
            kind = AttachmentKind.INVOICE_PDF
        elif request.media_kind == "image":
            kind = AttachmentKind.RECEIPT_IMAGE
        else:
            raise ValueError(f"unsupported evidence media kind: {request.media_kind!r}")
        content: AttachmentBytesContent | AttachmentFileContent
        inline = request.source_bytes is not None
        if not inline and request.expected_content_digest is None:
            content = AttachmentFileContent(path=request.source_path)
        else:
            data = request.source_path.read_bytes() if request.source_bytes is None else request.source_bytes
            if request.expected_content_digest is not None and sha256_hex(data) != request.expected_content_digest:
                raise PurchaseInvoiceEvidenceInputError(
                    translated_message="errors.refused.refused_ledger_evidence_input",
                    precondition_verdict=ledger_no_recovery_verdict(
                        LedgerPreconditionCondition.EVIDENCE_DOCUMENT_BYTES_AVAILABLE,
                        facts={"source_content_matches_planned_digest": False},
                    ),
                )
            content = AttachmentBytesContent(data=data)
        attachment = add_attachment(
            self._store,
            content=content,
            request=AttachmentIngestionRequest(
                kind=kind,
                source=AttachmentSource.INLINE if inline else AttachmentSource.LOCAL_FILE,
                source_reference=str(request.source_path),
                mime_type=request.mime_type,
                captured_at=request.captured_at,
                bucket_id=request.bucket_id,
                captured_by=request.actor,
                source_command="aeat app ledger evidence add-stream" if inline else "aeat app ledger evidence add",
            ),
        )
        return attachment.attachment_id


__all__ = [
    "LedgerEvidenceAttachmentIngestor",
    "LedgerEvidenceRepositoryAdapter",
    "evidence_namespace_object_key",
]
