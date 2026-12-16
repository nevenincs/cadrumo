"""A profile creation a crash stopped before publication is listed by the storage inventory and reclaimed on confirmation.

Each test stops a real registration at a step boundary, as a crash would, and
reads the result through the real storage inventory and reclaim. A stage whose
create stopped before the publishing rename is offered and, only once the
operator confirms, removed with its journal. A stage whose custody lock is held
is not offered, and a create whose capsule was published is never offered: its
journal can still read ``STAGE_VERIFIED``, but the capsule is a profile. Real
capsules, real Argon2id through the supervised worker; the only substitution is
the interruption itself.
"""

from __future__ import annotations

import contextvars
import os
import threading
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.adapters.persistence.storage.tests.profile_session_setup import reset_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.storage_management.errors import StorageReclaimRefusedError, StorageReclaimUnconfirmedError
from cadrumo.application.storage_management.service import collect_storage_area_inventory, reclaim_storage_area
from cadrumo.application.user_profile import custody_service
from cadrumo.application.user_profile.abandoned_creations import abandoned_profile_creations
from cadrumo.application.user_profile.custody_ports import load_profile_custody_password_material, profile_custody_port
from cadrumo.application.user_profile.custody_repository import (
    ProfileCustodyTransactionRepository,
    profile_custody_transaction_lock,
)
from cadrumo.application.user_profile.custody_transactions import ProfileCustodyTransactionState
from cadrumo.application.user_profile.profile_summary import profile_listing
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.storage_taxonomy import StorageArea

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from cadrumo.application.user_profile.custody_ports import ProfileCustodyPort
    from cadrumo.application.user_profile.custody_transactions import ProfileCustodyTransactionJournal

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_ABANDONED = "Abandoned Create Subject"
_PUBLISHED = "Published Create Subject"
_CURRENT = "abandoned-create-secret"


class _Crash(BaseException):
    """The process stopping at a step boundary; nothing in the create may catch it."""


def _register(label: str) -> UUID:
    create_context, decode_context = profile_authority_contexts()
    outcome = register_profile_with_credentials(
        label=label,
        passphrase=_CURRENT,
        profile_create_context=create_context,
        profile_decode_context=decode_context,
        authority=pinned_operation_for_tests(),
    )
    return UUID(outcome.profile_id)


def _register_interrupted(monkeypatch: pytest.MonkeyPatch, label: str, *, after_rename: bool) -> None:
    real = custody_service.publish_create_capsule

    def crash(
        *, custody: ProfileCustodyPort, root: Path, journal: ProfileCustodyTransactionJournal, instant: datetime
    ) -> ProfileCustodyTransactionJournal:
        if after_rename:
            real(custody=custody, root=root, journal=journal, instant=instant)
        raise _Crash("at the publishing rename")

    with monkeypatch.context() as patch:
        patch.setattr(custody_service, "publish_create_capsule", crash)
        with pytest.raises(_Crash):
            _register(label)
    reset_test_profile_session()


def _abandoned_stage(root: Path) -> tuple[UUID, UUID, Path, Path]:
    (creation,) = abandoned_profile_creations(root)
    assert creation.stage is not None
    return creation.profile_id, creation.transaction_id, creation.stage, creation.journal


def test_an_abandoned_stage_is_listed_and_removed_only_after_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register_interrupted(monkeypatch, _ABANDONED, after_rename=False)
        profile_id, transaction_id, stage, journal = _abandoned_stage(root)
        repository = ProfileCustodyTransactionRepository(root=root)
        assert repository.load_journal(transaction_id).state is ProfileCustodyTransactionState.STAGE_VERIFIED
        assert profile_custody_port().committed_capsule_path(profile_id, root=root) is None

        (item,) = collect_storage_area_inventory().abandoned_profile_creations
        assert item.transaction_id == transaction_id
        assert item.footprint_bytes > 0

        with pytest.raises(StorageReclaimUnconfirmedError) as unconfirmed:
            reclaim_storage_area(StorageArea.STATE)
        assert unconfirmed.value.entry_count == 1
        assert stage.is_dir()
        assert journal.is_file()

        report = reclaim_storage_area(StorageArea.STATE, confirmed=True)

        assert (report.target_count, report.removed_entries, report.retained_entries) == (1, 1, 0)
        assert not os.path.lexists(stage)
        assert not os.path.lexists(journal)
        assert collect_storage_area_inventory().abandoned_profile_creations == ()
        with pytest.raises(StorageReclaimRefusedError):
            reclaim_storage_area(StorageArea.STATE, confirmed=True)


def test_a_stage_whose_lock_is_held_is_not_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register_interrupted(monkeypatch, _ABANDONED, after_rename=False)
        profile_id, _transaction_id, stage, journal = _abandoned_stage(root)
        held = threading.Event()
        release = threading.Event()

        def hold() -> None:
            with profile_custody_transaction_lock(root, profile_id):
                held.set()
                release.wait(timeout=60)

        holder = threading.Thread(target=contextvars.copy_context().run, args=(hold,))
        holder.start()
        try:
            assert held.wait(timeout=60)
            assert collect_storage_area_inventory().abandoned_profile_creations == ()
            with pytest.raises(StorageReclaimRefusedError):
                reclaim_storage_area(StorageArea.STATE, confirmed=True)
        finally:
            release.set()
            holder.join(timeout=60)
        assert stage.is_dir()
        assert journal.is_file()
        assert len(collect_storage_area_inventory().abandoned_profile_creations) == 1


def test_a_published_capsule_is_never_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register(_PUBLISHED)
        reset_test_profile_session()
        _register_interrupted(monkeypatch, _ABANDONED, after_rename=True)
        rows = {row.name: row for row in profile_listing(root=root).result().profiles}
        interrupted = UUID(str(rows[_ABANDONED].bucket_id))
        transaction_id = load_profile_custody_password_material(interrupted, root=root).commit.transaction_id
        repository = ProfileCustodyTransactionRepository(root=root)
        # The journal still reads as unpublished; the capsule beside it is what makes it a profile.
        assert repository.load_journal(transaction_id).state is ProfileCustodyTransactionState.STAGE_VERIFIED
        assert rows[_ABANDONED].creation_unresolved is True
        capsules = {
            name: profile_custody_port().committed_capsule_path(UUID(str(row.bucket_id)), root=root)
            for name, row in rows.items()
        }

        assert collect_storage_area_inventory().abandoned_profile_creations == ()
        with pytest.raises(StorageReclaimRefusedError):
            reclaim_storage_area(StorageArea.STATE, confirmed=True)

        assert all(path is not None and path.is_dir() for path in capsules.values())
        assert repository.journal_path(transaction_id).is_file()
        assert {row.name for row in profile_listing(root=root).result().profiles} == {_ABANDONED, _PUBLISHED}
