"""A Google review answered through the real supervisor settles as the person answered it.

The readable copy of a revision registered as presented is published once the
person confirms it; a person who cancels at the review gets a cancellation,
never a profile-access or custody refusal.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.export.google_review_operation import (
    build_google_review_operation_definition,
    build_google_review_operation_registration,
)
from cadrumo.application.export.google_review_operation_contracts import (
    GOOGLE_REVIEW_OPERATION_DEFINITION_ID,
    GoogleReviewExecutionResult,
    GoogleReviewOperationPorts,
    GoogleReviewRequest,
)
from cadrumo.application.export.managed_artifact_ports import ArtifactCreationReceipt, ManagedArtifactKind
from cadrumo.application.export.publication_receipt import (
    PublicationReceipt,
    PublicationState,
    ReadableExportAuthorization,
)
from cadrumo.application.export.review_snapshot import (
    CalculationReviewSelection,
    ReviewCalculationLifecycle,
    ReviewSnapshot,
    ReviewSnapshotContent,
    seal_review_snapshot,
)
from cadrumo.application.export.tests.review_publication_fixture import acceptance_snapshot
from cadrumo.application.operations import profile_guard
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.interactions import (
    OperationApplyResponse,
    OperationPendingInteraction,
    OperationRejectResponse,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile import capabilities
from cadrumo.application.user_profile.google_configuration_operation_ports import (
    GoogleConfigurationAcknowledgement,
    GoogleConfigurationCommit,
    GoogleConfigurationHandoff,
)
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.core.time.clock import now
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.modelos.calculation_revision import CalculationRevisionState

from .supervision_support import run_to_settlement
from .supervisor_test_support import RESPONSE_TOKEN, operation_repositories, operation_supervisor

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

PROFILE_ID = UUID("b0189a00-3a01-4b0a-aeee-189102030189")


def _presented_snapshot() -> ReviewSnapshot:
    """The saved review of a revision registered here as presented, with no AEAT receipt."""
    fixture = acceptance_snapshot()
    selection = fixture.selection
    assert isinstance(selection, CalculationReviewSelection)
    content = ReviewSnapshotContent.model_validate(fixture.model_dump(exclude={"snapshot_digest"}))
    return seal_review_snapshot(
        content.model_copy(
            update={
                "selection": selection.model_copy(update={"profile_id": PROFILE_ID}),
                "calculation_lifecycle": ReviewCalculationLifecycle(
                    state=CalculationRevisionState.PRESENTADO,
                    is_current_calculation=True,
                    is_current_filing=True,
                ),
            }
        )
    )


class _Drive:
    """The publish port: one native sheet in the managed folder, its receipt kept."""

    def __init__(self, root: ArtifactCreationReceipt) -> None:
        self.root = root
        self.retained: PublicationReceipt | None = None
        self.published = 0

    def __call__(
        self,
        snapshot: ReviewSnapshot,
        publication: PublicationReceipt,
        authorization: ReadableExportAuthorization,
        *,
        root_folder_name: str,
        commit: GoogleConfigurationCommit,
        before_handoff: GoogleConfigurationHandoff,
        acknowledged: GoogleConfigurationAcknowledgement,
    ) -> PublicationReceipt:
        del snapshot, authorization, root_folder_name
        receipt = publication
        before_handoff("drive.files.create", writes=True)
        acknowledged("drive.files.create", writes=True)
        sheet = ArtifactCreationReceipt(
            profile_id=PROFILE_ID,
            root_folder_id=self.root.artifact_id,
            artifact_id="native-sheet",
            parent_id=self.root.artifact_id,
            creation_id=uuid4(),
            kind=ManagedArtifactKind.REVIEW_SHEET,
            publication_id=receipt.publication_id,
        )
        for state in (
            PublicationState.REMOTE_CREATED,
            PublicationState.POPULATED,
            PublicationState.VERIFIED,
            PublicationState.PUBLISHED,
        ):
            receipt = receipt.advance(state, artifacts=(sheet,))
        self.retained = commit(lambda: receipt, changed=lambda _: True)
        self.published += 1
        return self.retained


def _respond(
    pending: OperationPendingInteraction, operation_id: str, *, apply: bool
) -> OperationApplyResponse | OperationRejectResponse:
    if apply:
        assert pending.baseline_digest is not None and pending.proposed_effect_digest is not None
        return OperationApplyResponse(
            interaction_id=pending.request.interaction_id,
            operation_id=operation_id,
            revision=pending.request.revision,
            response_token=RESPONSE_TOKEN,
            continuation_digest=pending.request.continuation_digest,
            reviewed_proposal_digest=pending.reviewed_proposal_digest,
            actor_ref="operator:desktop",
            responded_at=now(),
            baseline_digest=pending.baseline_digest,
            proposed_effect_digest=pending.proposed_effect_digest,
        )
    return OperationRejectResponse(
        interaction_id=pending.request.interaction_id,
        operation_id=operation_id,
        revision=pending.request.revision,
        response_token=RESPONSE_TOKEN,
        continuation_digest=pending.request.continuation_digest,
        reviewed_proposal_digest=pending.reviewed_proposal_digest,
        actor_ref="operator:desktop",
        responded_at=now(),
    )


def _answered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, apply: bool):
    """Submit a publication of the presented revision, answer its review and return its settlement."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(PROFILE_ID))
    monkeypatch.setattr(
        capabilities, "resolve_active_capability", lambda _capability, *, operation: SimpleNamespace(enabled=True)
    )
    snapshot = _presented_snapshot()
    selection = snapshot.selection
    assert isinstance(selection, CalculationReviewSelection)
    root = ArtifactCreationReceipt(
        profile_id=PROFILE_ID,
        root_folder_id="managed-root",
        artifact_id="managed-root",
        creation_id=uuid4(),
        kind=ManagedArtifactKind.ROOT,
    )
    publication_id = uuid4()
    drive = _Drive(root)

    def unused(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("a desktop publication names no filing record")

    def factory(*, profile_id, operation: PinnedAuthorityOperation) -> GoogleReviewOperationPorts:
        return GoogleReviewOperationPorts(
            profile_id=profile_id,
            operation=operation,
            load_snapshot=lambda _revision: snapshot,
            load_root=lambda: drive.root,
            root_folder_name=lambda: "Cadrumo - Ana",
            publish=drive,
            load_publication=lambda _publication: drive.retained,
            load_filing_snapshot=unused,
        )

    definition = build_google_review_operation_definition(factory)
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_google_review_operation_registration(definition),)
    )
    with (
        isolated_runtime_profile(tmp_path=tmp_path, bucket_id=str(PROFILE_ID)) as profile,
        bundled_indexed_authority().operation() as authority,
    ):
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=profile.repository
        )
        supervisor = operation_supervisor(
            registry=registry,
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="1" * 64,
            token="2" * 64,
            execution_timeout=timedelta(minutes=1),
            authority_operation=authority,
        )

        async def answer():
            operation_id = await supervisor.submit(
                OperationRequest[BaseModel](
                    definition_id=GOOGLE_REVIEW_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(PROFILE_ID)),
                    payload=GoogleReviewRequest(
                        profile_id=PROFILE_ID,
                        calculation_revision_id=selection.calculation_revision_id,
                        publication_id=publication_id,
                    ),
                ),
                operation_id="4" * 64,
            )
            waiting = await run_to_settlement(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None and drive.published == 0
            await supervisor.respond(_respond(pending, operation_id, apply=apply))
            settled = await supervisor.await_terminal(operation_id)
            receipt = settled.terminal_receipt
            assert receipt is not None
            if settled.terminal_condition is OperationTerminalCondition.SUCCEEDED:
                assert receipt.result_ref is not None
                return settled, await operands.resolve(receipt.result_ref, GoogleReviewExecutionResult)
            assert receipt.error_detail_ref is not None
            return settled, await operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1)

        settled, stored = asyncio.run(answer())
        return settled, stored, drive


def test_a_confirmed_publication_of_a_presented_revision_publishes_its_readable_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settled, result, drive = _answered(tmp_path, monkeypatch, apply=True)

    assert settled.terminal_condition is OperationTerminalCondition.SUCCEEDED
    assert settled.terminal_receipt is not None and settled.terminal_receipt.effect is OperationEffect.UPDATED
    assert drive.published == 1
    assert isinstance(result, GoogleReviewExecutionResult)
    assert result.result.spreadsheet_url == "https://docs.google.com/spreadsheets/d/native-sheet/edit"


def test_a_cancelled_publication_settles_as_cancelled_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settled, detail, drive = _answered(tmp_path, monkeypatch, apply=False)

    assert settled.terminal_condition is OperationTerminalCondition.REFUSED
    receipt = settled.terminal_receipt
    assert receipt is not None and receipt.effect is OperationEffect.NONE
    assert receipt.refusal_ref == "REFUSED_GOOGLE_REVIEW_DECLINED"
    assert drive.published == 0
    assert isinstance(detail, OperationErrorDetailV1)
    language = detail.refusal_words_language
    assert language is not None
    assert detail.refusal_words == tr("google_review.failure.cancelled", locale=language.value)
