"""Encrypted persistence for modelo reconciliation records and audit events.

Each record is written with two keyed lookups, one naming every reconciliation
of the profile and one naming its work unit's, so a history page reads only
the lookup's routes, newest first, and the records of the page; the count of
either is the one the store keeps. A lookup is an HMAC of its text, so no work
unit id is stored in it.

Core types:
:class:`~cadrumo.core.classification.policies.SensitivityClass`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import ClassVar, Final, override

from pydantic import BaseModel

from ....application.modelo.reconciliation_records import (
    ModeloReconciliationPersistencePort,
    ModeloReconciliationRecord,
)
from ....core.classification.policies import SensitivityClass
from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.secure_object_write import SecureObjectRoute, SecureObjectWrite
from ....domain.buckets.event import BucketEvent
from ..storage.envelope.secure_bound_repository import SecureBoundRepository
from ..storage.path_safety import safe_repository_id
from ..storage.secure_object_namespaces import MODELO_RECONCILIATION_RECORDS_NAMESPACE
from .buckets import BucketEventHistoryRepository
from .store_upgrade import ProfileStoreNeedsUpgradeError

_NAMESPACE: Final = MODELO_RECONCILIATION_RECORDS_NAMESPACE.namespace
#: Records rewritten per read while a store is adopted.
_ADOPTION_PAGE: Final = 500


def _lookup(bucket_id: str, work_unit_id: str | None) -> str:
    return json.dumps(["modelo-reconciliation", bucket_id, work_unit_id], separators=(",", ":"))


def _routes(record: ModeloReconciliationRecord) -> tuple[SecureObjectRoute, ...]:
    return tuple(
        SecureObjectRoute(lookup_key=_lookup(record.bucket_id, scope), value=record.bucket_event_id)
        for scope in (None, record.work_unit_id)
    )


def _ids_digest(ids: list[str]) -> str:
    return sha256_hex("\n".join(sorted(ids)).encode(UTF_8_ENCODING))


def modelo_reconciliation_record_key(*, work_unit_id: str, bucket_event_id: str) -> str:
    """Return the storage key for one reconciliation of one work unit.

    The event id keeps repeated reconciliations distinct and joins the encrypted
    detail row to the audit event co-written with it.
    """
    safe_repository_id(work_unit_id, context="work_unit_id")
    safe_repository_id(bucket_event_id, context="bucket_event_id")
    return f"modelo-reconciliation:{work_unit_id}:{bucket_event_id}"


class ModeloReconciliationRecordRepository(SecureBoundRepository[ModeloReconciliationRecord]):
    """Repository over encrypted SQL-backed reconciliation records."""

    namespace: ClassVar[str] = MODELO_RECONCILIATION_RECORDS_NAMESPACE.namespace
    sensitivity: ClassVar[SensitivityClass] = MODELO_RECONCILIATION_RECORDS_NAMESPACE.sensitivity
    schema_version: ClassVar[int] = MODELO_RECONCILIATION_RECORDS_NAMESPACE.schema_version
    payload_type: ClassVar[type[BaseModel]] = ModeloReconciliationRecord

    @override
    def extract_identifier(self, payload: ModeloReconciliationRecord) -> str:
        return modelo_reconciliation_record_key(
            work_unit_id=payload.work_unit_id,
            bucket_event_id=payload.bucket_event_id,
        )


class ModeloReconciliationPersistence(ModeloReconciliationPersistencePort):
    """Concrete atomic persistence for reconciliation detail and audit event."""

    @override
    def persist_with_event(self, record: ModeloReconciliationRecord, event: BucketEvent) -> None:
        event_repository = BucketEventHistoryRepository()
        objects = event_repository.secure_object_repository
        objects.save_many(
            (
                # The event is stored as an object of its own: nothing recorded is read or rewritten.
                event_repository.append_write((event,)),
                _record_write(ModeloReconciliationRecordRepository(objects=objects), record),
            ),
        )

    @override
    def iter_records(self) -> Iterator[ModeloReconciliationRecord]:
        yield from ModeloReconciliationRecordRepository().iter_records()

    @override
    def page_records(
        self, *, bucket_id: str, work_unit_id: str | None, before_route_id: int | None, limit: int
    ) -> tuple[tuple[int, ModeloReconciliationRecord], ...]:
        """Return at most ``limit`` records of the profile or of one work unit, newest first, with their route ids.

        Raises:
            ProfileStoreNeedsUpgradeError: A record has no lookups yet.
        """
        repository = ModeloReconciliationRecordRepository()
        _require_routes(repository, bucket_id)
        return repository.page_routed(_lookup(bucket_id, work_unit_id), before_route_id=before_route_id, limit=limit)

    @override
    def record_count(self, *, bucket_id: str, work_unit_id: str | None) -> int:
        """Return how many records the profile or one work unit holds, from the count the store keeps.

        Raises:
            ProfileStoreNeedsUpgradeError: A record has no lookups yet.
        """
        repository = ModeloReconciliationRecordRepository()
        _require_routes(repository, bucket_id)
        counted = repository.secure_object_repository.routed_row_count(_NAMESPACE, _lookup(bucket_id, work_unit_id))
        if counted is None:
            raise ProfileStoreNeedsUpgradeError(store="modelo-reconciliation")
        return counted


def _record_write(
    repository: ModeloReconciliationRecordRepository, record: ModeloReconciliationRecord
) -> SecureObjectWrite:
    return repository.to_secure_object_write(record).model_copy(update={"routes": _routes(record)})


def _require_routes(repository: ModeloReconciliationRecordRepository, bucket_id: str) -> None:
    objects = repository.secure_object_repository
    rows = objects.namespace_row_count(_NAMESPACE)
    routed = objects.routed_row_count(_NAMESPACE, _lookup(bucket_id, None))
    if rows is None or routed is None or rows != routed:
        raise ProfileStoreNeedsUpgradeError(store="modelo-reconciliation")


def adopt_modelo_reconciliation_routes(repository: ModeloReconciliationRecordRepository, bucket_id: str) -> None:
    """Give every stored reconciliation its lookups, once; a store holding them costs two keyed reads.

    The records are rewritten unchanged with their lookups in one unit of
    work, then the store must agree: every record found by the profile's
    lookup, by count and by digest of their event ids.

    Raises:
        ProfileStoreNeedsUpgradeError: The rewritten store does not agree.
    """
    objects = repository.secure_object_repository
    rows = objects.namespace_row_count(_NAMESPACE)
    routed = objects.routed_row_count(_NAMESPACE, _lookup(bucket_id, None))
    if rows is None or routed is None:
        raise ProfileStoreNeedsUpgradeError(store="modelo-reconciliation")
    if rows == routed:
        return
    records = tuple(repository.iter_records())
    if any(record.bucket_id != bucket_id for record in records):
        raise ProfileStoreNeedsUpgradeError(store="modelo-reconciliation")
    if records:
        objects.save_many(tuple(_record_write(repository, record) for record in records))
    served: list[str] = []
    before: int | None = None
    while page := repository.page_routed(_lookup(bucket_id, None), before_route_id=before, limit=_ADOPTION_PAGE):
        served.extend(record.bucket_event_id for _route_id, record in page)
        before = page[-1][0]
    stored = [record.bucket_event_id for record in records]
    if len(served) != len(stored) or _ids_digest(served) != _ids_digest(stored):
        raise ProfileStoreNeedsUpgradeError(store="modelo-reconciliation")


def build_modelo_reconciliation_persistence() -> ModeloReconciliationPersistencePort:
    """Construct the concrete reconciliation persistence adapter."""
    return ModeloReconciliationPersistence()


__all__ = [
    "ModeloReconciliationPersistence",
    "ModeloReconciliationRecordRepository",
    "adopt_modelo_reconciliation_routes",
    "build_modelo_reconciliation_persistence",
    "modelo_reconciliation_record_key",
]
