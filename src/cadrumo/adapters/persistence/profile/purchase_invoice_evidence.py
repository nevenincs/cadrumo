"""Concrete persistence bindings for the ledger evidence application ports.

Core types:
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`,
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, ClassVar, Final, override

from pydantic import BaseModel, Field, NonNegativeInt
from sqlalchemy import select

from ....application.ledger.evidence import PurchaseInvoiceEvidence, PurchaseInvoiceEvidenceDocument
from ....application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from ....application.ledger.evidence_ports import (
    EvidenceAttachmentIngestRequest,
    ProfileBoundEvidenceAttachmentIngestorProtocol,
    RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol,
)
from ....application.ledger.preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict
from ....core.classification.policies import SensitivityClass
from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.i18n.render import tr
from ....core.identity.digest import ContentDigest
from ....core.logging import get_logger
from ....core.models import STRICT_FROZEN_CONFIG
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectRoute, SecureObjectWrite
from ....core.time.clock import now
from ....domain.attachments.enums import AttachmentKind, AttachmentSource
from ....domain.attachments.service import (
    AttachmentBytesContent,
    AttachmentFileContent,
    AttachmentIngestionRequest,
    add_attachment,
)
from ..storage.attachment import AttachmentStore
from ..storage.crypto.encrypted_columns import secure_object_key_digest
from ..storage.envelope.secure_bound_repository import SecureBoundRepository
from ..storage.errors import PersistenceError, SecureObjectRevisionConflictError, SecureObjectRowIdentityError
from ..storage.secure_object_namespaces import LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE
from ..storage.sql.secure_object_records import SecureObjectDeletion
from ..storage.sql.tables import secure_objects_table
from .secure_enveloped_document import decode_enveloped_payload
from .store_upgrade import ProfileStoreNeedsUpgradeError

if TYPE_CHECKING:
    from sqlalchemy import Connection

    from ..storage.sql.secure_object_records import SecureObjectRecord
    from ..storage.sql.secure_objects import SecureObjectRepository

_log = get_logger(__name__)
_DEFINITION: Final = LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE
_NAMESPACE: Final = _DEFINITION.namespace
_VERSION: Final = _DEFINITION.schema_version
_HEAD_KEY: Final = "evidence-head"
#: Rows per page when every record is read, well under SQLite's bound-variable ceiling.
_ROW_CHUNK: Final = 500
_REVISION_CONFLICT: Final = "errors.fail.fail_storage_secure_object_revision_conflict"


class PurchaseInvoiceEvidenceRepository(SecureBoundRepository[PurchaseInvoiceEvidenceDocument]):
    """Encrypted repository for one bucket's evidence catalogue."""

    namespace: ClassVar[str] = LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE.namespace
    sensitivity: ClassVar[SensitivityClass] = LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE.sensitivity
    schema_version: ClassVar[int] = LEDGER_PURCHASE_INVOICE_EVIDENCE_NAMESPACE.schema_version
    payload_type = PurchaseInvoiceEvidenceDocument

    @override
    def extract_identifier(self, payload: PurchaseInvoiceEvidenceDocument) -> str:
        return payload.bucket_id

    def load_revisioned(self, bucket_id: str) -> tuple[PurchaseInvoiceEvidenceDocument | None, str]:
        """Load one evidence document with the exact encrypted-row revision observed."""
        record = self.secure_object_repository.load(
            self.namespace,
            bucket_id,
            expected_class=self.sensitivity,
            max_supported_version=self.schema_version,
        )
        if record is None:
            return None, ABSENT_SECURE_OBJECT_REVISION_ID
        envelope = self._validate_envelope(record.payload, subject=f"{self.namespace}/{bucket_id}")
        payload = envelope.payload
        payload_identifier = self.extract_identifier(payload)
        if payload_identifier != bucket_id:
            identity_error = SecureObjectRowIdentityError(
                self.namespace,
                expected_identifier=bucket_id,
                payload_identifier=payload_identifier,
            )
            translated = self._translate_row_identity_error(identity_error)
            if translated is identity_error:
                raise translated
            raise translated from identity_error
        return payload, record.revision_id


