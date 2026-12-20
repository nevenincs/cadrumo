"""Encrypted, content-addressed secure operands for durable operations.

Core types:
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import datetime

from pydantic import BaseModel, ValidationError

from ....application.operations.persistence.journal import serialize_operation_operand
from ....core.async_cleanup import await_cancellation_complete
from ....core.classification.policies import AtRestTreatment, SensitivityClass, default_policy_for
from ....core.hashing import sha256_hex
from ....core.identity.digest import ContentDigest
from ....core.time.utc import validate_utc_aware
from ..storage.errors import RepositoryError
from ..storage.runtime_repository import secure_object_repository_for_active_bucket
from ..storage.secure_object_namespaces import OPERATION_SECURE_REFERENCE_NAMESPACE, SecureObjectNamespaceDefinition
from ..storage.sql.secure_objects import SecureObjectRepository

_SECURE_REFERENCE_SCHEMA_VERSION = 1
_CONTENT_DIGEST_OBJECT_KEY_GRAMMAR = "{content_digest}"
_PERMITTED_SENSITIVITIES = frozenset(
    (SensitivityClass.IDENTITY, SensitivityClass.FINANCIAL, SensitivityClass.AUDIT),
)


def _refuse_other_version(_object_keys: tuple[str, ...]) -> None:
    raise RepositoryError("operation secure reference has an unsupported schema version")


class OperationSecureReferenceRepository:
    """Persist typed operation operands in an injected encrypted namespace.

    The journal carries only the SHA-256 content digest.  The corresponding
    serialized operand is encrypted by :class:`SecureObjectRepository`, which
    is injected by the caller that owns secure-storage routing and namespace
    registration.
    """

    def __init__(
        self,
        *,
        objects: SecureObjectRepository | None = None,
        objects_factory: Callable[[], SecureObjectRepository] | None = None,
        namespace: SecureObjectNamespaceDefinition,
    ) -> None:
        """Bind one encrypted object source to its registered operand namespace."""
        if objects is not None and objects_factory is not None:
            raise ValueError("operation secure references accept one repository source")
        if objects is None and objects_factory is None:
            raise ValueError("operation secure references require one repository source")
        self._validate_namespace(namespace)
        self._objects = objects
        self._objects_factory = objects_factory
        self._namespace = namespace

    def _repository(self) -> SecureObjectRepository:
        if self._objects is not None:
            return self._objects
        if self._objects_factory is None:
            raise ValueError("operation secure references require one repository source")
        return self._objects_factory()

    @staticmethod
    def _validate_namespace(namespace: SecureObjectNamespaceDefinition) -> None:
        if namespace.schema_version != _SECURE_REFERENCE_SCHEMA_VERSION:
            raise ValueError("operation secure-reference namespace must use schema version 1")
        if namespace.object_key_grammar != _CONTENT_DIGEST_OBJECT_KEY_GRAMMAR:
            raise ValueError("operation secure-reference namespace must be keyed by {content_digest}")
        if namespace.sensitivity not in _PERMITTED_SENSITIVITIES:
            raise ValueError("operation secure-reference namespace has unsuitable sensitivity")
        if default_policy_for(namespace.sensitivity).at_rest is not AtRestTreatment.CIPHERTEXT_REQUIRED:
            raise ValueError("operation secure-reference namespace must require ciphertext at rest")

    async def put(self, operand: BaseModel, *, written_at: datetime) -> ContentDigest:
        """Encrypt ``operand`` under its exact typed-content digest, off the awaiting loop."""
        validate_utc_aware(written_at)
        return await asyncio.to_thread(self._put, operand, written_at)

    async def put_serialized(self, payload: bytes, *, written_at: datetime) -> ContentDigest:
        """Encrypt an operand already in its stored form under the digest that names it."""
        validate_utc_aware(written_at)
        return await asyncio.to_thread(self._put_payload, payload, written_at)

    def _put(self, operand: BaseModel, written_at: datetime) -> ContentDigest:
        return self._put_payload(serialize_operation_operand(operand), written_at)

    def _put_payload(self, payload: bytes, written_at: datetime) -> ContentDigest:
        reference = sha256_hex(payload)
        objects = self._repository()
        if self._holds(objects, reference):
            return reference
        try:
            objects.save(
                namespace=self._namespace.namespace,
                object_key=reference,
                classification=self._namespace.sensitivity,
                schema_version=self._namespace.schema_version,
                written_at=written_at,
                payload=payload,
            )
        except RepositoryError:
            # Two submissions of the same content store the same operand: the
            # one that lost the insert finds the other's row and uses it.
            if not self._holds(objects, reference):
                raise
        return reference

    def _holds(self, objects: SecureObjectRepository, reference: ContentDigest) -> bool:
        """Whether the operand is stored under ``reference``, with the content that digest names."""
        existing = objects.load(
            self._namespace.namespace,
            reference,
            expected_class=self._namespace.sensitivity,
            max_supported_version=self._namespace.schema_version,
        )
        if existing is None:
            return False
        self._require_matching_digest(reference, existing.payload)
        return True

    async def resolve[OperandT: BaseModel](
        self,
        reference: ContentDigest,
        operand_type: type[OperandT],
    ) -> OperandT:
        """Load, re-hash, and strictly hydrate one typed secure operand, off the awaiting loop."""

        def resolve_operand() -> OperandT:
            return self._resolve(reference, operand_type)

        return await await_cancellation_complete(
            asyncio.to_thread(resolve_operand),
            task_name="operation-secure-reference-resolve",
        )

    async def resolve_if_held[OperandT: BaseModel](
        self,
        reference: ContentDigest,
        operand_type: type[OperandT],
    ) -> OperandT | None:
        """Resolve as :meth:`resolve` does, or ``None`` when this custody holds no operand at ``reference``.

        An operand this custody holds and cannot read still refuses, so a record
        another profile's custody owns is told from a damaged one of this profile's.
        """

        def resolve_operand() -> OperandT | None:
            payload = self._held_payload(reference)
            return None if payload is None else self._hydrate(payload, operand_type)

        return await await_cancellation_complete(
            asyncio.to_thread(resolve_operand),
            task_name="operation-secure-reference-resolve",
        )

    async def resolve_many_if_held[OperandT: BaseModel](
        self,
        references: Sequence[ContentDigest],
        operand_type: type[OperandT],
    ) -> tuple[dict[ContentDigest, OperandT], frozenset[ContentDigest]]:
        """Resolve each reference as :meth:`resolve_if_held` does, in one storage access.

        Returns the operands this custody holds by reference, and the
        references it holds and cannot read. A reference in neither is not
        held here.
        """

        def resolve_operands() -> tuple[dict[ContentDigest, OperandT], frozenset[ContentDigest]]:
            return self._resolve_many_if_held(tuple(dict.fromkeys(references)), operand_type)

        return await await_cancellation_complete(
            asyncio.to_thread(resolve_operands),
            task_name="operation-secure-reference-resolve",
        )

    def _resolve_many_if_held[OperandT: BaseModel](
        self, references: tuple[ContentDigest, ...], operand_type: type[OperandT]
    ) -> tuple[dict[ContentDigest, OperandT], frozenset[ContentDigest]]:
        held: dict[ContentDigest, OperandT] = {}
        unreadable: set[ContentDigest] = set()
        payloads: dict[ContentDigest, bytes] = {}
        try:
            records = tuple(
                self._repository().load_many_current(
                    self._namespace.namespace,
                    references,
                    expected_class=self._namespace.sensitivity,
                    current_version=self._namespace.schema_version,
                    refuse_legacy=_refuse_other_version,
                )
            )
        except RepositoryError:
            records = None
        if records is not None:
            payloads = {sha256_hex(record.payload): record.payload for record in records}
        if records is None or any(digest not in references for digest in payloads):
            # One row refused the batch, or one holds content its reference does not name:
            # each reference is then read on its own, so only the damaged one is reported.
            payloads = {}
            for reference in references:
                try:
                    payload = self._held_payload(reference)
                except RepositoryError:
                    unreadable.add(reference)
                    continue
                if payload is not None:
                    payloads[reference] = payload
        for reference, payload in payloads.items():
            try:
                held[reference] = self._hydrate(payload, operand_type)
            except RepositoryError:
                unreadable.add(reference)
        return held, frozenset(unreadable)

    def _resolve[OperandT: BaseModel](self, reference: ContentDigest, operand_type: type[OperandT]) -> OperandT:
        """Finish the fresh read and strict hydration before its caller releases custody."""
        payload = self._held_payload(reference)
        if payload is None:
            raise RepositoryError("operation secure reference is absent")
        return self._hydrate(payload, operand_type)

    @staticmethod
    def _hydrate[OperandT: BaseModel](payload: bytes, operand_type: type[OperandT]) -> OperandT:
        try:
            return operand_type.model_validate_json(payload, strict=True)
        except ValidationError as exc:
            raise RepositoryError("operation secure reference payload does not match requested operand type") from exc

    def _held_payload(self, reference: ContentDigest) -> bytes | None:
        record = self._repository().load(
            self._namespace.namespace,
            reference,
            expected_class=self._namespace.sensitivity,
            max_supported_version=self._namespace.schema_version,
        )
        if record is None:
            return None
        self._require_matching_digest(reference, record.payload)
        return record.payload

    @staticmethod
    def _require_matching_digest(reference: ContentDigest, payload: bytes) -> None:
        if sha256_hex(payload) != reference:
            raise RepositoryError("operation secure reference content digest mismatch")


def operation_secure_reference_repository(
    *,
    objects: SecureObjectRepository | None = None,
) -> OperationSecureReferenceRepository:
    """Bind explicit test storage or lazily resolve the live active profile.

    Core types:
    :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
    """
    return OperationSecureReferenceRepository(
        objects=objects,
        objects_factory=None if objects is not None else secure_object_repository_for_active_bucket,
        namespace=OPERATION_SECURE_REFERENCE_NAMESPACE,
    )


__all__ = [
    "OPERATION_SECURE_REFERENCE_NAMESPACE",
    "OperationSecureReferenceRepository",
    "operation_secure_reference_repository",
]
