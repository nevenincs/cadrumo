"""Bring a test profile's event history to the layout a worker gives it when the profile is opened."""

from __future__ import annotations

from ...storage.runtime_repository import secure_object_repository_for_bucket
from ..buckets import BucketEventHistoryRepository


def adopt_event_history(bucket_id: str) -> None:
    """Give the store its maintained counts and every stored event its lookups."""
    objects = secure_object_repository_for_bucket(bucket_id)
    objects.adopt_row_layout()
    BucketEventHistoryRepository(objects=objects).adopt_stored_layout()


__all__ = ["adopt_event_history"]
