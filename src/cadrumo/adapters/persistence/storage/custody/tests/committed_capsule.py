"""Publish a committed capsule for tests through the production stage-then-rename path."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from uuid import UUID

from cadrumo.adapters.persistence.storage.custody.capsule import (
    publish_staged_profile_custody_capsule,
    stage_profile_custody_capsule,
)
from cadrumo.adapters.persistence.storage.custody.records import ProfileCustodyEnvelope
from cadrumo.adapters.persistence.storage.custody.sentinel_contract import ProfileCustodySentinelRecord
from cadrumo.core.config import Settings
from cadrumo.core.profile_publication import ProfilePublicationKindValue


def publish_committed_profile_custody_capsule(
    *,
    profile_id: UUID,
    transaction_id: UUID,
    publication_kind: ProfilePublicationKindValue,
    password_envelope: ProfileCustodyEnvelope,
    sentinel: ProfileCustodySentinelRecord,
    data_files: Mapping[str, bytes],
    settings: Settings | None = None,
    root: Path | None = None,
    published_at: datetime | None = None,
    stage_initializer: Callable[[Path], None] | None = None,
) -> Path:
    """Stage the capsule, then publish it with the sole rename, as a create transaction does."""
    stage_profile_custody_capsule(
        profile_id=profile_id,
        transaction_id=transaction_id,
        publication_kind=publication_kind,
        password_envelope=password_envelope,
        sentinel=sentinel,
        data_files=data_files,
        settings=settings,
        root=root,
        published_at=published_at,
        stage_initializer=stage_initializer,
    )
    return publish_staged_profile_custody_capsule(
        profile_id=profile_id,
        transaction_id=transaction_id,
        settings=settings,
        root=root,
    )
