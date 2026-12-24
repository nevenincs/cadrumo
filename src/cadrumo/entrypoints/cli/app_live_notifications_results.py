"""Typed JSON transport schemas for the live notifications service.

Core types:
:class:`~cadrumo.core.json_contract.OutputSchema`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import NonNegativeInt

from ...core.identity.aeat_certificado import AeatCertificadoId
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import SnapshotId
from ...core.json_contract import OutputSchema
from ...core.text_bounds import NonEmptyStr, PositiveCount


class NotificationRowPayload(OutputSchema):
    """One DEHú notification row in a viewed persisted snapshot.

    Mirrors :class:`RemoteNotification` rows stored inside
    :class:`PersistedNotificationsSnapshot`.
    The payload is a CLI projection of already-captured evidence; rendering it
    does not acknowledge, mark, or mutate a notification in AEAT.
    """

    certificado_id: AeatCertificadoId
    tipo: str
    concepto: str
    titular_nif: str
    titular_nombre: str
    destinatario_nif: str
    destinatario_nombre: str
    fecha_emision: str
    fecha_notificacion: str | None
    modo_notificacion: str | None
    leida: bool | None
    source_url: str
    mode: str


class NotificationSnapshotListingPayload(OutputSchema):
    """Summary row for one persisted DEHu notification snapshot.

    Used by :class:`NotificationsListResult` to expose the bucket snapshot id,
    capture timestamp, and row count returned by
    :class:`NotificationsService` without expanding the underlying
    :class:`NotificationRowPayload` records.
    """

    snapshot_id: SnapshotId
    captured_at: datetime
    row_count: NonNegativeInt


class NotificationsCaptureResult(OutputSchema):
    """Typed result for a persisted DEHu notification pull.

    The pull command performs the live read before this schema is built; the
    payload records the bucket-scoped :class:`PersistedNotificationsSnapshot`
    written by :class:`NotificationsService`, not an AEAT-side write or
    acknowledgement.
    """

    bucket_id: BucketId
    snapshot_id: SnapshotId
    captured_at: datetime
    persisted_at: datetime
    row_count: NonNegativeInt
    #: How many messages AEAT says it lists; ``None`` when it does not say.
    listed_at_aeat: NonNegativeInt | None
    source_url: NonEmptyStr
    documents_stored: NonNegativeInt
    documents_already_held: NonNegativeInt
    documents_not_read: NonNegativeInt
    documents_failed: list[AeatCertificadoId]


class NotificationsListResult(OutputSchema):
    """Typed listing of persisted DEHu notification snapshots, newest first.

    ``items`` contains the :class:`NotificationSnapshotListingPayload`
    summaries of the rows read; ``next_cursor`` continues after them and is
    ``None`` after the last row. Message detail stays on
    :class:`NotificationsViewResult`.
    """

    bucket_id: BucketId
    items: list[NotificationSnapshotListingPayload]
    next_cursor: str | None


class NotificationsViewResult(OutputSchema):
    """Typed detail view for one persisted DEHu notification snapshot.

    The command resolves a stored snapshot through
    :class:`NotificationsService` ``show`` and expands its
    :class:`PersistedNotificationsSnapshot` rows as
    :class:`NotificationRowPayload` records. It is a bucket read, not a remote
    notification-state mutation.
    """

    bucket_id: BucketId
    snapshot_id: SnapshotId
    captured_at: datetime
    source_url: NonEmptyStr
    row_count: NonNegativeInt
    rows: list[NotificationRowPayload]


class NotificationsLatestResult(OutputSchema):
    """Typed newest-snapshot response for DEHu notifications.

    ``snapshot_id`` is ``None`` when the bucket has no captured notification
    snapshot from :class:`NotificationsService` ``latest``; in that empty case
    every :class:`PersistedNotificationsSnapshot`-derived field is also
    ``None`` so JSON clients can keep one stable schema for present and absent
    data.
    """

    bucket_id: BucketId
    snapshot_id: SnapshotId | None
    captured_at: datetime | None = None
    source_url: str | None = None
    row_count: NonNegativeInt | None = None


class NotificationDocumentPayload(OutputSchema):
    """Shared projection of one stored :class:`NotificationDocumentRecord`.

    The bytes themselves never appear here and never will: they live in the
    encrypted attachment store, and this payload carries their content address
    and digest so an operator can tie the record to the exact custody bytes
    without the document leaving secure storage.
    """

    bucket_id: BucketId
    certificado_id: AeatCertificadoId
    attachment_id: ContentDigest
    document_sha256: ContentDigest
    byte_size: PositiveCount
    source_url: NonEmptyStr
    fetched_at: datetime
    mode: Literal["read"] = "read"


class NotificationDocumentPullResult(NotificationDocumentPayload):
    """Typed result for one guarded notification-document fetch.

    ``already_in_custody`` is the idempotency outcome: a retry against a
    certificado already held stores nothing and returns the row that was there,
    which is otherwise indistinguishable from a first store. It is result data
    rather than a diagnostic — the matching operator-facing advisory rides the
    envelope's ``notices`` channel — and a script routing on retries needs the
    field, not the prose.
    """

    already_in_custody: bool


class NotificationDocumentViewResult(NotificationDocumentPayload):
    """Typed read-back of one stored notification document.

    Resolved entirely from bucket-local encrypted custody through
    :class:`NotificationDocumentService`. The verb that emits this contacts
    AEAT not at all, so it can never be the act that serves a notification.
    """


class NotificationDocumentHistoryEntry(OutputSchema):
    """One stored notification document."""

    certificado_id: AeatCertificadoId
    fetched_at: datetime
    byte_size: PositiveCount
    document_sha256: ContentDigest


class NotificationDocumentHistoryResult(OutputSchema):
    """Every notification document this profile holds, newest fetch first."""

    bucket_id: BucketId
    count: NonNegativeInt
    documents: list[NotificationDocumentHistoryEntry]


__all__ = [
    "NotificationDocumentHistoryEntry",
    "NotificationDocumentHistoryResult",
    "NotificationDocumentPayload",
    "NotificationDocumentPullResult",
    "NotificationDocumentViewResult",
    "NotificationRowPayload",
    "NotificationSnapshotListingPayload",
    "NotificationsCaptureResult",
    "NotificationsLatestResult",
    "NotificationsListResult",
    "NotificationsViewResult",
]
