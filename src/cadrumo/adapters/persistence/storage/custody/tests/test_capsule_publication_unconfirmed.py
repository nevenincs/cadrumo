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
    profile_custody_publication_unconfirmed,
    rename_profile_custody_capsule_for_deletion,
)
from cadrumo.adapters.persistence.storage.custody.errors import ProfileCustodyRecordError
from cadrumo.adapters.persistence.storage.custody.sentinel import create_profile_custody_sentinel
from cadrumo.adapters.persistence.storage.tests.registered_bucket import registration_envelope
from cadrumo.application.user_profile.custody_repository import ProfileCustodyTransactionRepository
from cadrumo.application.user_profile.custody_service import ProfileCustodyTransactionService
from cadrumo.application.user_profile.custody_transactions import (
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionReceipt,
    ProfileCustodyTransactionState,
)
from cadrumo.application.user_profile.profile_pointer import active_profile_pointer_transaction
from cadrumo.application.user_profile.profile_repository import CommittedProfileRepository
from cadrumo.application.user_profile.profile_summary import profile_listing, summary_inventory
from cadrumo.core.profile_publication import ProfilePublicationKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_PROFILE_ID = UUID("6d0f3f4e-2b1c-4f7a-9a51-0c7e2d9b8a13")
_INSTANT = datetime.fromtimestamp(1_786_000_000, tz=UTC)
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


def _journal(root: Path, transaction_id: UUID) -> ProfileCustodyTransactionJournal:
    return ProfileCustodyTransactionRepository(root=root).load_journal(transaction_id)


def _create(root: Path, transaction_id: UUID) -> ProfileCustodyTransactionReceipt:
    envelope = registration_envelope(_PROFILE_ID)
    return ProfileCustodyTransactionService(root=root).create_capsule(
        profile_id=_PROFILE_ID,
        password_envelope=envelope,
        sentinel=create_profile_custody_sentinel(envelope=envelope, dek=bytes(range(32))),
        data_files={"state/payload.bin": b"encrypted-local-data"},
        label=_LABEL,
        publication_kind=ProfilePublicationKind.ENROLL,
        transaction_id=transaction_id,
        now=_INSTANT,
    )


def _summary_flag(root: Path) -> bool:
    (summary,) = summary_inventory(root=root).summaries
    return summary.publication_unconfirmed


def test_a_failed_fence_completes_the_create_and_reports_durability_unconfirmed(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = uuid4()

    receipt = _create(tmp_path, transaction_id)

    assert len(fence.calls) == 1
    assert receipt.pointer_published is True
    assert receipt.publication_unconfirmed is True
    journal = _journal(tmp_path, transaction_id)
    assert journal.state is ProfileCustodyTransactionState.COMPLETE
    assert journal.publication_unconfirmed is True
    assert _pointer(tmp_path) == str(_PROFILE_ID)
    assert list_current_profile_custody_capsule_ids(root=tmp_path) == (_PROFILE_ID,)
    assert load_committed_profile_custody_label_record(_PROFILE_ID, root=tmp_path).label == _LABEL


def test_the_profile_listing_shows_the_unconfirmed_state(tmp_path: Path, fence: _Fence) -> None:
    _create(tmp_path, uuid4())

    assert _summary_flag(tmp_path) is True
    result = profile_listing(root=tmp_path).result()
    (row,) = result.profiles
    assert row.publication_unconfirmed is True


def test_a_confirmed_create_carries_no_unconfirmed_state(tmp_path: Path, fence: _Fence) -> None:
    fence.failing = False
    transaction_id = uuid4()

    receipt = _create(tmp_path, transaction_id)

    assert receipt.publication_unconfirmed is False
    assert _journal(tmp_path, transaction_id).publication_unconfirmed is False
    assert _summary_flag(tmp_path) is False
    assert all(not row.publication_unconfirmed for row in profile_listing(root=tmp_path).result().profiles)


def test_opening_the_profile_fences_again_and_clears_the_state(tmp_path: Path, fence: _Fence) -> None:
    transaction_id = uuid4()
    _create(tmp_path, transaction_id)
    fence.failing = False

    view = CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)

    assert view.publication_unconfirmed is False
    assert len(fence.calls) == 2
    journal = _journal(tmp_path, transaction_id)
    assert journal.publication_unconfirmed is False
    assert journal.state is ProfileCustodyTransactionState.COMPLETE
    assert _summary_flag(tmp_path) is False

    CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)
    assert len(fence.calls) == 2


def test_opening_the_profile_while_the_fence_still_fails_keeps_it_readable_and_unconfirmed(
    tmp_path: Path, fence: _Fence
) -> None:
    transaction_id = uuid4()
    _create(tmp_path, transaction_id)

    view = CommittedProfileRepository(root=tmp_path).load(_PROFILE_ID)

    assert view.label == _LABEL
    assert view.publication_unconfirmed is True
    assert len(fence.calls) == 2
    assert _journal(tmp_path, transaction_id).publication_unconfirmed is True
    assert _summary_flag(tmp_path) is True


def test_deleting_an_unconfirmed_capsule_leaves_no_unconfirmed_state(tmp_path: Path, fence: _Fence) -> None:
    _create(tmp_path, uuid4())

    rename_profile_custody_capsule_for_deletion(profile_id=_PROFILE_ID, transaction_id=uuid4(), root=tmp_path)

    assert profile_custody_publication_unconfirmed(_PROFILE_ID, root=tmp_path) is False
    assert summary_inventory(root=tmp_path).summaries == ()
