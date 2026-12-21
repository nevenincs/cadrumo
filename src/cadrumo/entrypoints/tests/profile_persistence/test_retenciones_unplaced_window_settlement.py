"""A withholding quarter whose only retención cannot be placed settles the calculate operation as a refusal.

A received invoice states a retención and the movement paying it does not say
whether it pays rent or an activity's fee, so no retenciones box of the
periodic work-withholding return can be worked out, and the caller cannot
supply them. Submitted as the window submits it, the production calculate
definition under a real supervisor settles REFUSED on the unplaced-window code
with no effect, because it is refused before anything is written; it writes no
revision, its served words name the invoice, and its next step opens the
movement that needs its kind stated.

Real encrypted store, real published authority, real calculation engine. No doubles.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.errors import RetencionesWindowUnplacedError
from cadrumo.application.aggregation.tests.received_invoice_withholding_support import (
    NATURAL_PERSON_PROFESSIONAL_NIF,
    professional_fee_quarter,
)
from cadrumo.application.modelo.calculation_operation import (
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import ModeloWorkCalculateRequest
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.error_detail import OperationErrorDetailKind
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.next_step import OperationOpenMovementStepV1
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.form_codes import form_for_role
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.dependency_operation_gating_support import (
    settle_to_error_detail,
    supervisor_with_projections,
)
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440111"
_T0 = datetime(filing_year_envelope().horizon, 4, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def test_a_quarter_whose_only_retencion_is_unplaced_settles_refused_with_nothing_written(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    modelo = form_for_role("withholding.work_periodic", authority=operation)
    year = _T0.year
    # An employer pays income subject to withholding, which makes the return apply to the profile.
    seed_ready_profile(
        bucket_id=_BUCKET, at=_T0, facts=(UserProfileFact(path="withholding.has_employees", value=True),)
    )
    invoices, movements = professional_fee_quarter(
        year, tax_id=NATURAL_PERSON_PROFESSIONAL_NIF, irpf_category=None, bucket_id=_BUCKET, authority=operation
    )
    InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects).save(invoices, operation=operation)
    TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects).save(movements, operation=operation)
    (invoice,) = invoices.values()
    (movement,) = movements.values()
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=year, period="1T")
    work_unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=year,
        period=Period.from_year_and_code(year, "1T"),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=_T0,
        operation=operation,
    )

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
        receipt, detail = asyncio.run(
            settle_to_error_detail(
                supervisor,
                projections,
                OperationRequest[BaseModel](
                    definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
                    subject_ref=work_unit.work_unit_id,
                    payload=ModeloWorkCalculateRequest(work_unit_id=work_unit.work_unit_id, actor="operator-A"),
                ),
                definition_contract_digest=registration.contract.definition_contract_digest,
            )
        )

    refusal = get_registered_error_code(RetencionesWindowUnplacedError)
    assert refusal.code == "REFUSED_RETENCIONES_WINDOW_UNPLACED"
    assert receipt.condition is OperationTerminalCondition.REFUSED, receipt
    assert receipt.refusal_ref == refusal.code
    assert receipt.failure_error_code is None
    assert receipt.effect is OperationEffect.NONE
    assert detail.kind is OperationErrorDetailKind.REGISTERED_ERROR
    assert detail.error_code == refusal.code
    assert detail.refusal_words is not None
    assert invoice.invoice_number in detail.refusal_words
    assert str(modelo) in detail.refusal_words
    assert isinstance(detail.next_step, OperationOpenMovementStepV1)
    assert detail.next_step.transaction_id == movement.transaction_id
    assert not calculations.load(operation=operation).revisions
