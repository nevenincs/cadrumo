"""A profile patch answers by question id the facts an assistant is told are missing.

The activity's IAE epigraph and having no descendants could only be written by
path or by replacing the whole family. Both are now questions the profile read
serves and the patch answers, while a count that would contradict the recorded
descendants still belongs to their own section.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.custody_ports import profile_custody_secure_object_repository
from cadrumo.application.user_profile.fact_reading import ProfileFieldValueRefusalKind
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_PATCH_OPERATION_DEFINITION_ID,
    ProfilePatchOperationRequest,
    ProfilePatchValue,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.application.user_profile.question_view import ProfileViewQuestionItem
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.application.user_profile.view_operation import ProfileViewOperationRequest, ProfileViewPageKind
from cadrumo.application.user_profile.view_reader import read_profile_view_page
from cadrumo.application.wizard.catalogue import build_setup_flow
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.user_profile.values import UserProfileFact

from .supervision_support import run_to_settlement

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE_CREDENTIAL = "registered-profile-setup-answers-passphrase"


def _register_profile(*facts: UserProfileFact) -> UUID:
    with bundled_indexed_authority().operation() as authority:
        registered = register_profile_with_credentials(
            label="Setup answers by id",
            passphrase=_PROFILE_CREDENTIAL,
            profile_create_context=authority.profile_create_context(),
            profile_decode_context=authority.profile_decode_context(),
            authority=pinned_operation_for_tests(),
            facts=facts,
        )
        authenticate_profile_for_invocation(
            name=registered.profile_id,
            passphrase_callback=lambda: _PROFILE_CREDENTIAL,
            profile_decode_context=authority.profile_decode_context(),
        )
    return UUID(registered.profile_id)


def _supervisor(
    root: Path, *, objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> OperationSupervisor:
    journal = OperationJournalRepository(storage_root=root)
    return OperationSupervisor(
        authority_operation=authority,
        registry=OperationRegistry(
            definitions=USER_PROFILE_OPERATION_DEFINITIONS,
            public_registrations=build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operation_secure_reference_repository(objects=objects),
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=6),
    )


_EPIGRAPH = ("iae-epigraph", "activities.iae_epigraph")
_DESCENDANT_COUNT = ("descendientes-count", "renta_family.descendientes_count")
_BIRTH_DATE_PATH = "renta_family.descendiente.0.birth_date"
# A child of school age on the run day, so the stored row stays a minor descendant whatever the year.
_BIRTH_DATE = (datetime.now(UTC).date() - timedelta(days=10 * 365)).isoformat()


def _questions(profile_id: UUID, authority: PinnedAuthorityOperation) -> dict[str, ProfileViewQuestionItem]:
    """Every question the registered read serves, gathered page by page as a client pages it."""
    served: dict[str, ProfileViewQuestionItem] = {}
    request = ProfileViewOperationRequest(profile_id=profile_id, page_kind=ProfileViewPageKind.QUESTIONS)
    while True:
        page = read_profile_view_page(request, authority_operation=authority)
        assert page.outcome == "page"
        served.update({item.question_id: item for item in page.items if isinstance(item, ProfileViewQuestionItem)})
        if page.next_cursor is None:
            assert len(served) == page.total_items
            return served
        request = ProfileViewOperationRequest(
            profile_id=profile_id,
            page_kind=ProfileViewPageKind.QUESTIONS,
            cursor=page.next_cursor,
            expected_revision=page.record_revision,
            expected_content_digest=page.content_digest,
        )


class _Patcher:
    """Submit one answer after another through the registered patch, each against the stored revision."""

    def __init__(self, root: Path, objects: SecureObjectRepository, authority: PinnedAuthorityOperation, subject: UUID):
        self._supervisor = _supervisor(root, objects=objects, authority=authority)
        self._operands = operation_secure_reference_repository(objects=objects)
        self._profile_id = subject
        self._submitted = 0
        self.repository = ProfileRecordRepository.for_current_session(
            subject, profile_decode_context=authority.profile_decode_context()
        )

    async def answer(self, question_id: str, value: str) -> OperationErrorDetailV1 | None:
        """Return ``None`` once the answer is stored, or the detail of the refusal that wrote nothing."""
        self._submitted += 1
        current = self.repository.load(self._profile_id)
        submitted = await self._supervisor.submit(
            OperationRequest(
                definition_id=PROFILE_PATCH_OPERATION_DEFINITION_ID,
                subject_ref=f"profile:{self._profile_id}",
                payload=ProfilePatchOperationRequest(
                    profile_id=self._profile_id,
                    expected_revision=current.record_revision,
                    expected_content_digest=current.content_digest,
                    values=(ProfilePatchValue(question_id=question_id, value=value),),
                ),
            ),
            operation_id=f"{self._submitted:x}" * 64,
        )
        settled = await run_to_settlement(self._supervisor, submitted)
        if settled.terminal_condition is OperationTerminalCondition.SUCCEEDED:
            return None
        assert settled.terminal_condition is OperationTerminalCondition.REFUSED
        assert settled.effect is OperationEffect.NONE
        assert self.repository.load(self._profile_id).record_revision == current.record_revision
        receipt = settled.terminal_receipt
        assert receipt is not None and receipt.error_detail_ref is not None
        return await self._operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1)

    def stored(self) -> dict[str, str]:
        return record_to_path_values(self.repository.load(self._profile_id))


def test_the_epigraph_and_having_no_descendants_are_answered_and_served_by_question_id(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register_profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            patcher = _Patcher(root, objects, authority, profile_id)

            async def exercise() -> None:
                for (question_id, path), value in ((_EPIGRAPH, "763"), (_DESCENDANT_COUNT, "0")):
                    before = _questions(profile_id, authority)[question_id]
                    assert (before.path, before.saved_value) == (path, None)
                    assert await patcher.answer(question_id, value) is None
                    assert patcher.stored()[path] == value
                    assert _questions(profile_id, authority)[question_id].saved_value == value
                    # A blank withdraws the answer: nothing stated, never a zero.
                    assert await patcher.answer(question_id, "") is None
                    assert path not in patcher.stored()

            asyncio.run(exercise())


def test_a_count_that_disagrees_with_the_stored_descendants_is_left_to_their_own_section(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register_profile(
            UserProfileFact(path=_BIRTH_DATE_PATH, value=_BIRTH_DATE),
            UserProfileFact(path=_DESCENDANT_COUNT[1], value="1"),
        )
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            patcher = _Patcher(root, objects, authority, profile_id)

            async def exercise() -> None:
                for value in ("0", "2", ""):
                    detail = await patcher.answer(_DESCENDANT_COUNT[0], value)
                    assert detail is not None
                    context = {entry.key: entry.value for entry in detail.context}
                    assert context["refusal"] == ProfileFieldValueRefusalKind.GOVERNED_ROW.value
                    assert context["path"] == _DESCENDANT_COUNT[1] and context["door"]
                assert await patcher.answer(_DESCENDANT_COUNT[0], "1") is None
                assert patcher.stored()[_BIRTH_DATE_PATH] == _BIRTH_DATE

            asyncio.run(exercise())


def test_a_count_of_descendants_nobody_recorded_is_refused_rather_than_stored(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _register_profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            patcher = _Patcher(root, objects, authority, profile_id)
            assert asyncio.run(patcher.answer(_DESCENDANT_COUNT[0], "2")) is not None
            assert _DESCENDANT_COUNT[1] not in patcher.stored()


def test_the_paged_walk_leaves_both_questions_to_the_sections_kept_as_rows() -> None:
    with bundled_indexed_authority().operation() as authority:
        flow = build_setup_flow(authority)
        walked = {question.id for section in flow.sections for question in section.questions}
        answerable = {question.id for question in flow.answerable_questions()}
    assert answerable - walked == {_EPIGRAPH[0], _DESCENDANT_COUNT[0]}
