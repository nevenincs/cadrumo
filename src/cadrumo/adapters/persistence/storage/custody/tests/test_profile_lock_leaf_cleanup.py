"""Per-profile custody lock leaves do not outlive their profile."""

from __future__ import annotations

from datetime import UTC, datetime
from multiprocessing import get_context
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody.capsule_records import ProfileCustodyCapsuleLabel
from cadrumo.adapters.persistence.storage.custody.sentinel import create_profile_custody_sentinel
from cadrumo.adapters.persistence.storage.custody.tests.committed_capsule import (
    publish_committed_profile_custody_capsule,
)
from cadrumo.adapters.persistence.storage.tests.registered_bucket import registration_envelope
from cadrumo.application.evidence.profile_legal_hold import LegalHoldCaseAuthority
from cadrumo.application.filing.retention import FilingRetentionAuthority
from cadrumo.application.user_profile.custody_repository import (
    profile_custody_transaction_lock,
    sweep_released_profile_custody_locks,
)
from cadrumo.application.user_profile.custody_service import ProfileCustodyTransactionService
from cadrumo.core.config import Settings
from cadrumo.core.profile_publication import ProfilePublicationKind
from cadrumo.core.storage_taxonomy import StorageCategory
from cadrumo.core.storage_taxonomy_locations import storage_location
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.tests.process_results import receive_process_result

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_DELETED = UUID("6f1c2a4e-0b9d-4c55-9a51-3d8e1f2b7c10")
_LIVE = UUID("8a2d4e6f-1c3b-4d5e-8f70-9a1b2c3d4e5f")
_ORPHAN = UUID("0d4c3b2a-9e8f-4a7b-b6c5-d4e3f2a1b0c9")
_SUPPORT = published_supported_filing_years()
assert _SUPPORT is not None
_INSTANT = datetime(max(_SUPPORT.years), 8, 13, 12, 34, 56, tzinfo=UTC)


def _buckets(root: Path) -> Path:
    return root / storage_location(StorageCategory.BUCKETS).relative_path()


def _lock_leaf(root: Path, profile_id: UUID) -> Path:
    return _buckets(root) / f".profile-custody-{profile_id}.lock"


def _lock_leaves(root: Path) -> set[str]:
    return {path.name for path in _buckets(root).glob(".profile-custody-*.lock")}


def _publish_capsule(root: Path, profile_id: UUID) -> Path:
    envelope = registration_envelope(profile_id)
    return publish_committed_profile_custody_capsule(
        profile_id=profile_id,
        transaction_id=uuid4(),
        publication_kind=ProfilePublicationKind.ENROLL,
        password_envelope=envelope,
        sentinel=create_profile_custody_sentinel(envelope=envelope, dek=bytes(range(32))),
        data_files={
            "state/payload.bin": b"encrypted-local-data",
            "profile-label.v1.json": ProfileCustodyCapsuleLabel.create(
                profile_id=profile_id,
                label=f"label {profile_id.hex[:6]}",
            ).canonical_json_bytes(),
        },
        settings=Settings(cadrumo_storage_root=root),
        published_at=_INSTANT,
    )


def _clear_holds(root: Path, profile_id: UUID) -> None:
    LegalHoldCaseAuthority(root=root).record_open_case_snapshot(
        profile_id=profile_id, open_case_ids=(), observed_at=_INSTANT
    )
    FilingRetentionAuthority(root=root).record_filing_catalogue(profile_id=profile_id, records=(), observed_at=_INSTANT)


def _touch_lock(root: Path, profile_id: UUID) -> None:
    with profile_custody_transaction_lock(root, profile_id):
        pass


def _delete(root: Path, profile_id: UUID, *, authority_operation: PinnedAuthorityOperation) -> None:
    service = ProfileCustodyTransactionService(root=root)
    _clear_holds(root, profile_id)
    journal = service.prepare_delete(profile_id=profile_id, now=_INSTANT, authority_operation=authority_operation)
    service.execute_delete(
        service.confirmation_for(journal),
        now=_INSTANT,
        authority_operation=authority_operation,
    )


def _hold_profile_lock_leaf_in_sibling(leaf_text: str, release_event: Any, result_queue: Any) -> None:
    """Hold one lock leaf with the real lock primitive in another process, bypassing the root lock."""
    from cadrumo.adapters.persistence.storage.custody.filesystem import profile_custody_local_lock

    with profile_custody_local_lock(Path(leaf_text)):
        result_queue.put("locked")
        release_event.wait(30)


def test_delete_removes_its_profile_lock_leaf_and_keeps_a_live_one(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    _publish_capsule(tmp_path, _DELETED)
    _publish_capsule(tmp_path, _LIVE)
    _touch_lock(tmp_path, _LIVE)

    _delete(tmp_path, _DELETED, authority_operation=authority_operation)

    assert _lock_leaves(tmp_path) == {_lock_leaf(tmp_path, _LIVE).name}
    assert (_buckets(tmp_path) / str(_LIVE)).is_dir()


def test_sweep_removes_orphaned_leaves_and_spares_live_profiles_and_other_entries(tmp_path: Path) -> None:
    _publish_capsule(tmp_path, _LIVE)
    _touch_lock(tmp_path, _LIVE)
    _touch_lock(tmp_path, _ORPHAN)
    unrelated = _buckets(tmp_path) / ".profile-custody-not-a-uuid.lock"
    unrelated.write_bytes(b"")

    assert sweep_released_profile_custody_locks(tmp_path) == (_ORPHAN,)

    assert _lock_leaves(tmp_path) == {_lock_leaf(tmp_path, _LIVE).name, unrelated.name}
    assert sweep_released_profile_custody_locks(tmp_path) == ()


def test_sweep_never_removes_a_held_lock_leaf(tmp_path: Path) -> None:
    _touch_lock(tmp_path, _ORPHAN)
    leaf = _lock_leaf(tmp_path, _ORPHAN)
    context = get_context("spawn")
    release = context.Event()
    results = context.Queue()
    holder = context.Process(target=_hold_profile_lock_leaf_in_sibling, args=(str(leaf), release, results))
    holder.start()
    try:
        assert receive_process_result(results, owners=(holder,)) == "locked"

        assert sweep_released_profile_custody_locks(tmp_path) == ()
        assert leaf.is_file()
    finally:
        release.set()
        holder.join(30)
    assert holder.exitcode == 0

    assert sweep_released_profile_custody_locks(tmp_path) == (_ORPHAN,)
    assert not leaf.exists()
