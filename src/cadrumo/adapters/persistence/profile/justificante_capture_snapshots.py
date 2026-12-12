"""The canonical secure repository for persisted justificante capture snapshots.

The live justificante commands write captures through it and the overview
calendar reads them back as filing evidence. One definition keeps the
namespace, object key and both lookup-refusal factories identical for the
writer and the reader.

Every capture is written with one keyed lookup naming its lifecycle state, so
the active captures are paged and counted from their lookup without reading a
superseded one. A store holds each capture's lookup exactly when the
namespace's row count equals the sum of its lifecycle lookups' counts; a store
whose rows arrived without them, carried in from another profile or written
before they existed, is brought to that state once when the profile is opened,
and refused by the reads until then.

Core types: :class:`~cadrumo.adapters.persistence.storage.envelope.contract.Envelope`,
:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
"""

from __future__ import annotations

from ....application.live.errors import LiveApplicationInputError
from ....application.live.justificante import (
    JustificanteCaptureSnapshot,
    JustificanteCaptureSnapshotNotFoundError,
    justificante_capture_snapshot_object_key,
)
from ....application.live.snapshot_base import SnapshotLifecycleState
from ....core.external_constants import UTF_8_ENCODING
from ....core.hashing import sha256_hex
from ....core.secure_object_write import SecureObjectRoute, SecureObjectWrite
from ..storage.envelope.contract import Envelope
from ..storage.secure_object_namespaces import LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE
from ..storage.sql.secure_object_writes import OBJECT_KEY_SELECT_CHUNK
from ..storage.sql.secure_objects import SecureObjectRepository
from .snapshots import SecureSnapshotRepository
from .store_upgrade import ProfileStoreNeedsUpgradeError

_NAMESPACE = LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE.namespace


def justificante_capture_snapshot_repository(
    bucket_id: str,
    *,
    objects: SecureObjectRepository,
) -> SecureSnapshotRepository[JustificanteCaptureSnapshot]:
    """Return the secure repository holding one bucket's justificante captures.

    Parameter types: ``objects``
    (:class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`).
    """
    return SecureSnapshotRepository(
        bucket_id=bucket_id,
        payload_model=JustificanteCaptureSnapshot,
        namespace_definition=LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE,
        object_key=justificante_capture_snapshot_object_key,
        not_found_factory=lambda snapshot_id: JustificanteCaptureSnapshotNotFoundError(
            translated_message="application.live.justificante.errors.snapshot_not_found",
            context={"snapshot_id": snapshot_id},
        ),
        ambiguous_prefix_factory=lambda snapshot_id, full_ids: JustificanteCaptureSnapshotNotFoundError(
            translated_message="application.live.justificante.errors.snapshot_prefix_ambiguous",
            context={"snapshot_id": snapshot_id, "match_count": len(full_ids)},
        ),
        domain_label="justificante capture",
        input_error_cls=LiveApplicationInputError,
        objects=objects,
    )


def _lifecycle_lookup(bucket_id: str, state: SnapshotLifecycleState) -> str:
    return f"live-justificante:{bucket_id}:lifecycle:{state.value}"


def justificante_capture_write(bucket_id: str, snapshot: JustificanteCaptureSnapshot) -> SecureObjectWrite:
    """Return the encrypted write of ``snapshot``, with the lookup naming its lifecycle state.

    The envelope is stamped with the capture time, not the write time. The
    lookup replaces the capture's earlier one in the same transaction, so a
    demoted capture leaves the active lookup as it is written.
    """
    envelope = Envelope[JustificanteCaptureSnapshot](
        schema_version=LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE.schema_version,
        written_at=snapshot.captured_at,
        classification=LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE.sensitivity,
        payload=snapshot,
    )
    lookup = _lifecycle_lookup(bucket_id, snapshot.state)
    return SecureObjectWrite(
        namespace=_NAMESPACE,
        object_key=justificante_capture_snapshot_object_key(bucket_id, snapshot.snapshot_id),
        classification=LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE.sensitivity,
        schema_version=LIVE_JUSTIFICANTE_CAPTURE_SNAPSHOT_NAMESPACE.schema_version,
        written_at=envelope.written_at,
        payload=envelope.model_dump_json().encode(UTF_8_ENCODING),
        routes=(SecureObjectRoute(lookup_key=lookup, value=snapshot.snapshot_id),),
    )


def _lifecycle_counts(objects: SecureObjectRepository, bucket_id: str) -> tuple[int | None, int | None]:
    """Return the namespace's row count and the sum of its lifecycle lookups' counts, ``None`` while unkept."""
    rows = objects.namespace_row_count(_NAMESPACE)
    counts = [
        objects.routed_row_count(_NAMESPACE, _lifecycle_lookup(bucket_id, state)) for state in SnapshotLifecycleState
    ]
    routed = None if any(count is None for count in counts) else sum(count for count in counts if count is not None)
    return rows, routed