class _EvidenceCatalogueHead(BaseModel):
    """The one object every evidence mutation rewrites, so concurrent mutations meet one revision."""

    model_config = STRICT_FROZEN_CONFIG

    bucket_id: str = Field(min_length=1)
    row_count: NonNegativeInt


def evidence_row_object_key(evidence_id: str) -> str:
    """Return the secure-object key of one evidence record's row."""
    return f"evidence:{evidence_id}"


def _source_route(source_sha256: str) -> str:
    """Return the lookup text the records of one source document are found by."""
    return f"evidence-source:{source_sha256}"


def evidence_namespace_object_key(payload: bytes, bucket_id: str) -> str:
    """Return the key a decrypted object of the evidence namespace is stored under.

    The namespace holds one row per record and the catalogue head, and in a
    store written before records had their own rows, one document holding
    them all under the bucket id.
    """
    envelope = json.loads(payload.decode(UTF_8_ENCODING))
    document = envelope.get("payload") if isinstance(envelope, dict) else None
    if not isinstance(document, dict):
        raise PersistenceError("a stored evidence object carries no document")
    evidence_id = document.get("evidence_id")
    if isinstance(evidence_id, str) and "records" not in document:
        return evidence_row_object_key(evidence_id)
    if "row_count" in document:
        return _HEAD_KEY
    return bucket_id


