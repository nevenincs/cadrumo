"""Registered profile row changes and setup completion use canonical CAS writers."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import (
    OperationSecureReferenceRepository,
    operation_secure_reference_repository,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import upsert_test_profile_facts
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.persistence.journal import OperationPersistedSnapshot
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.custody_ports import profile_custody_secure_object_repository
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation
from cadrumo.application.user_profile.operations import (
    USER_PROFILE_OPERATION_DEFINITIONS,
    build_user_profile_operation_registrations,
)
from cadrumo.application.user_profile.profile_operation_contracts import (
    PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
    PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
    PROFILE_PATCH_OPERATION_DEFINITION_ID,
    PROFILE_REPEATABLE_ROW_REMOVE_OPERATION_DEFINITION_ID,
    PROFILE_REPEATABLE_ROW_UPDATE_OPERATION_DEFINITION_ID,
    ProfileCompleteSetupOperationRequest,
    ProfileCompleteSetupOperationResult,
    ProfileFieldMutationOperationRequest,
    ProfilePatchOperationRequest,
    ProfilePatchValue,
    ProfileRepeatableRowChangeOperationResult,
    ProfileRepeatableRowRemoveOperationRequest,
    ProfileRepeatableRowUpdateOperationRequest,
    ProfileRepeatableRowValue,
    project_profile_mutation_result,
)
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_path_values
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.application.user_profile.section_rows import add_profile_repeatable_section_row
from cadrumo.application.user_profile.tests.profile_values import complete_profile_facts
from cadrumo.application.wizard.catalogue import build_setup_flow
from cadrumo.application.wizard.errors import WizardMissingFlagError, WizardValidationError
from cadrumo.application.wizard.imputation_election import (
    CRITERION_PROFILE_PATH,
    CRITERION_QUESTION_ID,
    ELECTION_QUESTION_IDS,
    YEAR_QUESTION_ID,
)
from cadrumo.application.wizard.patch_edit import judge_profile_patch
from cadrumo.application.wizard.widgets import validate_widget_answer
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.user_profile.values import ProfileSetupState, UserProfileFact

from .supervision_support import run_to_settlement

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PASSWORD = "profile-additional-operation-passphrase"  # noqa: S105 - isolated test credential


# The schema alone does not require a name, so a completed test profile states one
# to let a patch that clears it open the filing-baseline gap it is refused for.
_STATED_NAME = (
    UserProfileFact(path="identity.name", value="Ana"),
    UserProfileFact(path="identity.surnames", value="Prueba"),
)


def _profile() -> UUID:
    with bundled_indexed_authority().operation() as authority:
        created = register_profile_with_credentials(
            label="Additional profile operations",
            passphrase=_PASSWORD,
            profile_create_context=authority.profile_create_context(),
            profile_decode_context=authority.profile_decode_context(),
            authority=pinned_operation_for_tests(),
        )
        authenticate_profile_for_invocation(
            name=created.profile_id,
            passphrase_callback=lambda: _PASSWORD,
            profile_decode_context=authority.profile_decode_context(),
        )
    return UUID(created.profile_id)


def _supervisor(
    root: Path, objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> tuple[OperationSupervisor, OperationSecureReferenceRepository]:
    journal = OperationJournalRepository(storage_root=root)
    operands = operation_secure_reference_repository(objects=objects)
    supervisor = OperationSupervisor(
        authority_operation=authority,
        registry=OperationRegistry(
            definitions=USER_PROFILE_OPERATION_DEFINITIONS,
            public_registrations=build_user_profile_operation_registrations(USER_PROFILE_OPERATION_DEFINITIONS),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operands,
        owner_id="a" * 64,
        lease_token_factory=lambda: "b" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=6),
    )
    return supervisor, operands


def _current(profile_id: UUID, authority: PinnedAuthorityOperation):
    return ProfileRecordRepository.for_current_session(
        profile_id, profile_decode_context=authority.profile_decode_context()
    ).load(profile_id)


async def _settle[PayloadT: BaseModel](
    supervisor: OperationSupervisor, request: OperationRequest[PayloadT], operation_id: str
) -> OperationPersistedSnapshot:
    created = await supervisor.submit(request, operation_id=operation_id)
    return await run_to_settlement(supervisor, created)


def test_registered_row_update_and_remove_publish_exact_row_and_safe_projection(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with bundled_indexed_authority().operation() as authority:
            baseline = _current(profile_id, authority)
            added = add_profile_repeatable_section_row(
                profile_id=str(profile_id),
                section_key="activities",
                values={"description": "Before"},
                expected_revision=baseline.record_revision,
                expected_content_digest=baseline.content_digest,
                schema=authority.profile_schema(),
                profile_decode_context=authority.profile_decode_context(),
                authority=authority,
            )
            row_key = str(added.row_index)
            with profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects:
                assert isinstance(objects, SecureObjectRepository)
                supervisor, operands = _supervisor(root, objects, authority)
                updated = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_REPEATABLE_ROW_UPDATE_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileRepeatableRowUpdateOperationRequest(
                                profile_id=profile_id,
                                expected_revision=added.record.record_revision,
                                expected_content_digest=added.record.content_digest,
                                section_key="activities",
                                row_key=row_key,
                                values=(ProfileRepeatableRowValue(field_key="description", value="After"),),
                            ),
                        ),
                        "1" * 64,
                    )
                )
                assert updated.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert updated.effect is OperationEffect.UPDATED
                assert updated.terminal_receipt is not None
                assert updated.terminal_receipt.result_ref is not None
                result = asyncio.run(
                    operands.resolve(updated.terminal_receipt.result_ref, ProfileRepeatableRowChangeOperationResult)
                )
                assert result.row_key == row_key and result.changed
                assert (
                    record_to_path_values(_current(profile_id, authority))[f"activities.{row_key}.description"]
                    == "After"
                )
                projection = project_profile_mutation_result(result, updated.terminal_receipt)
                assert projection.model_dump() == {
                    "profile_id": profile_id,
                    "record_revision": result.record_revision,
                    "section_key": "activities",
                    "row_key": row_key,
                    "changed": True,
                }
                stale_remove = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_REPEATABLE_ROW_REMOVE_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileRepeatableRowRemoveOperationRequest(
                                profile_id=profile_id,
                                expected_revision=added.record.record_revision,
                                expected_content_digest=added.record.content_digest,
                                section_key="activities",
                                row_key=row_key,
                            ),
                        ),
                        "5" * 64,
                    )
                )
                assert stale_remove.terminal_condition is OperationTerminalCondition.REFUSED
                assert stale_remove.terminal_receipt is not None
                assert stale_remove.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
                assert (
                    record_to_path_values(_current(profile_id, authority))[f"activities.{row_key}.description"]
                    == "After"
                )
                removed = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_REPEATABLE_ROW_REMOVE_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileRepeatableRowRemoveOperationRequest(
                                profile_id=profile_id,
                                expected_revision=result.record_revision,
                                expected_content_digest=result.content_digest,
                                section_key="activities",
                                row_key=row_key,
                            ),
                        ),
                        "2" * 64,
                    )
                )
                assert removed.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert removed.effect is OperationEffect.UPDATED
                assert f"activities.{row_key}.description" not in record_to_path_values(_current(profile_id, authority))


def test_registered_complete_setup_requires_current_baseline_and_reports_noop(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with bundled_indexed_authority().operation() as authority:
            facts = complete_profile_facts(authority.profile_schema())
            populated = upsert_test_profile_facts(profile_id, facts, root=root)
            assert populated.setup_state is ProfileSetupState.INCOMPLETE
            with profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects:
                assert isinstance(objects, SecureObjectRepository)
                supervisor, operands = _supervisor(root, objects, authority)
                first = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileCompleteSetupOperationRequest(
                                profile_id=profile_id,
                                expected_revision=populated.record_revision,
                                expected_content_digest=populated.content_digest,
                            ),
                        ),
                        "3" * 64,
                    )
                )
                assert first.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert first.effect is OperationEffect.UPDATED
                assert first.terminal_receipt is not None
                assert first.terminal_receipt.result_ref is not None
                result = asyncio.run(
                    operands.resolve(first.terminal_receipt.result_ref, ProfileCompleteSetupOperationResult)
                )
                assert not result.already_complete
                assert _current(profile_id, authority).setup_state is ProfileSetupState.COMPLETE
                stale_completion = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileCompleteSetupOperationRequest(
                                profile_id=profile_id,
                                expected_revision=populated.record_revision,
                                expected_content_digest=populated.content_digest,
                            ),
                        ),
                        "6" * 64,
                    )
                )
                assert stale_completion.terminal_condition is OperationTerminalCondition.REFUSED
                assert stale_completion.terminal_receipt is not None
                assert stale_completion.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
                assert _current(profile_id, authority).content_digest == result.content_digest
                repeated = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileCompleteSetupOperationRequest(
                                profile_id=profile_id,
                                expected_revision=result.record_revision,
                                expected_content_digest=result.content_digest,
                            ),
                        ),
                        "4" * 64,
                    )
                )
                assert repeated.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert repeated.effect is OperationEffect.NONE
                assert repeated.terminal_receipt is not None
                assert repeated.terminal_receipt.result_ref is not None
                unchanged = asyncio.run(
                    operands.resolve(repeated.terminal_receipt.result_ref, ProfileCompleteSetupOperationResult)
                )
                assert unchanged.already_complete
                assert unchanged.record_revision == result.record_revision


def test_registered_patch_refusal_records_the_verdict_its_executor_raised(tmp_path: Path) -> None:
    """A refused profile patch keeps its typed verdict in the error detail a frontend reads.

    The receipt carries only the registered code; the verdict that names the
    failed condition reaches another process only through the recorded detail.
    """
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with bundled_indexed_authority().operation() as authority:
            populated = upsert_test_profile_facts(
                profile_id, complete_profile_facts(authority.profile_schema(), _STATED_NAME), root=root
            )
            with profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects:
                assert isinstance(objects, SecureObjectRepository)
                supervisor, operands = _supervisor(root, objects, authority)
                completed = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfileCompleteSetupOperationRequest(
                                profile_id=profile_id,
                                expected_revision=populated.record_revision,
                                expected_content_digest=populated.content_digest,
                            ),
                        ),
                        "7" * 64,
                    )
                )
                assert completed.terminal_condition is OperationTerminalCondition.SUCCEEDED
                complete = _current(profile_id, authority)
                assert complete.setup_state is ProfileSetupState.COMPLETE
                refused = asyncio.run(
                    _settle(
                        supervisor,
                        OperationRequest(
                            definition_id=PROFILE_PATCH_OPERATION_DEFINITION_ID,
                            subject_ref=f"profile:{profile_id}",
                            payload=ProfilePatchOperationRequest(
                                profile_id=profile_id,
                                expected_revision=complete.record_revision,
                                expected_content_digest=complete.content_digest,
                                values=(ProfilePatchValue(question_id="name", value=""),),
                            ),
                        ),
                        "8" * 64,
                    )
                )
                assert refused.terminal_condition is OperationTerminalCondition.REFUSED
                # Judged before anything could be written, so nothing is said to be possibly saved.
                assert refused.effect is OperationEffect.NONE
                receipt = refused.terminal_receipt
                assert receipt is not None
                assert receipt.refusal_ref == "REFUSED_WIZARD_MISSING_FLAG"
                assert receipt.error_detail_ref is not None
                detail = asyncio.run(operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1))
                assert detail.error_code == "REFUSED_WIZARD_MISSING_FLAG"
                verdict = detail.precondition_verdict()
                assert verdict is not None
                assert verdict.failed_condition_id == "wizard.filing_baseline.complete"
                assert _current(profile_id, authority).content_digest == complete.content_digest


def _complete_with_standing_gap(
    profile_id: UUID, supervisor: OperationSupervisor, authority: PinnedAuthorityOperation, root: Path
):
    """Complete the profile's setup with a name and no surname.

    The schema does not require the surname the filing baseline asks for, so
    the completed record carries a filing-baseline gap no patch under test opened.
    """
    populated = upsert_test_profile_facts(
        profile_id, complete_profile_facts(authority.profile_schema(), _STATED_NAME[:1]), root=root
    )
    completed = asyncio.run(
        _settle(
            supervisor,
            OperationRequest(
                definition_id=PROFILE_COMPLETE_SETUP_OPERATION_DEFINITION_ID,
                subject_ref=f"profile:{profile_id}",
                payload=ProfileCompleteSetupOperationRequest(
                    profile_id=profile_id,
                    expected_revision=populated.record_revision,
                    expected_content_digest=populated.content_digest,
                ),
            ),
            "c" * 64,
        )
    )
    assert completed.terminal_condition is OperationTerminalCondition.SUCCEEDED
    gapped = _current(profile_id, authority)
    assert gapped.setup_state is ProfileSetupState.COMPLETE
    assert "identity.surnames" not in record_to_path_values(gapped)
    return gapped


def test_a_standing_baseline_gap_does_not_refuse_saving_the_imputation_criterion(tmp_path: Path) -> None:
    """The criterion a Modelo 130 asks for saves although the profile already misses an unrelated detail."""
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, _ = _supervisor(root, objects, authority)
            gapped = _complete_with_standing_gap(profile_id, supervisor, authority, root)
            ejercicio = filing_year_envelope().horizon
            saved = asyncio.run(
                _settle(
                    supervisor,
                    OperationRequest(
                        definition_id=PROFILE_PATCH_OPERATION_DEFINITION_ID,
                        subject_ref=f"profile:{profile_id}",
                        payload=ProfilePatchOperationRequest(
                            profile_id=profile_id,
                            expected_revision=gapped.record_revision,
                            expected_content_digest=gapped.content_digest,
                            values=(
                                ProfilePatchValue(question_id=CRITERION_QUESTION_ID, value="devengo"),
                                ProfilePatchValue(question_id=YEAR_QUESTION_ID, value=str(ejercicio)),
                            ),
                        ),
                    ),
                    "d" * 64,
                )
            )
            assert saved.terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert saved.effect is OperationEffect.UPDATED
            stored = [
                fact
                for fact in _current(profile_id, authority).facts
                if fact.path == CRITERION_PROFILE_PATH and fact.valid_from is not None
            ]
            assert [(fact.valid_from.year, fact.value) for fact in stored if fact.valid_from] == [
                (ejercicio, "devengo")
            ]


def test_a_patch_that_opens_a_baseline_gap_is_still_refused_with_no_effect(tmp_path: Path) -> None:
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, _ = _supervisor(root, objects, authority)
            gapped = _complete_with_standing_gap(profile_id, supervisor, authority, root)
            refused = asyncio.run(
                _settle(
                    supervisor,
                    OperationRequest(
                        definition_id=PROFILE_PATCH_OPERATION_DEFINITION_ID,
                        subject_ref=f"profile:{profile_id}",
                        payload=ProfilePatchOperationRequest(
                            profile_id=profile_id,
                            expected_revision=gapped.record_revision,
                            expected_content_digest=gapped.content_digest,
                            values=(ProfilePatchValue(question_id="name", value=""),),
                        ),
                    ),
                    "e" * 64,
                )
            )
            assert refused.terminal_condition is OperationTerminalCondition.REFUSED
            assert refused.effect is OperationEffect.NONE
            assert refused.terminal_receipt is not None
            assert refused.terminal_receipt.refusal_ref == "REFUSED_WIZARD_MISSING_FLAG"
            assert _current(profile_id, authority).content_digest == gapped.content_digest


def test_a_refused_field_mutation_settles_with_no_effect(tmp_path: Path) -> None:
    """An undated value at a path stated per ejercicio is refused by the write door before any effect."""
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, _ = _supervisor(root, objects, authority)
            before = _current(profile_id, authority)
            refused = asyncio.run(
                _settle(
                    supervisor,
                    OperationRequest(
                        definition_id=PROFILE_FIELD_MUTATION_OPERATION_DEFINITION_ID,
                        subject_ref=f"profile:{profile_id}",
                        payload=ProfileFieldMutationOperationRequest(
                            profile_id=profile_id,
                            expected_revision=before.record_revision,
                            expected_content_digest=before.content_digest,
                            path=CRITERION_PROFILE_PATH,
                            value="devengo",
                        ),
                    ),
                    "f" * 64,
                )
            )
            assert refused.terminal_condition is OperationTerminalCondition.REFUSED
            assert refused.effect is OperationEffect.NONE
            assert _current(profile_id, authority).content_digest == before.content_digest


def test_no_editable_answer_is_refused_for_a_baseline_gap_it_does_not_open(tmp_path: Path) -> None:
    """Sweep every setup question that writes one profile path through the real patch judge.

    Each answer restates its stored value on a completed profile that already
    misses its surname; none may be refused for that standing gap.
    """
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        profile_id = _profile()
        with (
            bundled_indexed_authority().operation() as authority,
            profile_custody_secure_object_repository(profile_id=profile_id, dek=b"", root=root) as objects,
        ):
            assert isinstance(objects, SecureObjectRepository)
            supervisor, _ = _supervisor(root, objects, authority)
            gapped = _complete_with_standing_gap(profile_id, supervisor, authority, root)
            stored = record_to_path_values(gapped)
            flow = build_setup_flow(authority)
            swept: list[str] = []
            for question in (question for section in flow.sections for question in section.questions):
                if question.profile_key is None or question.id in ELECTION_QUESTION_IDS:
                    continue
                value = stored.get(question.profile_key)
                if value is None:
                    continue
                try:
                    validate_widget_answer(question, value, authority=authority)
                except WizardValidationError:
                    continue
                try:
                    judge_profile_patch(
                        flow=flow,
                        profile_id=str(profile_id),
                        expected_revision=gapped.record_revision,
                        expected_content_digest=gapped.content_digest,
                        supplied={question.id: value},
                        colegio_concertado=None,
                        operation=authority,
                    )
                except WizardMissingFlagError as error:
                    raise AssertionError(f"{question.id} refused for a standing gap") from error
                swept.append(question.id)
            assert len(swept) >= 10