def _require_lifecycle_routes(objects: SecureObjectRepository, bucket_id: str) -> None:
    rows, routed = _lifecycle_counts(objects, bucket_id)
    if rows is None or routed is None or rows != routed:
        raise ProfileStoreNeedsUpgradeError(store="justificante")


def page_active_justificante_captures(
    objects: SecureObjectRepository, bucket_id: str, *, before_route_id: int | None, limit: int
) -> tuple[tuple[int, JustificanteCaptureSnapshot], ...]:
    """Return at most ``limit`` active captures stored before ``before_route_id``, newest first, with their route ids.

    Only the page's captures are read; a superseded or discarded capture costs
    nothing.

    Args:
        objects: The profile's :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
        bucket_id: The profile whose captures are paged.
        before_route_id: The route id of the last capture already served, or ``None`` for the newest.
        limit: The most captures to return.

    Raises:
        ProfileStoreNeedsUpgradeError: A capture has no lifecycle lookup yet.
    """
    _require_lifecycle_routes(objects, bucket_id)
    return justificante_capture_snapshot_repository(bucket_id, objects=objects).page_routed_snapshots(
        _lifecycle_lookup(bucket_id, SnapshotLifecycleState.ACTIVE), before_route_id=before_route_id, limit=limit
    )


def active_justificante_capture_count(objects: SecureObjectRepository, bucket_id: str) -> int:
    """Return how many active captures are stored, from the maintained count of their lookup.

    Args:
        objects: The profile's :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
        bucket_id: The profile whose captures are counted.

    Raises:
        ProfileStoreNeedsUpgradeError: A capture has no lifecycle lookup yet.
    """
    _require_lifecycle_routes(objects, bucket_id)
    counted = objects.routed_row_count(_NAMESPACE, _lifecycle_lookup(bucket_id, SnapshotLifecycleState.ACTIVE))
    if counted is None:
        raise ProfileStoreNeedsUpgradeError(store="justificante")
    return counted


def _identity_digest(snapshot_ids: list[str]) -> str:
    return sha256_hex("\n".join(sorted(snapshot_ids)).encode(UTF_8_ENCODING))


def adopt_justificante_lifecycle_routes(objects: SecureObjectRepository, bucket_id: str) -> None:
    """Give every stored capture its lifecycle lookup, once; a store holding them costs a few keyed reads.

    The captures are rewritten unchanged with their lookups in one unit of
    work, then the counts must agree: every row routed, and the active lookup
    naming exactly the active captures by count and by digest of their ids.

    Args:
        objects: The profile's :class:`~cadrumo.adapters.persistence.storage.sql.secure_objects.SecureObjectRepository`.
        bucket_id: The profile whose captures are adopted.

    Raises:
        ProfileStoreNeedsUpgradeError: The rewritten store does not agree.
    """
    rows, routed = _lifecycle_counts(objects, bucket_id)
    if rows is None or routed is None:
        raise ProfileStoreNeedsUpgradeError(store="justificante")
    if rows == routed:
        return
    repository = justificante_capture_snapshot_repository(bucket_id, objects=objects)
    snapshots = repository.list_snapshots()
    if snapshots:
        objects.save_many(tuple(justificante_capture_write(bucket_id, snapshot) for snapshot in snapshots))
    active = [snapshot.snapshot_id for snapshot in snapshots if snapshot.state is SnapshotLifecycleState.ACTIVE]
    served = [snapshot.snapshot_id for _route_id, snapshot in _all_active(objects, bucket_id)]
    rows, routed = _lifecycle_counts(objects, bucket_id)
    if rows != routed or rows != len(snapshots) or _identity_digest(served) != _identity_digest(active):
        raise ProfileStoreNeedsUpgradeError(store="justificante")


def _all_active(objects: SecureObjectRepository, bucket_id: str) -> list[tuple[int, JustificanteCaptureSnapshot]]:
    served: list[tuple[int, JustificanteCaptureSnapshot]] = []
    before: int | None = None
    while page := page_active_justificante_captures(
        objects, bucket_id, before_route_id=before, limit=OBJECT_KEY_SELECT_CHUNK
    ):
        served.extend(page)
        before = page[-1][0]
    return served


__all__ = [
    "active_justificante_capture_count",
    "adopt_justificante_lifecycle_routes",
    "justificante_capture_snapshot_repository",
    "justificante_capture_write",
    "page_active_justificante_captures",
]
