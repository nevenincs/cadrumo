"""Encrypted SQL-backed content-addressed attachment store implementation.

Concrete adapter-layer implementation of the
:class:`~domain.attachments.protocols.AttachmentStoreProtocol`. The
domain declares the protocol; this module provides the implementation that
reads/writes encrypted attachment blobs and manifests through the
:class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository` persistence
substrate. Blob rows are framed byte payloads governed by
:data:`adapters.persistence.storage.secure_object_namespaces.ATTACHMENT_BLOB_NAMESPACE`; manifest
rows wrap :class:`Attachment` payloads in
:class:`~adapters.persistence.storage.envelope.contract.Envelope` records governed by
:data:`adapters.persistence.storage.secure_object_namespaces.ATTACHMENT_MANIFEST_NAMESPACE`.

Sensitivity rationale: attachment blobs and manifests are content-addressed
byte objects (invoice PDFs, bank statements, supporting documents) that are
FINANCIAL regardless of the modelo that triggered the upload. Attachments are
not modelo-scoped - a single blob may be referenced from multiple modelos and
filing revisions. The ``ModeloDefinition.output_sensitivity`` field governs
model *output* artefacts; attachment storage is an independent content-
addressed substrate and its sensitivity class is irreducibly FINANCIAL.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable, Collection, Iterator, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection, select

from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import HEX_ALPHABET, sha256_hex
from ....core.identity.bucket import BucketId
from ....core.logging import get_logger
from ....core.secure_object_write import (
    ABSENT_SECURE_OBJECT_REVISION_ID,
    SecureObjectRoute,
    SecureObjectWrite,
)
from ....core.time.clock import now
from ....core.type_adapters import STR_KEYED_MAPPING_ADAPTER
from ....domain.attachments.errors import AttachmentNotFoundError, AttachmentPersistenceError, AttachmentValidationError
from ....domain.attachments.models import Attachment, is_link_only_mime_type
from ..profile.store_upgrade import ProfileStoreNeedsUpgradeError
from .crypto.encrypted_columns import HashedLookup, secure_object_key_digest
from .envelope.contract import Envelope
from .errors import SecureObjectRevisionConflictError
from .namespace_registry import secure_object_namespace_logical_path
from .runtime_repository import secure_object_repository_for_active_bucket
from .schema_lineage import inner_envelope_classification_is_expected, inner_envelope_version_is_current
from .secure_object_namespaces import (
    ATTACHMENT_BLOB_NAMESPACE as ATTACHMENT_BLOB_STORAGE_NAMESPACE,
)
from .secure_object_namespaces import (
    ATTACHMENT_MANIFEST_NAMESPACE as ATTACHMENT_MANIFEST_STORAGE_NAMESPACE,
)
from .sql.secure_object_writes import replace_object_routes, replace_routes_of_objects, routed_lookups_held
from .sql.secure_objects import SecureObjectRepository
from .sql.tables import secure_objects_table

_LOGGER = get_logger(__name__)

_ATTACHMENT_BLOB_VERSION = ATTACHMENT_BLOB_STORAGE_NAMESPACE.schema_version
_ATTACHMENT_BLOB_SENSITIVITY = ATTACHMENT_BLOB_STORAGE_NAMESPACE.sensitivity
_ATTACHMENT_MANIFEST_VERSION = ATTACHMENT_MANIFEST_STORAGE_NAMESPACE.schema_version
_ATTACHMENT_MANIFEST_SENSITIVITY = ATTACHMENT_MANIFEST_STORAGE_NAMESPACE.sensitivity
_ATTACHMENT_BLOB_NAMESPACE = ATTACHMENT_BLOB_STORAGE_NAMESPACE.namespace
_ATTACHMENT_MANIFEST_NAMESPACE = ATTACHMENT_MANIFEST_STORAGE_NAMESPACE.namespace
#: Manifests per keyed read, under SQLite's bound-variable ceiling.
_MANIFEST_READ_CHUNK = 500
#: Manifests one routed page reads for an invoice.
_INVOICE_DOCUMENT_PAGE = 64
#: The lookup recording that every stored manifest carries its invoice lookups.
_INVOICE_DOCUMENTS_BUILT_LOOKUP = "attachment-invoice-documents-built"
_ATTACHMENT_ERROR_CONTEXT = {"surface": "attachment_store"}


def _invoice_document_lookup(invoice_id: str) -> str:
    """Return the lookup text the manifests of the documents kept for ``invoice_id`` are found by."""
    return f"attachment-of-invoice:{invoice_id}"


def _invoice_document_routes(attachment: Attachment) -> tuple[SecureObjectRoute, ...]:
    """Return a manifest's keyed lookups, one for each invoice it records.

    The value handed back is the invoice id, never the attachment id: that is
    the content digest, which no plaintext column may carry.
    """
    return tuple(
        SecureObjectRoute(lookup_key=_invoice_document_lookup(invoice_id), value=invoice_id)
        for invoice_id in attachment.linked_invoice_ids
    )


def _mark_invoice_documents_built(session: Connection) -> None:
    replace_object_routes(
        session,
        namespace=_ATTACHMENT_MANIFEST_NAMESPACE,
        object_key_digest=secure_object_key_digest(_INVOICE_DOCUMENTS_BUILT_LOOKUP),
        routes=(SecureObjectRoute(lookup_key=_INVOICE_DOCUMENTS_BUILT_LOOKUP, value="built"),),
    )


def _mark_built_when_first(attachment_id: str) -> Callable[[Connection], None]:
    """Record that every manifest carries its lookups when the one being written is the only one stored."""
    written = secure_object_key_digest(attachment_id)

    def mark(session: Connection) -> None:
        if routed_lookups_held(session, _ATTACHMENT_MANIFEST_NAMESPACE, (_INVOICE_DOCUMENTS_BUILT_LOOKUP,)):
            return
        other = select(secure_objects_table.c.id).where(
            secure_objects_table.c.namespace == _ATTACHMENT_MANIFEST_NAMESPACE,
            secure_objects_table.c.object_key != written,
        )
        if session.execute(other.limit(1)).first() is None:
            _mark_invoice_documents_built(session)

    return mark


def _attachment_validation_error(message: str, *, violation: str) -> AttachmentValidationError:
    return AttachmentValidationError(
        message,
        context={**_ATTACHMENT_ERROR_CONTEXT, "violation": violation},
        translated_message="errors.integrity.integrity_financial_attachments_attachment_validation",
    )


def _attachment_not_found_error(message: str, *, object_kind: str) -> AttachmentNotFoundError:
    return AttachmentNotFoundError(
        message,
        context={**_ATTACHMENT_ERROR_CONTEXT, "object_kind": object_kind},
        translated_message="errors.error.error_financial_attachments_attachment_not_found",
    )


def _attachment_persistence_error(message: str, *, operation: str) -> AttachmentPersistenceError:
    return AttachmentPersistenceError(
        message,
        context={**_ATTACHMENT_ERROR_CONTEXT, "operation": operation},
        translated_message="errors.fail.fail_financial_attachments_attachment_persistence",
    )


def _validate_manifest_envelope(envelope: Envelope[Attachment]) -> None:
    if not inner_envelope_classification_is_expected(envelope.classification, _ATTACHMENT_MANIFEST_SENSITIVITY):
        raise _attachment_validation_error(
            "invalid attachment manifest",
            violation="manifest_classification",
        )
    if not inner_envelope_version_is_current(envelope.schema_version, _ATTACHMENT_MANIFEST_VERSION):
        raise _attachment_validation_error(
            "invalid attachment manifest",
            violation="manifest_schema_version",
        )


def _assert_manifest_bound_to_row(attachment: Attachment, *, row_object_key: bytes) -> None:
    """Refuse a manifest whose identity is not the row key it is filed under.

    The row key is stored as a :class:`HashedLookup` digest, so the natural
    key cannot be read back off the row -- but it can be recomputed from the
    identity the manifest claims and compared. That makes the binding checkable
    from the listing path, which holds no natural key, at the cost of one HMAC
    rather than the blob decryption iteration deliberately avoids.

    Both read surfaces route through here so they cannot diverge again:
    :meth:`AttachmentStore.load_manifest` also compares the claimed identity
    with the natural key it was called with, and this states the same
    invariant against the row itself.
    """
    if not hmac.compare_digest(HashedLookup.compute(attachment.attachment_id), row_object_key):
        raise _attachment_validation_error(
            "manifest key does not match stored attachment_id",
            violation="manifest_key",
        )


def _decode_manifest_envelope(payload: bytes, *, attachment_id: str | None = None) -> Envelope[Attachment]:
    try:
        payload_dict = json.loads(payload.decode(UTF_8_ENCODING))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _attachment_validation_error("invalid attachment manifest", violation="manifest_payload") from exc
    if not isinstance(payload_dict, dict):
        raise _attachment_validation_error("invalid attachment manifest", violation="manifest_payload")
    typed_payload_dict = STR_KEYED_MAPPING_ADAPTER.validate_python(payload_dict)
    raw_manifest_payload = typed_payload_dict.get("payload")
    if not isinstance(raw_manifest_payload, dict):
        raise _attachment_validation_error("invalid attachment manifest", violation="manifest_payload")
    manifest_payload = STR_KEYED_MAPPING_ADAPTER.validate_python(raw_manifest_payload)
    if attachment_id is None:
        manifest_sha256 = manifest_payload.get("sha256")
        if not isinstance(manifest_sha256, str):
            raise _attachment_validation_error("invalid attachment manifest", violation="manifest_payload")
        attachment_id = _require_digest(manifest_sha256, field_name="sha256")
    manifest_payload["attachment_id"] = attachment_id
    # ``STR_KEYED_MAPPING_ADAPTER.validate_python`` returns a fresh dict, so the injected
    # attachment_id above lands on a copy — write it back into the envelope
    # dict actually serialized below.
    typed_payload_dict["payload"] = manifest_payload
    try:
        envelope_json = json.dumps(typed_payload_dict)
        envelope = Envelope[Attachment].model_validate_json(envelope_json)
    except ValidationError as exc:
        raise _attachment_validation_error("invalid attachment manifest", violation="manifest_payload") from exc
    _validate_manifest_envelope(envelope)
    return envelope


# Content-addressed blob payloads are the operator's raw bytes (a PDF, a bank
# statement). The secure-object integrity column ``payload_hash`` is
# ``sha256(plaintext payload)`` (high-entropy and unguessable for the JSON
# envelopes every other namespace stores), but for a bare-content blob the
# plaintext IS the content, so ``payload_hash`` would equal the content digest
# (== the attachment id) and a DB-read attacker holding a copy of a document
# could confirm its presence by computing its sha256. Framing the stored blob
# behind a fixed envelope prefix makes ``payload_hash`` hash the prefixed bytes
# instead, so the bare content digest never lands in a plaintext column. The
# object key stays HMAC-digested and the payload stays encrypted; this only
# removes the residual content-digest oracle.
_ATTACHMENT_BLOB_ENVELOPE_PREFIX = b"\x00aeat-attachment-blob-envelope-v1\x00"


def _wrap_blob_payload(data: bytes | bytearray) -> bytes:
    """Frame raw blob bytes so the stored ``payload_hash`` is not the content digest."""
    return _ATTACHMENT_BLOB_ENVELOPE_PREFIX + data


def unwrap_blob_payload(stored: bytes) -> bytes:
    """Strip the envelope prefix from a stored blob; refuse an un-enveloped payload.

    Every blob is wrapped by :func:`_wrap_blob_payload` at write time, so a
    missing prefix can only mean corruption, never valid data. Refuse it
    rather than returning unframed bytes.
    """
    if not stored.startswith(_ATTACHMENT_BLOB_ENVELOPE_PREFIX):
        raise _attachment_validation_error(
            "attachment blob payload is missing its envelope prefix",
            violation="blob_envelope_prefix",
        )
    return stored[len(_ATTACHMENT_BLOB_ENVELOPE_PREFIX) :]


def _require_digest(value: str, *, field_name: str = "attachment_id") -> str:
    """Reject any digest input that is not a 64-char lowercase hex string."""
    if len(value) != 64 or any(char not in HEX_ALPHABET for char in value):
        raise _attachment_validation_error(
            f"{field_name} must be a 64-character lowercase hex digest",
            violation=f"{field_name}_invalid_digest",
        )
    return value


class AttachmentStore(BaseModel):
    """Encrypted SQL-backed content-addressed attachment store.

    Implements :class:`~domain.attachments.protocols.AttachmentStoreProtocol`
    by storing raw document bytes under their SHA-256 digest in
    :data:`adapters.persistence.storage.secure_object_namespaces.ATTACHMENT_BLOB_NAMESPACE` and
    encrypted :class:`Attachment` manifests in
    :data:`adapters.persistence.storage.secure_object_namespaces.ATTACHMENT_MANIFEST_NAMESPACE`.
    Both namespaces are profile-local FINANCIAL custody surfaces; the
    :class:`~adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
    encrypts the stored rows and HMAC-digests the object keys.
    """

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", arbitrary_types_allowed=True)

    objects: SecureObjectRepository | None = Field(default=None, exclude=True, repr=False)
    bucket_id: BucketId | None = Field(default=None)
    mutation_writer: Callable[[Callable[[], None]], None] | None = Field(default=None, exclude=True, repr=False)

    def _write(self, write: Callable[[], None]) -> None:
        """Admit only the prepared concrete mutation, preserving ordinary callers."""
        if self.mutation_writer is None:
            write()
        else:
            self.mutation_writer(write)

    def _bound_bucket_id(self) -> str | None:
        """Return the profile bucket this store serves, when one is resolvable.

        An explicit ``bucket_id`` wins. Otherwise the store reads the active
        profile pointer, which is the same selection
        :func:`secure_object_repository_for_active_bucket` makes -- so the
        binding cannot disagree with the store the manifests land in. A store
        constructed against an injected secure-object repository with no
        declared bucket has no binding to enforce.
        """
        if self.bucket_id is not None:
            return self.bucket_id
        if self.objects is not None:
            return None
        from ....core.bucket_pointer import resolve_active_bucket_id

        return resolve_active_bucket_id()

    def _assert_manifest_bucket(self, attachment: Attachment, *, boundary: str) -> Attachment:
        """Refuse an evidence manifest that belongs to another profile's bucket.

        Attachment manifests are per-profile FINANCIAL custody records, but the
        store carried no bucket identity of its own, so nothing compared
        :attr:`Attachment.bucket_id` with the store the row was written into. A
        manifest naming bucket B could be written into bucket A and returned by
        A's load and list paths as local evidence.

        A manifest that names no bucket is stamped with the store's own on the
        way in: the bucket is not part of the content address, so recording it
        makes the persisted row self-describing rather than leaving the
        ownership question unanswerable at read time.
        """
        bound = self._bound_bucket_id()
        if bound is None or attachment.bucket_id == bound:
            return attachment
        if attachment.bucket_id is None and boundary == "write":
            return attachment.model_copy(update={"bucket_id": bound})
        raise _attachment_validation_error(
            "attachment manifest belongs to another profile bucket",
            violation="manifest_foreign_bucket",
        )

    def _objects_repo(self) -> SecureObjectRepository:
        return self.objects or secure_object_repository_for_active_bucket()

    @property
    def blobs_dir(self) -> Path:
        """Return the logical marker for the attachment blob namespace."""
        return secure_object_namespace_logical_path(_ATTACHMENT_BLOB_NAMESPACE)

    @property
    def manifests_dir(self) -> Path:
        """Return the logical marker for the attachment manifest namespace."""
        return secure_object_namespace_logical_path(_ATTACHMENT_MANIFEST_NAMESPACE)

    def manifest_path(self, attachment_id: str) -> Path:
        """Return a logical object marker for ``attachment_id``."""
        return self.manifests_dir / _require_digest(attachment_id)

    def put_bytes(self, data: bytes | bytearray) -> str:
        """Write ``data`` under its SHA-256 digest in the blob namespace."""
        digest = sha256_hex(data)
        objects = self._objects_repo()
        if objects.exists(_ATTACHMENT_BLOB_NAMESPACE, digest):
            _LOGGER.debug("reusing existing attachment object")
            return digest
        written_at = now()
        # The secure object API encrypts a framed bytes value synchronously.
        # The frame is local to this write; a caller-owned mutable document
        # can remain in its wipeable buffer until the write finishes.
        payload = _wrap_blob_payload(data)
        self._write(
            lambda: objects.save(
                namespace=_ATTACHMENT_BLOB_NAMESPACE,
                object_key=digest,
                # rationale: blob sensitivity is FINANCIAL regardless of modelo; see module docstring.
                classification=_ATTACHMENT_BLOB_SENSITIVITY,
                schema_version=_ATTACHMENT_BLOB_VERSION,
                written_at=written_at,
                payload=payload,
            )
        )
        _LOGGER.debug("stored attachment object bytes=%d", len(data))
        return digest

    def put_file(self, source: Path) -> tuple[str, int]:
        """Read ``source`` and store it via :meth:`put_bytes`, deduplicating by digest."""
        try:
            data = source.read_bytes()
        except OSError as exc:
            _LOGGER.debug("attachment source read failed error_type=%s", type(exc).__name__)
            raise _attachment_persistence_error("unable to read attachment source", operation="read_source") from exc
        digest = self.put_bytes(data)
        return digest, len(data)

    def read_bytes(self, sha256: str) -> bytes:
        """Return the raw bytes for ``sha256``."""
        digest = _require_digest(sha256, field_name="sha256")
        record = self._objects_repo().load(
            _ATTACHMENT_BLOB_NAMESPACE,
            digest,
            # rationale: blob sensitivity is FINANCIAL regardless of modelo; see module docstring.
            expected_class=_ATTACHMENT_BLOB_SENSITIVITY,
            max_supported_version=_ATTACHMENT_BLOB_VERSION,
        )
        if record is None:
            raise _attachment_not_found_error("attachment blob not found", object_kind="blob")
        return unwrap_blob_payload(record.payload)

    def verify_blob(self, attachment_id: str) -> None:
        """Re-hash the stored blob and verify it matches ``attachment_id``."""
        digest = _require_digest(attachment_id)
        actual = sha256_hex(self.read_bytes(digest))
        if actual != digest:
            raise _attachment_validation_error("blob digest drift", violation="blob_digest_drift")

    def _merge_with_stored_manifest(self, attachment: Attachment, stored: Attachment) -> Attachment:
        """Fold ``attachment`` into any manifest already filed under the same bytes.

        Attachments are content-addressed, so two ingestions of byte-identical
        documents share one manifest key -- but they are two *observations*: an
        invoice mailed and then also downloaded from Drive evidences two
        transactions, from two channels, at two times. The unconditional upsert
        replaced the first manifest, so the earlier links and capture context
        silently vanished while the shared blob stayed intact, leaving evidence
        consumers seeing only the most recent observation.

        The merge is deterministic and independent of ingestion order for the
        facts that accumulate, and stable for the facts that do not:

        * ``linked_transaction_ids`` / ``linked_invoice_ids`` accumulate as a
          union in first-seen order -- a link is an assertion that this document
          evidences that row, and a later ingestion never retracts it.
        * ``captured_at`` keeps the earliest observation: it answers "since when
          do we hold these bytes".
        * ``source``, ``source_reference``, ``captured_by``, ``source_command``,
          and ``notes`` keep the FIRST observation's values. They describe the
          channel the bytes were obtained through, which the later ingestion did
          not change; treating them as immutable is what makes the merge
          order-stable.
        * ``metadata`` accumulates, with the earlier value winning a key
          collision for the same reason.

        Known limitation: the later observation's own channel reference is not
        retained. Recording every observation would need an observation list on
        :class:`Attachment` and a manifest schema-version bump; this merge stops
        the *loss* of established links and capture context without that change.
        """
        merged_transactions = (*stored.linked_transaction_ids, *attachment.linked_transaction_ids)
        merged_invoices = tuple(dict.fromkeys((*stored.linked_invoice_ids, *attachment.linked_invoice_ids)))
        merged_metadata = {**dict(attachment.metadata), **dict(stored.metadata)}
        return stored.model_copy(
            update={
                # The model's own validators deduplicate the link tuples and
                # freeze the mapping, so the merge states intent and the domain
                # type enforces the shape.
                "linked_transaction_ids": tuple(dict.fromkeys(merged_transactions)),
                "linked_invoice_ids": merged_invoices,
                "metadata": merged_metadata,
                "captured_at": min(stored.captured_at, attachment.captured_at),
            },
        )

    def _assert_blob_present(self, attachment: Attachment) -> None:
        """Refuse a manifest that references bytes this store does not hold."""
        if not self._objects_repo().exists(_ATTACHMENT_BLOB_NAMESPACE, attachment.sha256):
            raise _attachment_validation_error(
                "attachment manifest references bytes that are not stored",
                violation="manifest_blob_missing",
            )

    def _assert_manifest_matches_blob(self, attachment: Attachment) -> None:
        """Verify the manifest's declared size and digest against the stored bytes.

        ``Attachment`` enforces ``attachment_id == sha256`` internally, but that
        is a self-consistency check on the manifest alone: nothing bound the
        declared :attr:`Attachment.bytes_size` to the payload the store actually
        holds, so a caller could persist a manifest claiming any length for the
        bytes. This reads the blob once and refuses a length or digest that does
        not reproduce from the stored payload.
        """
        self._assert_blob_present(attachment)
        stored = self.read_bytes(attachment.sha256)
        if len(stored) != attachment.bytes_size:
            raise _attachment_validation_error(
                "attachment manifest bytes_size does not match the stored payload",
                violation="manifest_bytes_size",
            )
        if sha256_hex(stored) != attachment.sha256:
            raise _attachment_validation_error(
                "attachment manifest sha256 does not match the stored payload",
                violation="manifest_blob_digest",
            )

    def write_manifest(self, attachment: Attachment) -> None:
        """Merge and persist a manifest without losing a concurrent association."""
        if is_link_only_mime_type(attachment.mime_type):
            raise _attachment_validation_error(
                "attachment manifest must carry document bytes, not a link-only URI list",
                violation="manifest_link_only_mime_type",
            )
        self._assert_manifest_matches_blob(attachment)
        attachment = self._assert_manifest_bucket(attachment, boundary="write")
        for attempt in range(4):
            stored, revision = self._load_manifest_revisioned(attachment.attachment_id)
            merged = attachment if stored is None else self._merge_with_stored_manifest(attachment, stored)
            if merged == stored:
                return
            write = self._manifest_write(merged, revision)
            mark = _mark_built_when_first(merged.attachment_id)
            try:
                self._write(
                    lambda prepared=write, routing=mark: self._objects_repo().apply_batch(
                        (prepared,), update_routing=routing
                    )
                )
            except SecureObjectRevisionConflictError:
                if attempt == 3:
                    raise
            else:
                _LOGGER.debug("wrote attachment manifest")
                return

    def prepare_invoice_association(
        self, attachment_id: str, invoice_id: str, *, retaining_invoice_id: str | None = None
    ) -> tuple[SecureObjectWrite, bool]:
        """Prepare a digest-keyed manifest CAS and report if the anchor already exists."""
        attachment, revision = self._load_manifest_revisioned(_require_digest(attachment_id))
        if attachment is None:
            raise _attachment_not_found_error("attachment manifest not found", object_kind="manifest")
        if retaining_invoice_id is not None and retaining_invoice_id not in attachment.linked_invoice_ids:
            raise SecureObjectRevisionConflictError(
                translated_message="errors.fail.fail_storage_secure_object_revision_conflict"
            )
        if invoice_id in attachment.linked_invoice_ids:
            return self._manifest_write(attachment, revision), True
        updated = attachment.model_copy(update={"linked_invoice_ids": (*attachment.linked_invoice_ids, invoice_id)})
        return self._manifest_write(updated, revision), False

    def prepare_invoice_dissociation(self, attachment_id: str, invoice_id: str) -> tuple[SecureObjectWrite, bool]:
        """Prepare a digest-keyed manifest CAS that drops one invoice anchor and report if it was recorded.

        The blob and every other relation stay; a manifest that never named the invoice is returned unchanged.
        """
        attachment, revision = self._load_manifest_revisioned(_require_digest(attachment_id))
        if attachment is None:
            raise _attachment_not_found_error("attachment manifest not found", object_kind="manifest")
        if invoice_id not in attachment.linked_invoice_ids:
            return self._manifest_write(attachment, revision), False
        remaining = tuple(linked for linked in attachment.linked_invoice_ids if linked != invoice_id)
        return self._manifest_write(attachment.model_copy(update={"linked_invoice_ids": remaining}), revision), True

    @staticmethod
    def _manifest_write(attachment: Attachment, revision: str) -> SecureObjectWrite:
        """Encode the current manifest format without rewriting the blob."""
        # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
        envelope = Envelope[Attachment](
            schema_version=_ATTACHMENT_MANIFEST_VERSION,
            written_at=now(),
            classification=_ATTACHMENT_MANIFEST_SENSITIVITY,
            payload=attachment,
        )
        envelope_dict = json.loads(envelope.model_dump_json())
        del envelope_dict["payload"]["attachment_id"]
        return SecureObjectWrite(
            namespace=_ATTACHMENT_MANIFEST_NAMESPACE,
            object_key=attachment.attachment_id,
            classification=_ATTACHMENT_MANIFEST_SENSITIVITY,
            schema_version=_ATTACHMENT_MANIFEST_VERSION,
            written_at=envelope.written_at,
            payload=json.dumps(envelope_dict).encode(UTF_8_ENCODING),
            expected_revision_id=revision,
            routes=_invoice_document_routes(attachment),
        )

    def load_manifest(self, attachment_id: str) -> Attachment:
        """Load and validate the :class:`Attachment` manifest envelope."""
        manifest, _ = self._load_manifest_revisioned(attachment_id)
        if manifest is None:
            raise _attachment_not_found_error("attachment manifest not found", object_kind="manifest")
        return manifest

    def _load_manifest_revisioned(self, attachment_id: str) -> tuple[Attachment | None, str]:
        digest = _require_digest(attachment_id)
        record = self._objects_repo().load(
            _ATTACHMENT_MANIFEST_NAMESPACE,
            digest,
            # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
            expected_class=_ATTACHMENT_MANIFEST_SENSITIVITY,
            max_supported_version=_ATTACHMENT_MANIFEST_VERSION,
        )
        if record is None:
            return None, ABSENT_SECURE_OBJECT_REVISION_ID
        envelope = _decode_manifest_envelope(record.payload, attachment_id=digest)
        attachment = envelope.payload
        if attachment.attachment_id != digest:
            raise _attachment_validation_error(
                "manifest key does not match stored attachment_id",
                violation="manifest_key",
            )
        _assert_manifest_bound_to_row(attachment, row_object_key=record.object_key)
        self._assert_manifest_matches_blob(attachment)
        self._assert_manifest_bucket(attachment, boundary="load")
        return attachment, record.revision_id

    def manifests_many(self, attachment_ids: Collection[str]) -> Mapping[str, Attachment]:
        """Return the stored manifests among ``attachment_ids``, one keyed read per batch; absent ids are left out.

        Each manifest is bound to the row it was stored under and to this
        store's profile, as :meth:`load_manifest` binds it, without reproducing
        the blob: this is the lookup a listing page makes for its rows, and
        re-reading their bytes would decrypt the documents to render a list.
        """
        wanted = tuple(dict.fromkeys(_require_digest(attachment_id) for attachment_id in attachment_ids))

        def refuse_legacy(_keys: tuple[str, ...]) -> None:
            raise _attachment_validation_error(
                "attachment manifest is stored under an older schema", violation="manifest_schema"
            )

        found: dict[str, Attachment] = {}
        for start in range(0, len(wanted), _MANIFEST_READ_CHUNK):
            for record in self._objects_repo().load_many_current(
                _ATTACHMENT_MANIFEST_NAMESPACE,
                wanted[start : start + _MANIFEST_READ_CHUNK],
                # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
                expected_class=_ATTACHMENT_MANIFEST_SENSITIVITY,
                current_version=_ATTACHMENT_MANIFEST_VERSION,
                refuse_legacy=refuse_legacy,
            ):
                envelope = _decode_manifest_envelope(record.payload)
                _assert_manifest_bound_to_row(envelope.payload, row_object_key=record.object_key)
                self._assert_manifest_bucket(envelope.payload, boundary="load")
                found[envelope.payload.attachment_id] = envelope.payload
        return found

    def manifests_linked_to(self, invoice_ids: Collection[str]) -> tuple[Attachment, ...]:
        """Return, in attachment-id order, the manifests recording any of ``invoice_ids``, read by key.

        Only those manifests are decrypted, each bound to its row and to this
        store's profile and checked to reference bytes the store holds, as
        :meth:`iter_manifests` checks every manifest; one keyed read says which
        of the invoices have documents at all.

        Raises:
            ProfileStoreNeedsUpgradeError: Manifests stored before manifests
                carried their invoice lookups have not been given theirs.
        """
        objects = self._objects_repo()
        lookups = {_invoice_document_lookup(invoice_id): invoice_id for invoice_id in invoice_ids}
        found = objects.routed_values_many(_ATTACHMENT_MANIFEST_NAMESPACE, (_INVOICE_DOCUMENTS_BUILT_LOOKUP, *lookups))
        if not found[_INVOICE_DOCUMENTS_BUILT_LOOKUP] and self._holds_manifests():
            raise ProfileStoreNeedsUpgradeError(store="attachments")
        manifests: dict[str, Attachment] = {}
        for lookup in lookups:
            if not found[lookup]:
                continue
            before: int | None = None
            while True:
                page = objects.page_routed_records(
                    _ATTACHMENT_MANIFEST_NAMESPACE,
                    lookup,
                    before_route_id=before,
                    limit=_INVOICE_DOCUMENT_PAGE,
                    # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
                    expected_class=_ATTACHMENT_MANIFEST_SENSITIVITY,
                    max_supported_version=_ATTACHMENT_MANIFEST_VERSION,
                )
                for _route_id, record in page:
                    envelope = _decode_manifest_envelope(record.payload)
                    _assert_manifest_bound_to_row(envelope.payload, row_object_key=record.object_key)
                    self._assert_manifest_bucket(envelope.payload, boundary="load")
                    manifests[envelope.payload.attachment_id] = envelope.payload
                if len(page) < _INVOICE_DOCUMENT_PAGE:
                    break
                before = page[-1][0]
        if manifests:
            present = objects.exists_many(
                _ATTACHMENT_BLOB_NAMESPACE, (attachment.sha256 for attachment in manifests.values())
            )
            if any(attachment.sha256 not in present for attachment in manifests.values()):
                raise _attachment_validation_error(
                    "attachment manifest references bytes that are not stored",
                    violation="manifest_blob_missing",
                )
        return tuple(manifests[attachment_id] for attachment_id in sorted(manifests))

    def adopt_invoice_document_routes(self) -> None:
        """Give every stored manifest its invoice lookups, once; a store holding them costs one keyed read.

        The lookups are written in one transaction that commits only while
        every manifest is still the revision that was read, so a manifest
        written meanwhile, which carries its own lookups, is never given stale
        ones; a run refused that way is resumed by the next opening.
        """
        objects = self._objects_repo()
        built = objects.routed_values_many(_ATTACHMENT_MANIFEST_NAMESPACE, (_INVOICE_DOCUMENTS_BUILT_LOOKUP,))
        if built[_INVOICE_DOCUMENTS_BUILT_LOOKUP]:
            return
        read: dict[bytes, tuple[str, tuple[SecureObjectRoute, ...]]] = {}
        for record in objects.list_records(
            _ATTACHMENT_MANIFEST_NAMESPACE,
            # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
            expected_class=_ATTACHMENT_MANIFEST_SENSITIVITY,
            max_supported_version=_ATTACHMENT_MANIFEST_VERSION,
        ):
            envelope = _decode_manifest_envelope(record.payload)
            _assert_manifest_bound_to_row(envelope.payload, row_object_key=record.object_key)
            self._assert_manifest_bucket(envelope.payload, boundary="iterate")
            read[bytes(record.object_key)] = (record.revision_id, _invoice_document_routes(envelope.payload))

        def write_routes(session: Connection) -> None:
            stored = session.execute(
                select(secure_objects_table.c.object_key, secure_objects_table.c.revision_id).where(
                    secure_objects_table.c.namespace == _ATTACHMENT_MANIFEST_NAMESPACE
                )
            )
            if {bytes(key): revision for key, revision in stored} != {
                key: revision for key, (revision, _routes) in read.items()
            }:
                raise SecureObjectRevisionConflictError(
                    translated_message="errors.fail.fail_storage_secure_object_revision_conflict"
                )
            replace_routes_of_objects(
                session, {(_ATTACHMENT_MANIFEST_NAMESPACE, key): routes for key, (_revision, routes) in read.items()}
            )
            _mark_invoice_documents_built(session)

        objects.rebuild_routing(_ATTACHMENT_MANIFEST_NAMESPACE, write_routes)
        _LOGGER.info("stored attachment manifests given their invoice lookups entries=%d", len(read))

    def _holds_manifests(self) -> bool:
        with self._objects_repo().guarded_session_scope() as session:
            held = select(secure_objects_table.c.id).where(
                secure_objects_table.c.namespace == _ATTACHMENT_MANIFEST_NAMESPACE
            )
            return session.execute(held.limit(1)).first() is not None

    def iter_manifests(self) -> Iterator[Attachment]:
        """Iterate over every :class:`Attachment` manifest in sorted attachment-id order.

        Each manifest is bound to the row it was stored under and checked to
        reference bytes this store actually holds. The presence check is a key
        lookup rather than the full length/digest reproduction
        :meth:`load_manifest` performs: iteration is the listing path, and
        re-reading every blob would decrypt the whole evidence corpus to
        render a list. The declared size is bound to the payload at
        :meth:`write_manifest`, so a listed size cannot have been admitted
        unverified.

        The key binding is what iteration previously lacked. ``load_manifest``
        passes the row key into the decoder, so a manifest whose embedded
        ``sha256`` drifted from the key it is filed under is refused there.
        Iteration had no key to pass and derived the identity from that same
        embedded field instead, which is self-consistent by construction --
        so the one surface that could not detect the drift was the one that
        enumerates the whole corpus, and a tampered manifest ``load_manifest``
        rejected was listed as though it were sound.
        """
        manifests: list[Attachment] = []
        for record in self._objects_repo().list_records(
            _ATTACHMENT_MANIFEST_NAMESPACE,
            # rationale: manifest sensitivity is FINANCIAL regardless of modelo; see module docstring.
            expected_class=_ATTACHMENT_MANIFEST_SENSITIVITY,
            max_supported_version=_ATTACHMENT_MANIFEST_VERSION,
        ):
            envelope = _decode_manifest_envelope(record.payload)
            _assert_manifest_bound_to_row(envelope.payload, row_object_key=record.object_key)
            self._assert_manifest_bucket(envelope.payload, boundary="iterate")
            manifests.append(envelope.payload)
        if manifests:
            present = self._objects_repo().exists_many(
                _ATTACHMENT_BLOB_NAMESPACE, (attachment.sha256 for attachment in manifests)
            )
            if any(attachment.sha256 not in present for attachment in manifests):
                raise _attachment_validation_error(
                    "attachment manifest references bytes that are not stored",
                    violation="manifest_blob_missing",
                )
        yield from sorted(manifests, key=lambda attachment: attachment.attachment_id)


__all__ = ["AttachmentStore"]
