"""Canonical encrypted persistence kernel for Envelope-wrapped profile singleton documents.

Both kernels read and write through a :class:`SecureObjectRepository` supplied
at construction; neither opens storage of its own.

Sibling of :class:`~adapters.persistence.profile.secure_model_document.ProfileBareModelSecurePersistence`
(``_secure_model_document.py``). The two kernels cover two DIFFERENT on-disk wire
shapes that both happen to persist "one whole singleton Pydantic document per
profile bucket" — they are not interchangeable, and a namespace's existing shape
decides which kernel it enrolls in, never the other way round:

- :class:`ProfileBareModelSecurePersistence` stores the document's own
  ``model_dump_json()`` bytes directly. Classification, schema version, and
  write timestamp live ONLY as columns on the encrypted SQL row
  (:class:`~core.secure_object_write.SecureObjectWrite`); nothing is
  duplicated inside the JSON payload.
- :class:`ProfileEnvelopedModelSecurePersistence` (this module) wraps the
  document in :class:`~adapters.persistence.storage.envelope.contract.Envelope` before
  serialising, so classification/schema-version/written-at are duplicated
  BOTH as SQL-row columns AND as fields inside the stored JSON. The inner
  fields are re-checked against the consumer's expectation on every load, as
  defense-in-depth against a row whose column metadata and embedded payload
  metadata have drifted apart.

Twelve profile repositories predate either kernel and hand-rolled the
Envelope-wrapped shape independently: this module is the shared home for that
shape now, so a namespace already carrying Envelope-wrapped rows on disk can
enroll in a kernel WITHOUT a wire-format break. Picking
:class:`ProfileBareModelSecurePersistence` for one of those namespaces would
silently change what bytes get written and, symmetrically, would fail to parse
the Envelope-wrapped rows already on disk for that namespace — a real
behaviour change, not a refactor. A brand-new namespace with no format to
preserve should default to the leaner :class:`ProfileBareModelSecurePersistence`
instead of adopting this one; this module exists to converge EXISTING
Envelope-wrapped repositories on one implementation, not to grow the
Envelope-wrapped shape's footprint.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel

from ....core.external_constants import UTF_8_ENCODING
from ....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectWrite
from ....core.time.clock import now
from ..storage.namespace_registry import secure_object_logical_path
from ..storage.secure_object_namespaces import SecureObjectNamespaceDefinition
from ..storage.sql.secure_objects import SecureObjectRepository
from .revision_guarded_singleton_mutation import mutate_revision_guarded_singleton


def decode_enveloped_payload[DocumentT: BaseModel](
    payload: bytes,
    *,
    definition: SecureObjectNamespaceDefinition,
    model_type: type[DocumentT],
    object_key: str,
    validation_context: object | None = None,
) -> DocumentT:
    """Return the document of one decrypted payload, refusing an envelope its namespace does not declare.

    The inner envelope's classification and schema version are checked
    against ``definition`` independently of the outer row's columns, as
    defence in depth against a row whose embedded metadata has drifted.

    Raises:
        :class:`~adapters.persistence.storage.errors.ClassificationError`: The
            inner envelope's classification disagrees with the namespace's.
        :class:`~adapters.persistence.storage.errors.EnvelopeVersionError`: The
            inner envelope's schema version is not the namespace's current one.
    """
    from ..storage.envelope.contract import Envelope
    from ..storage.schema_lineage import (
        inner_envelope_classification_is_expected,
        inner_envelope_version_is_current,
    )

    envelope_cls: type[Envelope[DocumentT]] = Envelope[DocumentT].for_payload_type(model_type)
    envelope = envelope_cls.model_validate_json(payload, context=validation_context)
    if not inner_envelope_classification_is_expected(envelope.classification, definition.sensitivity):
        from ..storage.errors import ClassificationError

        raise ClassificationError(
            f"{definition.namespace}/{object_key} has classification {envelope.classification}; "
            f"consumer expected {definition.sensitivity}",
            context={
                "reason": "classification_mismatch",
                "expected_classification": definition.sensitivity.value,
                "actual_classification": envelope.classification.value,
            },
        )
    if not inner_envelope_version_is_current(envelope.schema_version, definition.schema_version):
        from ..storage.errors import EnvelopeVersionError

        raise EnvelopeVersionError(
            f"{definition.namespace}/{object_key} is at version {envelope.schema_version}; "
            f"consumer supports up to {definition.schema_version}",
            context={
                "reason": "unsupported_envelope_version",
                "stored_schema_version": envelope.schema_version,
                "max_supported_version": definition.schema_version,
            },
        )
    decoded = envelope.payload
    if not isinstance(decoded, model_type):
        raise TypeError(f"{definition.namespace}/{object_key} envelope payload has an unexpected type")
    return decoded


class ProfileEnvelopedModelSecurePersistence[DocumentT: BaseModel]:
    """Persist one Envelope-wrapped strict Pydantic document through a governed secure object.

    The namespace definition remains the authority for object key, sensitivity,
    and schema version. ``save`` delegates to :meth:`to_secure_object_write` so
    an ordinary singleton save and a caller-composed co-commit write build the
    identical :class:`~adapters.persistence.storage.envelope.contract.Envelope` bytes and cannot
    drift apart.
    """

    def __init__(
        self,
        *,
        objects: SecureObjectRepository,
        definition: SecureObjectNamespaceDefinition,
        model_type: type[DocumentT],
        empty_document: Callable[[], DocumentT],
        serialization_context: Mapping[str, object] | None = None,
    ) -> None:
        """Bind the repository, namespace definition, model type and empty-document factory."""
        self._objects = objects
        self._definition = definition
        self._model_type = model_type
        self._empty_document = empty_document
        self._serialization_context = dict(serialization_context or {})

    @property
    def object_key(self) -> str:
        """Return the registry-owned singleton object key."""
        return self._definition.require_default_object_key()

    @property
    def namespace(self) -> str:
        """Return the registry-owned namespace value."""
        return self._definition.namespace

    def logical_path(self, marker: str) -> Path:
        """Return the registry-defined logical marker for one repository surface."""
        return secure_object_logical_path(self._definition.namespace, marker)

    def exists(self) -> bool:
        """Report whether the singleton object has been persisted.

        Checks the encrypted store for an object under this namespace and key
        without decrypting or validating it, so ``True`` attests to presence
        only, not integrity.
        """
        return self._objects.exists(self.namespace, self.object_key)

    def load(self) -> DocumentT:
        """Load, decrypt, and unwrap the persisted document, or return its declared empty form.

        The outer SQL-row classification/schema-version columns are checked by
        the underlying ``expected_class``/``max_supported_version`` load
        arguments; the inner :class:`~adapters.persistence.storage.envelope.contract.Envelope`
        fields are re-checked independently as defense-in-depth against a row
        whose embedded payload metadata has drifted from its own columns.

        Raises:
            :class:`~adapters.persistence.storage.errors.ClassificationError`: The
                inner envelope's classification disagrees with this
                repository's declared sensitivity.
            :class:`~adapters.persistence.storage.errors.EnvelopeVersionError`: The
                inner envelope's schema version is not the consumer's current
                version.
        """
        document, _revision_id = self.load_revisioned()
        return document

    def _decode_record(
        self,
        payload: bytes,
        *,
        validation_context: Mapping[str, object] | None = None,
    ) -> DocumentT:
        """Validate one loaded encrypted payload against the Envelope contract."""
        return decode_enveloped_payload(
            payload,
            definition=self._definition,
            model_type=self._model_type,
            object_key=self.object_key,
            validation_context=validation_context,
        )

    def load_revisioned(
        self,
        *,
        validation_context: Mapping[str, object] | None = None,
    ) -> tuple[DocumentT, str]:
        """Return the stored document and the revision id it was read at.

        The public read for a caller composing a GUARDED co-commit: it cannot
        use :meth:`mutate`, whose write commits on its own, but it needs the
        same revision to carry on its write. Absent rows report the
        ``ABSENT_SECURE_OBJECT_REVISION_ID`` sentinel, so the first writer of a
        singleton is guarded exactly like every later one.
        """
        record = self._objects.load(
            self.namespace,
            self.object_key,
            expected_class=self._definition.sensitivity,
            max_supported_version=self._definition.schema_version,
        )
        if record is None:
            return self._empty_document(), ABSENT_SECURE_OBJECT_REVISION_ID
        return self._decode_record(record.payload, validation_context=validation_context), record.revision_id

    def to_secure_object_write(
        self,
        document: DocumentT,
        *,
        expected_revision_id: str | None = None,
        serialization_context: Mapping[str, object] | None = None,
    ) -> SecureObjectWrite:
        """Prepare the Envelope-wrapped encrypted-SQL upsert without committing it.

        Callers that need to co-commit this document with sibling secure
        objects pass the returned value into their existing ``save_many``
        transaction. The returned write carries the identical
        :class:`~adapters.persistence.storage.envelope.contract.Envelope` bytes :meth:`save`
        would persist directly.

        ``expected_revision_id`` is the compare-and-swap half, and without it a
        co-commit carries the same lost update :meth:`mutate` exists to prevent:
        these documents are SINGLETONS, so composing from an unguarded read
        writes back the whole document and discards any entry another caller
        added in between. Pass the revision :meth:`load_revisioned` reported and
        re-run the composition if the substrate refuses the write. It stays
        optional because a caller writing a document it did not derive from a
        read has no revision to assert -- but a caller that DID read one and
        omits it is choosing the silent discard.
        """
        from ..storage.envelope.contract import Envelope

        # Namespace-owned flags remain authoritative; the additional context is
        # local to this write and is never retained by the persistence instance.
        context = {**(serialization_context or {}), **self._serialization_context}
        envelope = Envelope[self._model_type](  # ty: ignore[invalid-type-form]  # reason: pydantic runtime generic parameterisation; the model type is a per-instance value, which no static type expression can carry
            schema_version=self._definition.schema_version,
            written_at=now(),
            classification=self._definition.sensitivity,
            payload=document,
        )
        return SecureObjectWrite(
            namespace=self.namespace,
            object_key=self.object_key,
            classification=self._definition.sensitivity,
            schema_version=self._definition.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json(context=context).encode(UTF_8_ENCODING),
            expected_revision_id=expected_revision_id,
        )

    def save(self, document: DocumentT, *, serialization_context: Mapping[str, object] | None = None) -> None:
        """Encrypt, wrap in an Envelope, and save one document."""
        write = self.to_secure_object_write(document, serialization_context=serialization_context)
        self._objects.save(
            namespace=write.namespace,
            object_key=write.object_key,
            classification=write.classification,
            schema_version=write.schema_version,
            written_at=write.written_at,
            payload=write.payload,
        )

    def mutate(self, mutation: Callable[[DocumentT], DocumentT], *, attempts: int = 4) -> DocumentT:
        """Apply ``mutation`` to the stored document as one guarded unit of work.

        These documents are SINGLETONS: every entry lives in one encrypted row,
        so "add one entry" is really read-whole-document, rebuild, write whole
        document. Performed unguarded, two callers adding DIFFERENT entries both
        read the same document and the later write silently discards the
        earlier caller's entry -- a lost update, and not a conflict any
        uniqueness check would notice, because the two entries never met. On a
        financial catalogue that is a dropped invoice, which under-declares.

        The write carries the revision the document was READ at, so the
        substrate refuses it if the row moved in between; the mutation is then
        re-applied to the newly-current document. ``mutation`` is therefore
        called once per attempt and MUST be a pure function of the document it
        is handed -- it must not close over a value derived from an earlier
        read, or the retry re-applies a stale decision.

        Args:
            mutation: Builds the next document from the current one. May raise
                to refuse the mutation outright (a duplicate-identifier check,
                for instance); the refusal propagates unretried, since a
                conflict is what the retry exists for and a refusal is not one.
            attempts: Maximum reads of the current document. Exceeding them
                raises the substrate's conflict error rather than looping.

        Returns:
            The document as written.

        Raises:
            SecureObjectRevisionConflictError: Contention persisted across every
                attempt.
        """

        def write(document: DocumentT, *, expected_revision_id: str) -> SecureObjectWrite:
            return self.to_secure_object_write(document, expected_revision_id=expected_revision_id)

        def save(secure_object_write: SecureObjectWrite) -> None:
            self._objects.save_many((secure_object_write,))

        return mutate_revision_guarded_singleton(
            mutation,
            load_revisioned=self.load_revisioned,
            write=write,
            save=save,
            attempts=attempts,
        )


__all__ = [
    "ProfileEnvelopedModelSecurePersistence",
]
