"""A Google review refused for a profile with no Google account records the words and sign-in step it served."""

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
    GoogleReviewOperationPorts,
    GoogleReviewRequest,
    google_account_required,
)
from cadrumo.application.export.managed_artifact_ports import ArtifactCreationReceipt
from cadrumo.application.export.review_snapshot import CalculationReviewSelection
from cadrumo.application.export.tests.review_publication_fixture import acceptance_snapshot
from cadrumo.application.operations import profile_guard
from cadrumo.application.operations.error_detail import OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.next_step import OperationSignInGoogleStepV1
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile import capabilities
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority

from .supervision_support import run_to_settlement
from .supervisor_test_support import operation_repositories, operation_supervisor

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

PROFILE_ID = UUID("a0347100-3a01-4b0a-aeee-347102030141")


def test_a_profile_without_google_keeps_the_served_sentence_and_sign_in_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt names the registered code; the sentence and the sign-in step reach a frontend through the detail."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(PROFILE_ID))
    monkeypatch.setattr(
        capabilities, "resolve_active_capability", lambda _capability, *, operation: SimpleNamespace(enabled=True)
    )
    fixture = acceptance_snapshot()
    selection = fixture.selection
    assert isinstance(selection, CalculationReviewSelection)
    revision_id = selection.calculation_revision_id
    snapshot = fixture.model_copy(update={"selection": selection.model_copy(update={"profile_id": PROFILE_ID})})

    def no_drive_folder() -> ArtifactCreationReceipt:
        raise google_account_required()

    def unused(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("a refused review must not publish or read a publication")

    def factory(*, profile_id, operation: PinnedAuthorityOperation) -> GoogleReviewOperationPorts:
        return GoogleReviewOperationPorts(
            profile_id=profile_id,
            operation=operation,
            load_snapshot=lambda _revision: snapshot,
            load_root=no_drive_folder,
            root_folder_name=lambda: "Cadrumo",
            publish=unused,
            load_publication=unused,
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

        async def settle() -> None:
            operation_id = await supervisor.submit(
                OperationRequest[BaseModel](
                    definition_id=GOOGLE_REVIEW_OPERATION_DEFINITION_ID,
                    subject_ref=profile_operation_subject(str(PROFILE_ID)),
                    payload=GoogleReviewRequest(
                        profile_id=PROFILE_ID,
                        calculation_revision_id=revision_id,
                        publication_id=uuid4(),
                    ),
                ),
                operation_id="4" * 64,
            )
            await run_to_settlement(supervisor, operation_id)
            settled = await supervisor.inspect(operation_id)
            assert settled.terminal_condition is OperationTerminalCondition.REFUSED
            receipt = settled.terminal_receipt
            assert receipt is not None
            assert receipt.effect is OperationEffect.NONE
            assert receipt.refusal_ref == "REFUSED_GOOGLE_REVIEW_ACCOUNT_REQUIRED"
            assert receipt.error_detail_ref is not None
            detail = await operands.resolve(receipt.error_detail_ref, OperationErrorDetailV1)
            assert detail.error_code == receipt.refusal_ref
            language = detail.refusal_words_language
            assert language is not None
            assert detail.refusal_words == tr("google_review.account_required", locale=language.value)
            assert detail.next_step == OperationSignInGoogleStepV1(
                words=tr("google_review.next_step.sign_in", locale=language.value)
            )

        asyncio.run(settle())
