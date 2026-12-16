"""A profile creation interrupted after its capsule is published is finished by the next sign-in.

A create stages the capsule, publishes it with one rename, moves the active
profile selection to it and writes its receipt. Each test below stops a real
registration right after the rename, as a crash would, and then signs in
through the real login door, which settles an unfinished create before it
reads the password envelope. The capsule is never removed; a create whose
selection has since changed is not finished by guessing but left unresolved,
and the profile listing says so. Real capsules, real Argon2id through the
supervised worker; the only substitution is the interruption itself.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import profile_authority_contexts
from cadrumo.adapters.persistence.storage.tests.profile_session_setup import reset_test_profile_session
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.user_profile import custody_service
from cadrumo.application.user_profile.capsule_record import ProfileRecordStore
from cadrumo.application.user_profile.custody_ports import load_profile_custody_password_material
from cadrumo.application.user_profile.custody_repository import ProfileCustodyTransactionRepository
from cadrumo.application.user_profile.custody_transactions import (
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionState,
)
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.profile_pointer import active_profile_pointer_transaction
from cadrumo.application.user_profile.profile_record_repository import require_profile_record_session
from cadrumo.application.user_profile.profile_summary import profile_listing
from cadrumo.application.user_profile.registration import register_profile_with_credentials

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime
    from pathlib import Path

    from cadrumo.application.user_profile.custody_ports import ProfileCustodyPort

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_INTERRUPTED = "Interrupted Create Subject"
_OTHER = "Later Create Subject"
_CURRENT = "create-crash-recovery-secret"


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


def _register_interrupted_after_publication(monkeypatch: pytest.MonkeyPatch) -> None:
    real = custody_service.publish_create_capsule

    def crash(
        *, custody: ProfileCustodyPort, root: Path, journal: ProfileCustodyTransactionJournal, instant: datetime
    ) -> ProfileCustodyTransactionJournal:
        real(custody=custody, root=root, journal=journal, instant=instant)
        raise _Crash("after the publishing rename")

    with monkeypatch.context() as patch:
        patch.setattr(custody_service, "publish_create_capsule", crash)
        with pytest.raises(_Crash):
            _register(_INTERRUPTED)
    reset_test_profile_session()


@contextmanager
def _signed_in(label: str) -> Generator[ProfileRecordStore]:
    _create_context, decode_context = profile_authority_contexts()
    outcome = authenticate_profile_for_invocation(
        name=label,
        passphrase_callback=lambda: _CURRENT,
        profile_decode_context=decode_context,
    )
    try:
        yield ProfileRecordStore(
            session=require_profile_record_session(outcome.bucket_id, profile_decode_context=decode_context)
        )
    finally:
        reset_test_profile_session()


def _interrupted_profile(root: Path) -> tuple[UUID, UUID]:
    (row,) = (row for row in profile_listing(root=root).result().profiles if row.name == _INTERRUPTED)
    profile_id = UUID(str(row.bucket_id))
    return profile_id, load_profile_custody_password_material(profile_id, root=root).commit.transaction_id


def _records(root: Path, transaction_id: UUID) -> tuple[bytes, bytes | None, str | None]:
    repository = ProfileCustodyTransactionRepository(root=root)
    receipt = repository.receipt_path(transaction_id)
    with active_profile_pointer_transaction(root) as pointer:
        selected = pointer.read().bucket_id
    return (
        repository.journal_path(transaction_id).read_bytes(),
        receipt.read_bytes() if receipt.exists() else None,
        selected,
    )


def _unresolved(root: Path) -> dict[str, bool]:
    return {row.name: row.creation_unresolved for row in profile_listing(root=root).result().profiles}


def test_an_interrupted_create_is_listed_unresolved_and_finished_by_the_next_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register_interrupted_after_publication(monkeypatch)
        profile_id, transaction_id = _interrupted_profile(root)
        repository = ProfileCustodyTransactionRepository(root=root)
        assert repository.load_journal(transaction_id).state is ProfileCustodyTransactionState.STAGE_VERIFIED
        assert repository.load_receipt(transaction_id) is None
        assert _unresolved(root) == {_INTERRUPTED: True}

        with _signed_in(_INTERRUPTED) as store:
            assert store.load().record.profile_id == str(profile_id)
            with active_profile_pointer_transaction(root) as pointer:
                assert pointer.read().bucket_id == str(profile_id)

        assert repository.load_journal(transaction_id).state is ProfileCustodyTransactionState.COMPLETE
        receipt = repository.load_receipt(transaction_id)
        assert receipt is not None
        assert receipt.pointer_published is True
        assert _unresolved(root) == {_INTERRUPTED: False}


def test_settling_a_finished_create_again_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register_interrupted_after_publication(monkeypatch)
        _profile_id, transaction_id = _interrupted_profile(root)
        with _signed_in(_INTERRUPTED):
            pass
        settled = _records(root, transaction_id)

        with _signed_in(_INTERRUPTED):
            pass

        assert _records(root, transaction_id) == settled
        assert _unresolved(root) == {_INTERRUPTED: False}


def test_a_create_whose_selection_changed_since_is_left_unresolved_without_guessing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        _register_interrupted_after_publication(monkeypatch)
        profile_id, transaction_id = _interrupted_profile(root)
        _register(_OTHER)
        reset_test_profile_session()

        with _signed_in(_INTERRUPTED) as store:
            assert store.load().record.profile_id == str(profile_id)
        after_first = _records(root, transaction_id)
        with _signed_in(_INTERRUPTED):
            pass

        # The capsule is recorded as published, which it is; the selection
        # that moved since is not taken back, and no receipt claims the create.
        repository = ProfileCustodyTransactionRepository(root=root)
        assert repository.load_journal(transaction_id).state is ProfileCustodyTransactionState.CAPSULE_PUBLISHED
        assert repository.load_receipt(transaction_id) is None
        assert _records(root, transaction_id)[:2] == after_first[:2]
        assert _unresolved(root) == {_INTERRUPTED: True, _OTHER: False}
