"""A capsule whose publishing rename succeeded but whose durability fence failed.

The rename is real and so is the capsule it publishes; only the platform fence
after it is replaced, by one that fails the way a disk refusing the flush does.
The fence is replaced at the one seam both the POSIX and the Windows publication
paths call after their rename, so these tests drive the platform this host runs;
the other platform's rename needs its own host.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.storage.custody import capsule
from cadrumo.adapters.persistence.storage.custody.capsule import (
    list_current_profile_custody_capsule_ids,
    load_committed_profile_custody_label_record,
    profile_custody_staging_path,
)
from cadrumo.adapters.persistence.storage.custody.errors import ProfileCustodyRecordError
from cadrumo.adapters.persistence.storage.custody.sentinel import create_profile_custody_sentinel
from cadrumo.adapters.persistence.storage.tests.registered_bucket import registration_envelope
from cadrumo.application.user_profile.custody_crypto_contracts import ProfileCustodyPublicationUnconfirmedError
from cadrumo.application.user_profile.custody_repository import ProfileCustodyTransactionRepository
from cadrumo.application.user_profile.custody_service import ProfileCustodyTransactionService
from cadrumo.application.user_profile.custody_transactions import ProfileCustodyTransactionState
from cadrumo.application.user_profile.profile_pointer import active_profile_pointer_transaction
from cadrumo.application.user_profile.profile_repository import CommittedProfileRepository
from cadrumo.core.profile_publication import ProfilePublicationKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_PROFILE_ID = UUID("6d0f3f4e-2b1c-4f7a-9a51-0c7e2d9b8a13")
_INSTANT = datetime(2026, 8, 13, 12, 34, 56, tzinfo=UTC)
_LABEL = "Unfenced operator"


class _Fence:
    """Stands in for the platform fence: fails while told to, else runs the real one."""

    def __init__(self, real: Callable[[Path], None]) -> None:
        self._real = real
        self.failing = True
        self.calls: list[Path] = []

    def __call__(self, destination: Path) -> None:
        self.calls.append(destination)
        if self.failing:
            raise ProfileCustodyRecordError("published profile capsule commit durability fence failed")
        self._real(destination)


@pytest.fixture
def fence(monkeypatch: pytest.MonkeyPatch) -> _Fence:
    replacement = _Fence(capsule.fence_published_capsule)
    monkeypatch.setattr(capsule, "fence_published_capsule", replacement)
    return replacement


def _pointer(root: Path) -> str | None:
    with active_profile_pointer_transaction(root) as transaction:
        return transaction.read().bucket_id


def _create(root: Path, transaction_id: UUID) -> None:
    envelope = registration_envelope(_PROFILE_ID)
    ProfileCustodyTransactionService(root=root).create_capsule(
        profile_id=_PROFILE_ID,
        password_envelope=envelope,
        sentinel=create_profile_custody_sentinel(envelope=envelope, dek=bytes(range(32))),
        data_files={"state/payload.bin": b"encrypted-local-data"},
        label=_LABEL,
        publication_kind=ProfilePublicationKind.ENROLL,
        transaction_id=transaction_id,
        now=_INSTANT,
    )


def _state(root: Path, transaction_id: UUID) -> ProfileCustodyTransactionState:
    return ProfileCustodyTransactionRepository(root=root).load_journal(transaction_id).state


def _create_unconfirmed(root: Path, fence: _Fence) -> UUID:
    transaction_id = uuid4()
    with pytest.raises(ProfileCustodyPublicationUnconfirmedError):
        _create(root, transaction_id)
    assert len(fence.calls) == 1
    return transaction_id


def test_a_failed_fence_reports_the_unconfirmed_state_and_keeps_the_capsule(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = _create_unconfirmed(tmp_path, fence)

    assert _state(tmp_path, transaction_id) is ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED
    assert list_current_profile_custody_capsule_ids(root=tmp_path) == (_PROFILE_ID,)
    assert load_committed_profile_custody_label_record(_PROFILE_ID, root=tmp_path).label == _LABEL
    assert not profile_custody_staging_path(
        profile_id=_PROFILE_ID, transaction_id=transaction_id, root=tmp_path
    ).exists()
    assert _pointer(tmp_path) is None


def test_recovery_fences_again_then_finishes_the_create(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = _create_unconfirmed(tmp_path, fence)
    fence.failing = False

    receipt = ProfileCustodyTransactionService(root=tmp_path).recover_create(transaction_id, now=_INSTANT)

    assert receipt is not None
    assert receipt.pointer_published is True
    assert len(fence.calls) == 2
    assert _state(tmp_path, transaction_id) is ProfileCustodyTransactionState.COMPLETE
    assert _pointer(tmp_path) == str(_PROFILE_ID)


def test_recovery_keeps_the_capsule_and_the_state_while_the_fence_still_fails(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = _create_unconfirmed(tmp_path, fence)

    with pytest.raises(ProfileCustodyPublicationUnconfirmedError):
        ProfileCustodyTransactionService(root=tmp_path).recover_create(transaction_id, now=_INSTANT)

    assert len(fence.calls) == 2
    assert _state(tmp_path, transaction_id) is ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED
    assert list_current_profile_custody_capsule_ids(root=tmp_path) == (_PROFILE_ID,)
    assert _pointer(tmp_path) is None


def test_opening_the_profile_fences_again_and_clears_the_state(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = _create_unconfirmed(tmp_path, fence)
    fence.failing = False

    view = CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)

    assert view.label == _LABEL
    assert len(fence.calls) == 2
    assert _state(tmp_path, transaction_id) is ProfileCustodyTransactionState.CAPSULE_PUBLISHED

    CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)
    assert len(fence.calls) == 2


def test_opening_the_profile_while_the_fence_still_fails_keeps_it_readable_and_unconfirmed(
    tmp_path: Path, fence: _Fence
) -> None:
    transaction_id = _create_unconfirmed(tmp_path, fence)

    view = CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)

    assert view.label == _LABEL
    assert len(fence.calls) == 2
    assert _state(tmp_path, transaction_id) is ProfileCustodyTransactionState.CAPSULE_PUBLICATION_UNCONFIRMED
    assert list_current_profile_custody_capsule_ids(root=tmp_path) == (_PROFILE_ID,)
