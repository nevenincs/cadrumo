"""Generic SQL-backed envelope repository for secure objects.

Concrete domain and application repositories that wrap
:class:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
all share the same boilerplate:
:class:`adapters.persistence.storage.envelope.contract.Envelope` wrapping, namespace,
sensitivity, schema-version, Pydantic payload type, and a function that
extracts the natural id from the payload.

This module provides
:class:`adapters.persistence.storage.envelope.secure_bound_repository.SecureBoundRepository`, a
generic base class that captures that shared shape exactly once. Concrete
subclasses override the four class-level descriptors (``namespace``,
``payload_type``, ``sensitivity``, ``schema_version``) and implement
``extract_identifier``; they inherit ``envelope_path_for``,
``lock_target_for``, ``load``, ``save``, ``to_secure_object_write``,
``delete``, ``iter_ids``, and ``iter_records`` for free.

The base class does NOT replace
:class:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`; it
composes one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import ClassVar, cast

from pydantic import BaseModel

from .....core.classification.policies import SensitivityClass
from .....core.config import Settings
from .....core.logging import get_logger
from .....core.secure_object_write import ABSENT_SECURE_OBJECT_REVISION_ID, SecureObjectWrite
from .....core.time.clock import now
from ..crypto.encrypted_columns import secure_object_key_digest
from ..errors import (
    ClassificationError,
    EnvelopeVersionError,
    RepositorySetupError,
    SecureObjectRowIdentityError,
)
from ..path_safety import safe_repository_id
from ..runtime_repository import (
    secure_object_repository_for_active_bucket_or_default_route,
    secure_object_repository_for_bucket,
)
from ..schema_lineage import inner_envelope_classification_is_expected
from ..sql.secure_object_records import SecureObjectDeletion, SecureObjectRecord
from ..sql.secure_objects import SecureObjectRepository
from .contract import Envelope, parameterized_envelope_type

_log = get_logger(__name__)


def _active_bucket_objects_or_default(settings: Settings | None = None) -> SecureObjectRepository:
    """Return active-bucket storage when selected, otherwise the process default.

    When an active profile bucket is available the repository is backed by
    the bucket's own encrypted database, resolved through
    :func:`adapters.persistence.storage.runtime_repository.secure_object_repository_for_active_bucket_or_default_route`
    so the URL is derived from the live bucket path rather than the
    settings-override snapshot captured at test-fixture construction time.
    A missing active bucket uses the process-default route for explicit
    test harnesses and bootstrap-adjacent callers. Once a bucket is
    selected, route/session failures are not swallowed.
    """
    return secure_object_repository_for_active_bucket_or_default_route(settings)


class SecureBoundRepository[T: BaseModel]:
    """Generic repository over encrypted SQL-backed envelopes for one payload type.

    Subclasses MUST set class attributes:

    - :attr:`namespace`: the
      :class:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
      namespace string for this payload family
      (e.g. ``"cadrumo.domain.filing.drafts"``).
    - :attr:`payload_type`: the typed Pydantic model class wrapped by the
      envelope.
    - :attr:`sensitivity`: the
      :class:`~core.classification.policies.SensitivityClass` that every
      row in this namespace MUST carry; mismatches raise
      :class:`adapters.persistence.storage.errors.ClassificationError`.
    - :attr:`schema_version`: the current envelope schema version this
      consumer expects; rows whose version differs from it raise
      :class:`adapters.persistence.storage.errors.EnvelopeVersionError`.

    Subclasses MUST implement :meth:`extract_identifier` so that
    :meth:`save` and :meth:`iter_ids` can recover the natural id from
    the decrypted payload.
    """

    namespace: ClassVar[str]
    sensitivity: ClassVar[SensitivityClass]
    schema_version: ClassVar[int]
    payload_type: ClassVar[type[BaseModel]]
    log_saved_identifier: ClassVar[bool] = True

    def __init__(
        self,
        *,
        bucket_id: str | None = None,
        objects: SecureObjectRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        """Bind the repository to one secure-object store.

        Args:
            bucket_id: Bucket whose secure-object store backs this repository.
                Ignored when ``objects`` is supplied.
            objects: An already-resolved secure-object repository. Takes
                precedence over ``bucket_id``.
            settings: Deployment settings used to resolve the store when
                neither ``objects`` nor ``bucket_id`` is given; the active
                profile bucket is used in that case.
        """
        if objects is not None:
            self._objects = objects
        elif bucket_id is not None:
            self._objects = secure_object_repository_for_bucket(
                safe_repository_id(bucket_id, context="bucket_id"),
                settings,
            )
        else:
            self._objects = _active_bucket_objects_or_default(settings)
        cls = type(self)
        for attr in ("namespace", "sensitivity", "schema_version"):
            if not hasattr(cls, attr) or getattr(cls, attr, None) is None:
                raise RepositorySetupError(
                    f"{cls.__name__} must set class attribute {attr!r} before instantiating SecureBoundRepository",
                )
        cls.payload_model()

    # ------------------------------------------------------------------
    # Subclass extension point
    # ------------------------------------------------------------------

    def extract_identifier(self, payload: T) -> str:
        """Return the natural id for ``payload`` (used as the SQL object key).

        Subclasses MUST override. The base implementation raises
        :class:`NotImplementedError`.
        """
        raise NotImplementedError(
            f"{type(self).__name__} must override extract_identifier()",
        )

    @classmethod
    def payload_model(cls) -> type[T]:
        """Return the concrete Pydantic payload model for this repository."""
        payload_type = getattr(cls, "payload_type", None)
        if payload_type is None:
            raise RepositorySetupError(
                f"{cls.__name__} must set class attribute 'payload_type' or override payload_model()",
            )
        return cast(type[T], payload_type)  # CAST-RATIONALE-SECURE-REPOSITORY-PAYLOAD-MODEL

    # ------------------------------------------------------------------
    # Logical path markers (diagnostic surface only)
    # ------------------------------------------------------------------

    @property
    def store_dir(self) -> Path:
        """Return a logical backend marker for diagnostic CLI output."""
        return Path("db://secure_objects") / self.namespace

    def envelope_path_for(self, identifier: str) -> Path:
        """Return a logical path marker for ``identifier``."""
        safe_repository_id(identifier, context="identifier")
        return self.store_dir / identifier

    def lock_target_for(self, identifier: str) -> Path:
        """Return a logical lock-target marker for ``identifier``.

        SQL transactions govern actual write atomicity; this is only
        surfaced for diagnostic parity with file-backed repositories.
        """
        safe_repository_id(identifier, context="identifier")
        return self.store_dir / f"{identifier}.lock"

    @property
    def secure_object_repository(self) -> SecureObjectRepository:
        """Return the concrete secure-object backend.

        Returns:
            The
            :class:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`
            backing this logical repository.
        """
        return self._objects

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def _validate_envelope(self, payload: bytes, *, subject: str) -> Envelope[T]:
        """Parse one stored payload and enforce the repository's envelope gates.

        The single classification/version gate behind both read paths. ``load``
        and the former iterator path applied the same two checks
        independently and differed only in how they named the row, so a change
        to either gate had to be made twice. ``subject`` carries that naming --
        ``"namespace/identifier"`` for a single load, ``"namespace iterator
        row"`` for a scan -- so the diagnostics stay as specific as before.

        Raises:
            ClassificationError: The stored envelope's classification is not the
                one this repository expects.
            EnvelopeVersionError: The stored envelope is not at this
                repository's exact schema version.
        """
        envelope = self._envelope_cls().model_validate_json(payload.decode("utf-8"))
        if not inner_envelope_classification_is_expected(envelope.classification, self.sensitivity):
            raise ClassificationError(
                f"{subject} has classification {envelope.classification}; consumer expected {self.sensitivity}",
            )
        if envelope.schema_version != self.schema_version:
            raise EnvelopeVersionError(
                f"{subject} is at version {envelope.schema_version}; consumer expects {self.schema_version}",
            )
        return envelope

    def load(self, identifier: str) -> T | None:
        """Return the persisted payload or ``None`` if absent.

        The payload's own natural identity is compared with the key it was
        looked up under. ``save`` derives the row key from the payload via
        :meth:`extract_identifier`, so the two are meant to be one fact in two
        encodings -- but nothing on the read path checked that, and a row
        written under a different key returned its payload unremarked. A caller
        asking for one record was handed another and had no way to tell: the
        returned object describes itself truthfully, it simply is not the one
        that was requested.

        Raises:
            ClassificationError: Refused by the shared envelope gate.
            EnvelopeVersionError: Refused by the shared envelope gate.
            SecureObjectRowIdentityError: The payload's natural identity
                differs from ``identifier``. Raised rather than returning
                ``None``, because the row exists -- reporting it absent would
                hide a real inconsistency behind an ordinary miss.
        """
        record = self.stored_record(identifier)
        if record is None:
            return None
        envelope = self._validate_envelope(record.payload, subject=f"{self.namespace}/{identifier}")
        return self.payload_filed_under(envelope.payload, identifier)

    def stored_record(self, identifier: str) -> SecureObjectRecord | None:
        """Return the stored row for ``identifier`` or ``None`` when absent."""
        safe_repository_id(identifier, context="identifier")
        return self._objects.load(
            self.namespace,
            identifier,
            expected_class=self.sensitivity,
            max_supported_version=self.schema_version,
        )

    def load_revisioned_row(self, identifier: str) -> tuple[T | None, str]:
        """Return the payload at ``identifier`` beside the revision it was read at.

        An absent row answers ``None`` with the absent-row revision.

        Raises:
            ClassificationError: Refused by the shared envelope gate.
            EnvelopeVersionError: Refused by the shared envelope gate.
            SecureObjectRowIdentityError: The payload's natural identity differs
                from ``identifier``.
        """
        stored = self.secure_object_repository.load(
            self.namespace,
            identifier,
            expected_class=self.sensitivity,
            max_supported_version=self.schema_version,
        )
        if stored is None:
            return None, ABSENT_SECURE_OBJECT_REVISION_ID
        payload = self._validate_envelope(stored.payload, subject=f"{self.namespace} revisioned row").payload
        if self.extract_identifier(payload) != identifier:
            raise SecureObjectRowIdentityError(self.namespace, expected_identifier=identifier)
        return payload, stored.revision_id

    def payload_filed_under(self, payload: T, identifier: str) -> T:
        """Return ``payload`` once its natural identity matches the key it was looked up under.

        Raises:
            SecureObjectRowIdentityError: The payload's natural identity differs
                from ``identifier`` (translated by :meth:`_translate_row_identity_error`).
        """
        payload_identifier = self.extract_identifier(payload)
        if payload_identifier != identifier:
            identity_error = SecureObjectRowIdentityError(
                self.namespace,
                expected_identifier=identifier,
                payload_identifier=payload_identifier,
            )
            translated = self._translate_row_identity_error(identity_error)
            if translated is identity_error:
                raise translated
            raise translated from identity_error
        return payload

    def _translate_row_identity_error(self, error: SecureObjectRowIdentityError) -> Exception:
        """Return the exception `load` should raise for a row-identity mismatch.

        Identity: returns `error` unchanged. A subclass overrides this hook
        (not `load`) to surface its own domain-specific error type while the
        shared gate keeps sole ownership of detecting the mismatch.
        """
        return error

    def save(self, payload: T) -> None:
        """Persist ``payload`` as an encrypted envelope row.

        The natural id is recovered from the payload via
        :meth:`extract_identifier`.
        """
        identifier, envelope = self._identified_envelope(payload)
        self._objects.save(
            namespace=self.namespace,
            object_key=identifier,
            classification=self.sensitivity,
            schema_version=self.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
        )
        _log.debug(
            "secure-bound: saved %s/%s",
            self.namespace,
            identifier if self.log_saved_identifier else "<redacted>",
        )

    def to_secure_object_write(
        self,
        payload: T,
        *,
        expected_revision_id: str | None = None,
    ) -> SecureObjectWrite:
        """Return the prepared upsert for ``payload`` without committing it.

        The caller hands the returned
        :class:`~core.secure_object_write.SecureObjectWrite` to
        :meth:`adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations.save_many`
        (or ``apply_batch``) alongside a sibling repository's write, so both
        land in ONE SQL unit of work and a crash between them is impossible.
        That is the same co-emit shape the filing path already uses to keep the
        participation index from drifting from the filing catalogue; the
        catalogue repositories expose ``to_secure_object_write`` for exactly
        this, and this method extends it to every envelope-bound repository.

        The write carries the identical
        :class:`adapters.persistence.storage.envelope.contract.Envelope`, classification and
        schema version :meth:`save` would persist directly — both build it
        through :meth:`_identified_envelope`, so the committed and the prepared
        forms cannot drift apart.
        """
        identifier, envelope = self._identified_envelope(payload)
        return SecureObjectWrite(
            namespace=self.namespace,
            object_key=identifier,
            classification=self.sensitivity,
            schema_version=self.schema_version,
            written_at=envelope.written_at,
            payload=envelope.model_dump_json().encode("utf-8"),
            expected_revision_id=expected_revision_id,
        )

    def to_secure_object_deletion(self, identifier: str) -> SecureObjectDeletion:
        """Return the prepared removal for ``identifier`` without committing it.

        The deletion counterpart of :meth:`to_secure_object_write`, so a caller
        that must remove some rows and write others can hand both to
        :meth:`adapters.persistence.storage.sql.secure_object_writes.SecureObjectWriteOperations.apply_batch`
        and land the whole change in ONE SQL unit of work.
        :class:`adapters.persistence.storage.sql.secure_object_records.SecureObjectDeletion` addresses a
        row by its stored HMAC digest, so the natural id is bound here with the
        same digest the storage column uses.
        """
        safe_repository_id(identifier, context="identifier")
        return SecureObjectDeletion(
            namespace=self.namespace,
            hashed_object_key=secure_object_key_digest(identifier),
        )

    def _identified_envelope(self, payload: T) -> tuple[str, Envelope[T]]:
        """Return the validated natural id and the stamped envelope for ``payload``."""
        identifier = self.extract_identifier(payload)
        safe_repository_id(identifier, context="identifier")
        envelope = self._envelope_cls()(
            schema_version=self.schema_version,
            written_at=now(),
            classification=self.sensitivity,
            payload=payload,
        )
        return identifier, envelope

    def delete(self, identifier: str) -> bool:
        """Remove the row for ``identifier``; return whether a row was deleted."""
        safe_repository_id(identifier, context="identifier")
        deleted = self._objects.delete(self.namespace, identifier)
        if deleted:
            _log.debug("secure-bound: deleted %s/%s", self.namespace, identifier)
        return deleted

    # ------------------------------------------------------------------
    # Enumeration
    # ------------------------------------------------------------------

    def _holds_row(self, stored_payload: bytes) -> bool:
        """Return whether one decrypted row of the namespace belongs to this repository.

        Every row belongs to the repository unless two payload types share one
        namespace. Such a repository narrows the scan here, never by replacing
        :meth:`_iter_validated_rows`, so each row it keeps still passes the
        shared classification and version gate. A row it declines is never
        decoded as this repository's payload.
        """
        del stored_payload
        return True

    def _iter_validated_rows(self) -> Iterator[tuple[SecureObjectRecord, Envelope[T]]]:
        """Yield each stored row this repository holds beside its classification/version-validated envelope."""
        for record in self._objects.list_records(
            self.namespace,
            expected_class=self.sensitivity,
            max_supported_version=self.schema_version,
        ):
            if not self._holds_row(record.payload):
                continue
            yield record, self._validate_envelope(record.payload, subject=f"{self.namespace} iterator row")

    def _iter_identified_payloads(self) -> Iterator[tuple[str, T]]:
        """Yield each row's natural id beside its payload, refusing a misfiled row.

        The one scan behind :meth:`iter_ids` and :meth:`iter_records`:
        ``list_records`` → ``model_validate_json`` → classification check →
        version check → row-identity check.

        Each repository derives its object key from the payload's own natural
        identity, so the stored key and the decrypted payload are two encodings
        of one fact. Recomputing the key from the payload and comparing it with
        the key the row is actually filed under is what makes enumeration as
        strict as :meth:`load`; without it enumeration is the weaker door, and a
        record written under another row's key enters the window it was filed
        into rather than the one it describes. The comparison decrypts nothing
        extra: the stored key is already an HMAC digest of the natural id.

        Fail-closed twice over.
        :meth:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository.list_records`
        scans the whole namespace and raises ``SecureObjectUnreadableError`` if
        any row is unreadable, so a full consumption never yields a readable
        subset past a corrupt row; and a misfiled row raises rather than being
        skipped, so a caller counting rows for a declaration is never handed a
        quietly shortened set.

        Raises:
            SecureObjectRowIdentityError: A row's payload rebuilds a different
                natural id than the key it is filed under.
        """
        for record, envelope in self._iter_validated_rows():
            # Safe: same rationale as the load() path — the envelope was validated
            # against Envelope[self.payload_type] == Envelope[T].
            payload = envelope.payload
            identifier = self.extract_identifier(payload)
            if secure_object_key_digest(identifier) != record.object_key:
                raise SecureObjectRowIdentityError(self.namespace, expected_identifier=identifier)
            yield identifier, payload

    def list_revisioned_rows(self, include: Callable[[T], bool]) -> tuple[tuple[T, str], ...]:
        """Return each payload ``include`` admits beside its revision, ordered by natural id.

        Every row the repository holds is checked, admitted or not.

        Raises:
            SecureObjectRowIdentityError: A row's payload rebuilds a different
                natural id than the key it is filed under.
        """
        rows: list[tuple[str, T, str]] = []
        for stored, envelope in self._iter_validated_rows():
            payload = envelope.payload
            identifier = self.extract_identifier(payload)
            if secure_object_key_digest(identifier) != stored.object_key:
                raise SecureObjectRowIdentityError(self.namespace, expected_identifier=identifier)
            if include(payload):
                rows.append((identifier, payload, stored.revision_id))
        return tuple(
            (payload, revision_id) for _identifier, payload, revision_id in sorted(rows, key=lambda row: row[0])
        )

    def page_routed(self, lookup_key: str, *, before_route_id: int | None, limit: int) -> tuple[tuple[int, T], ...]:
        """Return at most ``limit`` payloads found by ``lookup_key``, newest route first, each beside its route id.

        Only the page's rows are read. Each passes the same envelope and
        row-identity checks as :meth:`iter_records`.

        Raises:
            SecureObjectRowIdentityError: A row's payload rebuilds a different
                natural id than the key it is filed under.
        """
        page: list[tuple[int, T]] = []
        for route_id, record in self._objects.page_routed_records(
            self.namespace,
            lookup_key,
            before_route_id=before_route_id,
            limit=limit,
            expected_class=self.sensitivity,
            max_supported_version=self.schema_version,
        ):
            payload = self._validate_envelope(record.payload, subject=f"{self.namespace} routed row").payload
            identifier = self.extract_identifier(payload)
            if secure_object_key_digest(identifier) != record.object_key:
                raise SecureObjectRowIdentityError(self.namespace, expected_identifier=identifier)
            page.append((route_id, payload))
        return tuple(page)

    def iter_ids(self) -> Iterator[str]:
        """Yield every persisted identifier in storage order.

        Order is the secure-object storage order (the ``object_key`` digest
        order), not the natural-id order: a caller that needs a specific
        order sorts the result itself. Streams one identifier at a time
        rather than buffering and sorting the whole namespace in memory.

        Every id is the one its own row is filed under: the scan refuses a row
        whose payload rebuilds a different key rather than reporting an id the
        store does not actually hold that record at.

        Raises:
            SecureObjectRowIdentityError: A row's payload rebuilds a different
                natural id than the key it is filed under.
        """
        for identifier, _payload in self._iter_identified_payloads():
            yield identifier

    def iter_records(self) -> Iterator[T]:
        """Yield every persisted payload whose identity matches the key it is filed under.

        Streams each payload straight from
        :meth:`adapters.persistence.storage.sql.secure_objects.SecureObjectRepository.list_records`
        without buffering the whole namespace or sorting it in memory. Order
        is storage-defined (the ``object_key`` digest order), not the
        natural-id order; a caller that needs a specific order sorts the
        result itself.

        Parses each row's decrypted payload bytes directly from
        ``list_records`` rather than routing through :meth:`load`.  The SQL
        ``WHERE object_key = ?`` lookup inside :meth:`load` cannot
        match the stored ciphertext when ``object_key`` is an
        randomized ciphertext column (AES-256-GCM uses a random nonce, so
        the bind-parameter ciphertext differs from the stored ciphertext
        every time).  Iterating directly over the decrypted rows is the
        correct pattern for full-scan enumeration.

        Verification is the DEFAULT, not an opt-in a caller must remember: a
        scan that filters on payload fields trusts each record to describe the
        key it is stored under, and the callers most exposed to that -- window
        counts, carry-forward reads, reconciliation history -- are the ones
        least able to notice a foreign row. An opt-in variant only protects the
        callers that already suspected the problem.

        Raises:
            SecureObjectRowIdentityError: A row's payload rebuilds a different
                natural id than the key it is filed under.
        """
        for _identifier, payload in self._iter_identified_payloads():
            yield payload

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _envelope_cls(self) -> type[Envelope[T]]:
        """Return the parameterised ``Envelope[payload_type]`` class.

        Delegates to :meth:`Envelope.for_payload_type` which encapsulates the
        typed generic parameterisation for this repository's concrete ``T``.
        """
        return parameterized_envelope_type(self.payload_model())


__all__ = ["SecureBoundRepository"]
