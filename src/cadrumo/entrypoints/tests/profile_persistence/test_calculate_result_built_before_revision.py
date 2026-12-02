"""The calculate operation builds its public result before it writes the revision.

A calculation whose public result cannot be built settles failed with no
revision written: the work unit keeps no head, the catalogue holds no draft and
the profile history records no calculation. The same calculation whose result
builds settles succeeded and updated, and the revision its result names is the
one the work unit's head points to.

The calculate definition runs under a real supervisor over the real encrypted
store, published authority and source mesh; the result is read back the way
another process reads it. The one substitute is the public result projector,
which raises the validation error the result model gives for a result it cannot
hold, the failure a filer met on a Modelo 130 quarter. Synthetic records only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.operations.tests.supervision_support import run_to_settlement
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo import calculation_operation
from cadrumo.application.modelo.calculate_input import ModeloWorkCalculationServiceResult
from cadrumo.application.modelo.calculation_operation import (
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.calculation_request_fields import (
    ModeloCalculationInputFieldsV1,
    ModeloCalculationOverride,
)
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculateCallerContext,
    ModeloWorkCalculatePublicResultV3,
    ModeloWorkCalculateReplacedHead,
    ModeloWorkCalculateRequest,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.core.period import Period
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.entrypoints.tests.dependency_operation_gating_support import supervisor_with_projections
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.ready_profile_support import seed_persona_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440195"
#: Estimación directa simplificada, one professional activity of IAE 763.
_PERSONA = "intracomunitario-desarrollador"
#: The carries a first quarter states, each as zero, so the quarter calculates from its own sources.
_STATED_CARRIES = (
    "irpf.previous_year_economic_activity_net_income",
    "modelo-130-resultados-negativos-anteriores",
    "modelo-130-pagos-fraccionados-anteriores",
)


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _unbuildable_public_result(
    result: ModeloWorkCalculationServiceResult,
    *,
    operation: PinnedAuthorityOperation,
    replaced_head: ModeloWorkCalculateReplacedHead | None = None,
) -> ModeloWorkCalculatePublicResultV3:
    del result, operation, replaced_head
    return ModeloWorkCalculatePublicResultV3.model_validate({})


def test_a_result_that_cannot_be_built_writes_no_revision_and_one_that_builds_publishes_it(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    year = filing_year_envelope().horizon
    kept_at = datetime(year, 4, 2, 9, 0, tzinfo=UTC)
    seed_persona_profile(_PERSONA, bucket_id=_BUCKET, at=kept_at)
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo="130",
        filing_year=year,
        period=Period.from_year_and_code(year, "1T"),
        revision_id=operation.snapshot("130", filing_year=year, period="1T").revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=kept_at,
        operation=operation,
    )

    def calculated_events() -> list[str]:
        return [
            event.object_id
            for event in events.load().events.values()
            if event.event_type is BucketEventType.MODELO_CALCULATION_CREATED
        ]

    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        bucket_event_repository=events,
    ) as ports:
        definition = build_modelo_work_calculate_definition(
            calculation_action_ports_factory=lambda **_composition: ports,
            attachment_store_factory=lambda _bucket_id: AttachmentStore(objects=secure_objects),
        )
        registration = build_modelo_work_calculate_registration(definition)
        supervisor, projections = supervisor_with_projections(
            tmp_path=tmp_path,
            profile_objects=secure_objects,
            authority_operation=operation,
            registry=OperationRegistry(definitions=(definition,), public_registrations=(registration,)),
        )
        request = OperationRequest[BaseModel](
            definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            subject_ref=unit.work_unit_id,
            payload=ModeloWorkCalculateRequest(
                work_unit_id=unit.work_unit_id,
                actor="operator-A",
                caller_context=ModeloWorkCalculateCallerContext.EXPLICIT,
                inputs=ModeloCalculationInputFieldsV1(
                    binding_overrides=tuple(ModeloCalculationOverride(key=key, value="0") for key in _STATED_CARRIES)
                ),
            ),
        )

        async def settle(operation_id: str) -> tuple[OperationTerminalCondition, OperationEffect, object]:
            submitted = await supervisor.submit(request, operation_id=operation_id)
            terminal = await run_to_settlement(supervisor, submitted)
            receipt = terminal.terminal_receipt
            assert receipt is not None
            if receipt.condition is not OperationTerminalCondition.SUCCEEDED:
                return receipt.condition, receipt.effect, None
            assert registration.contract.result_schema is not None
            resolved = await projections.resolve(
                OperationResultProjectionRequestV1(
                    operation_id=submitted,
                    terminal_revision=terminal.revision,
                    definition_contract_digest=registration.contract.definition_contract_digest,
                    result_schema=registration.contract.result_schema,
                ),
                ModeloWorkCalculatePublicResultV3,
            )
            return receipt.condition, receipt.effect, resolved

        with monkeypatch.context() as patched:
            patched.setattr(calculation_operation, "calculation_public_result", _unbuildable_public_result)
            condition, effect, _ = asyncio.run(settle("a" * 64))

        assert condition is OperationTerminalCondition.FAILED
        assert effect is OperationEffect.NONE
        assert not calculations.load(operation=operation).revisions
        assert work_units.load().work_units[unit.work_unit_id].current_calculation_revision_id is None
        assert calculated_events() == []

        condition, effect, resolved = asyncio.run(settle("b" * 64))

    assert condition is OperationTerminalCondition.SUCCEEDED
    assert effect is OperationEffect.UPDATED
    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    published = resolved.projection
    assert isinstance(published, ModeloWorkCalculatePublicResultV3)
    assert published.revision_published
    head = work_units.load().work_units[unit.work_unit_id].current_calculation_revision_id
    assert head == published.calculation_revision_id
    assert set(calculations.load(operation=operation).revisions) == {head}
    assert calculated_events() == [head]
