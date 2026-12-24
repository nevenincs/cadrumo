"""Encrypted custody of what the person accepted before opening an unread AEAT message."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ....application.live.errors import LiveApplicationInputError
from ....application.live.notification_openings import (
    NotificationOpeningNotFoundError,
    NotificationOpeningRecord,
    notification_opening_object_key,
)
from ..storage.runtime_repository import secure_object_repository_for_bucket
from ..storage.secure_object_namespaces import LIVE_NOTIFICATION_OPENING_NAMESPACE
from .snapshots import SecureSnapshotRepository

if TYPE_CHECKING:
    from ....core.config import Settings


def notification_opening_repository(
    bucket_id: str, settings: Settings
) -> SecureSnapshotRepository[NotificationOpeningRecord]:
    """Return the secure repository holding one bucket's acceptances."""
    return SecureSnapshotRepository(
        bucket_id=bucket_id,
        payload_model=NotificationOpeningRecord,
        namespace_definition=LIVE_NOTIFICATION_OPENING_NAMESPACE,
        object_key=notification_opening_object_key,
        not_found_factory=lambda certificado_id: NotificationOpeningNotFoundError(
            translated_message="application.live.notifications.errors.opening_not_found",
            context={"certificado_id": certificado_id},
        ),
        ambiguous_prefix_factory=lambda certificado_id, full_ids: NotificationOpeningNotFoundError(
            translated_message="application.live.notifications.errors.document_prefix_ambiguous",
            context={"certificado_id": certificado_id, "match_count": len(full_ids)},
        ),
        domain_label="notification-opening",
        input_error_cls=LiveApplicationInputError,
        objects=secure_object_repository_for_bucket(bucket_id, settings),
    )


__all__ = ["notification_opening_repository"]
