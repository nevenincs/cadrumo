"""An export archive refused before anything is written settles refused, with no effect and served words.

The archive build runs the export's preconditions before any write. A refusal
raised there changed nothing, so under the production supervisor it settles
REFUSED with effect NONE and the served sentence, never as a failure whose
effect is unknown: a desktop holds every action of a declaration whose write
may have changed records, and a refusal must not hold it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from pathlib import Path

import pytest

from ...adapters.persistence.profile.buckets import BucketEventHistoryRepository
from ...adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from ...application.modelo.export_archive_operation import (
    MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID,
    ModeloExportArchiveBuildRequest,
)
from ...application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from ...application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from ...domain.buckets.event import BucketEvent, BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from . import modelo_operation_test_support
from .registered_executor_case_support import (
    OperationRuntimeCloseWitness,
    conformance_operation_runtime,
    family_environment_for_operation,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_ARCHIVE = MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID


def _exported(events: Iterable[BucketEvent]) -> set[str]:
    return {event.event_id for event in events if event.event_type is BucketEventType.MODELO_EXPORTED}


def test_an_archive_of_an_unchecked_calculation_settles_refused_with_no_effect(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    with (
        family_environment_for_operation(_ARCHIVE),
        conformance_operation_runtime(tmp_path / "runtime", cleanup=OperationRuntimeCloseWitness()) as (
            driver,
            registry,
            profile_id,
        ),
    ):
        revision_id = modelo_operation_test_support.seeded_modelo_calculation_revision(profile_id, operation=operation)
        revision = CalculationRevisionCatalogueRepository().load(operation=operation).get(revision_id)
        assert revision is not None
        output = tmp_path / "archives" / "archive.zip"
        events_before = BucketEventHistoryRepository().load()
        payload = ModeloExportArchiveBuildRequest(
            profile_id=profile_id,
            calculation_revision_id=revision.calculation_revision_id,
            output_path=str(output),
            actor=modelo_operation_test_support.MODELO_OPERATION_TEST_ACTOR,
        )

        _submitted, observed = asyncio.run(
            driver.run(definition_id=_ARCHIVE, subject_ref=revision.work_unit_id, payload=payload)
        )
        contract = registry.lookup_public_contract(_ARCHIVE)
        resolved = asyncio.run(
            driver.services.result.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=observed.projection.operation_id,
                    terminal_revision=observed.projection.revision,
                    definition_contract_digest=contract.definition_contract_digest,
                    result_schema=operation_error_detail_schema(),
                ),
                OperationErrorDetailV1,
            )
        )
        events_after = BucketEventHistoryRepository().load()

    projection = observed.projection
    assert projection.lifecycle is OperationLifecycle.TERMINAL
    assert projection.terminal_condition is OperationTerminalCondition.REFUSED
    assert projection.refusal_ref == "REFUSED_MODELO_REVISION_NOT_SEALED"
    assert projection.effect is OperationEffect.NONE
    assert projection.result_ref is None
    assert not output.exists()
    assert not output.parent.exists()
    assert _exported(events_after.events.values()) == _exported(events_before.events.values())

    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    detail = resolved.projection
    assert isinstance(detail, OperationErrorDetailV1)
    assert detail.error_code == "REFUSED_MODELO_REVISION_NOT_SEALED"
    assert detail.refusal_words is not None and detail.refusal_words.strip()