class LedgerEvidenceRepositoryAdapter(RevisionGuardedPurchaseInvoiceEvidenceRepositoryProtocol):
    """One encrypted row per evidence record, newest first by the row's storage id.

    Every mutation rewrites the catalogue head guarded on the revision its
    caller read, so mutations of one profile are serialised as the
    one-document catalogue serialised them, while a read of one record or one
    page reads only those rows. A store written before records had their own
    rows is refused until :meth:`adopt_stored_layout` turns its document into
    rows, once, when the profile is opened.
    """

    def __init__(
        self, *, objects: SecureObjectRepository, mutation_writer: Callable[[Callable[[], None]], None] | None = None
    ) -> None:
        """Bind the encrypted purchase-evidence object repository."""
        self._repository = PurchaseInvoiceEvidenceRepository(objects=objects)
        self._objects = objects
        self._mutation_writer = mutation_writer
        self._layout_ready = False

    @property
    def secure_object_repository(self) -> SecureObjectRepository:
        """Return the secure-object backend shared with sibling profile repositories."""
        return self._objects

    def _require_row_layout(self, bucket_id: str) -> None:
        """Refuse a store still holding the one-document catalogue; a read never adopts it."""
        if self._layout_ready:
            return
        if self._objects.exists(_NAMESPACE, bucket_id):
            raise ProfileStoreNeedsUpgradeError(store="evidence")
        self._layout_ready = True

    def _decode_row(self, record: SecureObjectRecord, bucket_id: str) -> PurchaseInvoiceEvidence:
        row = decode_enveloped_payload(
            record.payload, definition=_DEFINITION, model_type=PurchaseInvoiceEvidence, object_key="evidence"
        )
        if row.bucket_id != bucket_id or record.object_key != secure_object_key_digest(
            evidence_row_object_key(row.evidence_id)
        ):
            raise PersistenceError("a stored evidence row is filed under another key or profile")
        return row

    def _head(self, bucket_id: str) -> tuple[_EvidenceCatalogueHead, str]:
        record = self._objects.load(
            _NAMESPACE, _HEAD_KEY, expected_class=_DEFINITION.sensitivity, max_supported_version=_VERSION
        )
        if record is None:
            return _EvidenceCatalogueHead(bucket_id=bucket_id, row_count=0), ABSENT_SECURE_OBJECT_REVISION_ID
        head = decode_enveloped_payload(
            record.payload, definition=_DEFINITION, model_type=_EvidenceCatalogueHead, object_key=_HEAD_KEY
        )
        if head.bucket_id != bucket_id:
            raise PersistenceError("the evidence catalogue head belongs to another profile")
        return head, str(record.revision_id)

    @override
    def page(
        self, *, bucket_id: str, before_row_id: int | None, limit: int
    ) -> tuple[tuple[int, PurchaseInvoiceEvidence], ...]:
        """Return at most ``limit`` records stored before ``before_row_id``, newest first, with their row ids."""
        self._require_row_layout(bucket_id)
        head_key = secure_object_key_digest(_HEAD_KEY)
        # The head shares the namespace, so one extra row covers it.
        fetched = self._objects.page_records(
            _NAMESPACE,
            before_row_id=before_row_id,
            limit=limit + 1,
            expected_class=_DEFINITION.sensitivity,
            max_supported_version=_VERSION,
        )
        rows = tuple(
            (row_id, self._decode_row(record, bucket_id)) for row_id, record in fetched if record.object_key != head_key
        )
        return rows[:limit]

    @override
    def load(self, *, bucket_id: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return every record of the bucket, oldest first."""
        rows: list[PurchaseInvoiceEvidence] = []
        before: int | None = None
        while page := self.page(bucket_id=bucket_id, before_row_id=before, limit=_ROW_CHUNK):
            rows.extend(row for _, row in page)
            before = page[-1][0]
        rows.reverse()
        return tuple(rows)

    @override
    def get(self, *, bucket_id: str, evidence_id: str) -> PurchaseInvoiceEvidence | None:
        """Return the record with ``evidence_id``, read by its key, or ``None``."""
        self._require_row_layout(bucket_id)
        record = self._objects.load(
            _NAMESPACE,
            evidence_row_object_key(evidence_id),
            expected_class=_DEFINITION.sensitivity,
            max_supported_version=_VERSION,
        )
        return None if record is None else self._decode_row(record, bucket_id)

    @override
    def holding_source(self, *, bucket_id: str, source_sha256: str) -> tuple[PurchaseInvoiceEvidence, ...]:
        """Return the records of one source document, found by its keyed lookup."""
        self._require_row_layout(bucket_id)
        rows: list[PurchaseInvoiceEvidence] = []
        for evidence_id in self._objects.routed_values(_NAMESPACE, _source_route(source_sha256)):
            row = self.get(bucket_id=bucket_id, evidence_id=evidence_id)
            if row is not None:
                rows.append(row)
        return tuple(rows)

    @override
    def row_count(self, *, bucket_id: str) -> int:
        """Return how many records the bucket holds, as the catalogue head counts them."""
        self._require_row_layout(bucket_id)
        return self._head(bucket_id)[0].row_count

    @override
    def mutation_revision(self, *, bucket_id: str) -> str:
        """Return the catalogue head's revision, which the next mutation is guarded on."""
        self._require_row_layout(bucket_id)
        return self._head(bucket_id)[1]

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
        """Commit row changes and sibling writes iff the head is still at ``expected_revision_id``.

        A new row must be absent, so a record is never written twice under
        one id; the head carries the changed row count.
        """
        self._require_row_layout(bucket_id)
        if any(row.bucket_id != bucket_id for row in (*inserted, *replaced)):
            raise PersistenceError("an evidence row belongs to another profile")
        head, revision = self._head(bucket_id)
        if revision != expected_revision_id:
            raise SecureObjectRevisionConflictError(
                tr(_REVISION_CONFLICT),
                context={
                    "namespace": _NAMESPACE,
                    "expected_revision_id": expected_revision_id,
                    "current_revision_id": revision,
                    "reason": "the evidence catalogue changed since it was read",
                },
                translated_message=_REVISION_CONFLICT,
            )
        count = head.row_count + len(inserted) - len(removed)
        writes = (
            *(_row_write(row, expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID) for row in inserted),
            *(_row_write(row, expected_revision_id=None) for row in replaced),
            _head_write(bucket_id, count, expected_revision_id=expected_revision_id),
            *extra_writes,
        )
        deletions = tuple(_row_deletion(evidence_id) for evidence_id in removed)

        def write() -> None:
            self._objects.apply_batch(writes, deletions)

        if self._mutation_writer is None:
            write()
        else:
            self._mutation_writer(write)

    def adopt_stored_layout(self, *, bucket_id: str) -> None:
        """Turn a stored one-document catalogue into one row per record, once, in one transaction.

        The document is removed in the transaction that writes its records as
        rows and the head, guarded on the revision it was read at, and the
        transaction commits only when the namespace holds exactly a row for
        each record: the same count and the same digest of their sorted keys.
        A store already adopted costs one probe.
        """
        document, revision = self._repository.load_revisioned(bucket_id)
        if document is None:
            self._layout_ready = True
            return
        records = tuple(document.records)
        keys = sorted(secure_object_key_digest(evidence_row_object_key(row.evidence_id)) for row in records)
        if len(set(keys)) != len(keys):
            raise PersistenceError("the stored evidence document repeats a record")
        expected_digest = sha256_hex(b"".join(keys))
        writes = (
            *(_row_write(row, expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID) for row in records),
            _head_write(bucket_id, len(records), expected_revision_id=ABSENT_SECURE_OBJECT_REVISION_ID),
        )
        deletion = SecureObjectDeletion(
            namespace=_NAMESPACE, hashed_object_key=secure_object_key_digest(bucket_id), expected_revision_id=revision
        )

        def verify(session: Connection) -> None:
            head_key = secure_object_key_digest(_HEAD_KEY)
            stored = sorted(
                bytes(key)
                for (key,) in session.execute(
                    select(secure_objects_table.c.object_key).where(secure_objects_table.c.namespace == _NAMESPACE)
                )
                if bytes(key) != head_key
            )
            if len(stored) != len(keys) or sha256_hex(b"".join(stored)) != expected_digest:
                raise PersistenceError("the evidence rows do not name exactly the stored records")

        self._objects.apply_batch(writes, (deletion,), update_routing=verify)
        self._layout_ready = True
        _log.info("stored evidence given rows entries=%d membership_sha256=%s", len(records), expected_digest)


def _row_write(row: PurchaseInvoiceEvidence, *, expected_revision_id: str | None) -> SecureObjectWrite:
    """Return the encrypted-row write of one record, with the lookup its source document finds it by."""
    return _enveloped_write(
        evidence_row_object_key(row.evidence_id),
        row,
        expected_revision_id=expected_revision_id,
        routes=(SecureObjectRoute(lookup_key=_source_route(row.source_sha256), value=row.evidence_id),),
    )


def _head_write(bucket_id: str, row_count: int, *, expected_revision_id: str) -> SecureObjectWrite:
    return _enveloped_write(
        _HEAD_KEY,
        _EvidenceCatalogueHead(bucket_id=bucket_id, row_count=row_count),
        expected_revision_id=expected_revision_id,
        routes=None,
    )


def _enveloped_write(
    object_key: str,
    payload: BaseModel,
    *,
    expected_revision_id: str | None,
    routes: tuple[SecureObjectRoute, ...] | None,
) -> SecureObjectWrite:
    from ..storage.envelope.contract import Envelope

    envelope = Envelope.for_payload_type(type(payload))(
        schema_version=_VERSION, written_at=now(), classification=_DEFINITION.sensitivity, payload=payload
    )
    return SecureObjectWrite(
        namespace=_NAMESPACE,
        object_key=object_key,
        classification=_DEFINITION.sensitivity,
        schema_version=_VERSION,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
        expected_revision_id=expected_revision_id,
        routes=routes,
    )


def _row_deletion(evidence_id: str) -> SecureObjectDeletion:
    return SecureObjectDeletion(
        namespace=_NAMESPACE,
        hashed_object_key=secure_object_key_digest(evidence_row_object_key(evidence_id)),
        expected_revision_id=None,
    )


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
    "PurchaseInvoiceEvidenceRepository",
    "evidence_namespace_object_key",
    "evidence_row_object_key",
]
