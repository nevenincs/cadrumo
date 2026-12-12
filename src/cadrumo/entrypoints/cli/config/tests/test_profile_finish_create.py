"""The operator finishes a profile creation that sign-in left unresolved, through the real supervisor.

A create stopped right after its publishing rename, as a crash would stop it,
and another profile was created and selected afterwards. Sign-in will not take
that selection back, so the creation stays unresolved. Finishing it is the
operator choosing the profile: the registered operation selects it from the
current selection and writes the create's normal receipt. Real capsules, real
registration, the real supervisor and resolver; the only substitution is the
interruption itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from cadrumo.adapters.persistence.operations.tests.profile_operation_supervisor import (
    SettledOperation,
    SupervisedProfile,
    register_subject,
    supervised_profile,
)
from cadrumo.adapters.persistence.storage.tests.profile_session_setup import reset_test_profile_session
from cadrumo.application.user_profile import custody_service
from cadrumo.application.user_profile.creation_finish_operation import (
    CREATION_FINISH_OPERATION_DEFINITION_ID,
    CreationFinishProjection,
    CreationFinishRequest,
    creation_finish_operation,
)
from cadrumo.application.user_profile.custody_ports import load_profile_custody_password_material
from cadrumo.application.user_profile.custody_repository import ProfileCustodyTransactionRepository
from cadrumo.application.user_profile.custody_service import (
    ProfileCreationNotUnresolvedError,
    ProfileCreationSelectionChangedError,
    ProfileCustodyTransactionService,
)
from cadrumo.application.user_profile.custody_transactions import (
    ProfileCustodyTransactionJournal,
    ProfileCustodyTransactionOperation,
    ProfileCustodyTransactionState,
)
from cadrumo.application.user_profile.profile_pointer import observe_active_profile_pointer
from cadrumo.application.user_profile.profile_summary import profile_listing
from cadrumo.core.config import override_settings
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.json_contract import ResolvedNoticeAction
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.core.operator_action_enums import ActionArgumentStatus
from cadrumo.entrypoints.cli.config.profile_list_cli import profile_list_notices

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from cadrumo.application.user_profile.custody_ports import ProfileCustodyPort

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_INTERRUPTED = "Interrupted Create Subject"
_LATER = "Later Create Subject"
_CONCURRENT = "Concurrent Create Subject"


class _Crash(BaseException):
    """The process stopping at a step boundary; nothing in the create may catch it."""


def _interrupted_then_another_selected(monkeypatch: pytest.MonkeyPatch) -> UUID:
    """Stop a create after its publishing rename, then create and select another profile."""
    real = custody_service.publish_create_capsule

    def crash(
        *, custody: ProfileCustodyPort, root: Path, journal: ProfileCustodyTransactionJournal, instant: datetime
    ) -> ProfileCustodyTransactionJournal:
        real(custody=custody, root=root, journal=journal, instant=instant)
        raise _Crash("after the publishing rename")

    with monkeypatch.context() as patch:
        patch.setattr(custody_service, "publish_create_capsule", crash)
        with pytest.raises(_Crash):
            register_subject(_INTERRUPTED)
    reset_test_profile_session()
    (row,) = (row for row in profile_listing().result().profiles if row.name == _INTERRUPTED)
    register_subject(_LATER)
    reset_test_profile_session()
    return UUID(str(row.bucket_id))


def _finish(profile: SupervisedProfile) -> SettledOperation:
    return profile.run(
        definition_id=CREATION_FINISH_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile.profile_id)),
        payload=CreationFinishRequest(profile_id=profile.profile_id),
    )


def _create_transaction(profile: SupervisedProfile) -> UUID:
    return load_profile_custody_password_material(profile.profile_id, root=profile.root).commit.transaction_id


def _unresolved(root: Path) -> dict[str, bool]:
    return {row.name: row.creation_unresolved for row in profile_listing(root=root).result().profiles}


def test_finishing_an_unresolved_create_selects_the_profile_and_writes_its_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        supervised_profile(
            tmp_path, (creation_finish_operation(),), register=lambda: _interrupted_then_another_selected(monkeypatch)
        ) as profile,
        override_settings(cadrumo_active_profile=str(profile.profile_id)),
    ):
        transaction_id = _create_transaction(profile)
        repository = ProfileCustodyTransactionRepository(root=profile.root)
        # Signing in to the interrupted profile did not take back the later selection.
        selected_after_sign_in = observe_active_profile_pointer(profile.root).bucket_id
        unresolved_before = _unresolved(profile.root)
        listing = profile_listing(root=profile.root)
        offered = profile_list_notices(listing.inventory, listing.result())

        finished = _finish(profile)
        result = profile.result(finished, CreationFinishProjection)
        selected = observe_active_profile_pointer(profile.root).bucket_id
        journal = repository.load_journal(transaction_id)
        receipt = repository.load_receipt(transaction_id)
        unresolved_after = _unresolved(profile.root)

    assert selected_after_sign_in != str(profile.profile_id)
    assert unresolved_before == {_INTERRUPTED: True, _LATER: False}
    # The listing offers the one act that finishes it, bound to that profile's name.
    (notice,) = offered
    assert isinstance(notice.action, ResolvedNoticeAction)
    assert notice.action.action.target_command_key == "config.profile.finish_create"
    # Resolved against the live command graph, which names the command it runs.
    assert notice.action.action.cli_path == ("config", "profile", "finish-create")
    (argument,) = notice.action.argument_bindings
    assert (argument.argument_name, argument.status, argument.value) == (
        "name",
        ActionArgumentStatus.RESOLVED,
        _INTERRUPTED,
    )
    assert (finished.receipt.condition, finished.receipt.effect) == (
        OperationTerminalCondition.SUCCEEDED,
        OperationEffect.UPDATED,
    )
    assert result.profile_id == profile.profile_id
    assert result.publication_unconfirmed is False
    assert selected == str(profile.profile_id)
    assert journal.state is ProfileCustodyTransactionState.COMPLETE
    assert receipt is not None
    assert (receipt.profile_id, receipt.operation, receipt.pointer_published) == (
        profile.profile_id,
        ProfileCustodyTransactionOperation.CREATE,
        True,
    )
    assert receipt.transaction_id == transaction_id
    assert unresolved_after == {_INTERRUPTED: False, _LATER: False}


def test_finishing_is_refused_for_a_profile_whose_creation_finished(tmp_path: Path) -> None:
    with (
        supervised_profile(tmp_path, (creation_finish_operation(),)) as profile,
        override_settings(cadrumo_active_profile=str(profile.profile_id)),
    ):
        transaction_id = _create_transaction(profile)
        repository = ProfileCustodyTransactionRepository(root=profile.root)
        before = (repository.receipt_path(transaction_id).read_bytes(), observe_active_profile_pointer(profile.root))

        refused = _finish(profile)
        refusal = profile.error_detail(refused)
        listing = profile_listing(root=profile.root)
        offered = profile_list_notices(listing.inventory, listing.result())
        after = (repository.receipt_path(transaction_id).read_bytes(), observe_active_profile_pointer(profile.root))

    assert (refused.receipt.condition, refused.receipt.effect) == (
        OperationTerminalCondition.REFUSED,
        OperationEffect.NONE,
    )
    assert refusal.error_code == get_registered_error_code(ProfileCreationNotUnresolvedError).code
    assert refusal.message_key == "errors.refused.refused_profile_creation_not_unresolved"
    assert after == before
    assert offered == ()


def test_a_selection_changed_since_the_operator_acted_is_refused_and_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with supervised_profile(
        tmp_path, (creation_finish_operation(),), register=lambda: _interrupted_then_another_selected(monkeypatch)
    ) as profile:
        transaction_id = _create_transaction(profile)
        repository = ProfileCustodyTransactionRepository(root=profile.root)
        acted_on = observe_active_profile_pointer(profile.root)
        # Another process creates, and so selects, a third profile in between.
        register_subject(_CONCURRENT)
        reset_test_profile_session()
        changed = observe_active_profile_pointer(profile.root)

        with pytest.raises(ProfileCreationSelectionChangedError):
            ProfileCustodyTransactionService(root=profile.root).finish_unresolved_create(
                profile.profile_id, observed_pointer=acted_on
            )
        selected = observe_active_profile_pointer(profile.root)
        receipt = repository.load_receipt(transaction_id)
        unresolved = _unresolved(profile.root)

    assert changed != acted_on
    assert selected == changed
    assert receipt is None
    assert unresolved == {_INTERRUPTED: True, _LATER: False, _CONCURRENT: False}
