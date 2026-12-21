"""A work-withholding quarter with nothing recorded calculates at zero, and is released once the profile states it.

The production calculate and revision-read definitions run under a real
supervisor over the real encrypted store and the published authority. A quarter
the profile states paid nothing subject to retención calculates every box at
zero, its provenance naming that statement, and nothing withholds checking it.
An unstated one calculates the same zeros (RIRPF art. 108.1: no return is
presented for such a quarter, but one is due where income was paid without
retención, which empty records cannot tell apart), and its note withholds
checking, exporting and recording until the profile states the quarter. Before
any calculation, the revision read says the declaration holds no calculation
yet, rather than that a choice of revision matched nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.m111_no_retenciones import M111_NO_RETENCIONES_PROFILE_PATH
from cadrumo.application.modelo.calculation_note_gate import (
    ModeloCalculationBlockedError,
    require_work_unit_calculation_unblocked,
)
from cadrumo.application.modelo.calculation_operation import (
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.revision_selection_operation import (
    MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
    ModeloWorkRevisionRequest,
    build_modelo_work_revision_definition,
    build_modelo_work_revision_registration,
)
from cadrumo.application.modelo.selectors import (
    ModeloCalculationRevisionSelector,
    ModeloWorkNotCalculatedError,
    select_exportable_revision,
    select_modelo_calculation_revision,
)
from cadrumo.application.modelo.verification_repository_ports import VerificationRepositoryBundle
from cadrumo.application.modelo.work_calculation_contracts import ModeloWorkCalculateRequest
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.operations import OperationTerminalCondition, profile_operation_subject
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.form_codes import form_for_role
from cadrumo.domain.modelos.calculation_revision import CalculationRevision
from cadrumo.domain.modelos.calculation_revision_sources import CalculationNoteSentence
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.entrypoints.tests.dependency_operation_gating_support import (
    settle_to_error_detail,
    supervisor_with_projections,
)
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.operations.tests.supervision_support import run_to_settlement
from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .verification_repository_support import build_test_verification_repository_bundle

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440112"
_T0 = datetime(_HORIZON, 4, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _work_unit(
    objects: SecureObjectRepository, *, stated: bool, operation: PinnedAuthorityOperation
) -> tuple[WorkUnit, str]:
    """Seed an employer's profile and its first-quarter declaration; return it with the statement's source reference."""
    modelo = form_for_role("withholding.work_periodic", authority=operation)
    year = _T0.year
    facts = [UserProfileFact(path="withholding.has_employees", value=True)]
    if stated:
        facts.append(UserProfileFact(path=M111_NO_RETENCIONES_PROFILE_PATH, value=f"{year}:1T"))
    seed_ready_profile(bucket_id=_BUCKET, at=_T0, facts=tuple(facts))
    snapshot = published_authority_operation().snapshot(modelo, filing_year=year, period="1T")
    unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=year,
        period=Period.from_year_and_code(year, "1T"),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(
            work_unit_repository=WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=objects),
            bucket_event_repository=BucketEventHistoryRepository(objects=objects),
        ),
        clock=_T0,
        operation=operation,
    )
    return unit, f"profile:{_BUCKET}:{M111_NO_RETENCIONES_PROFILE_PATH}:{year}:1T"


def _calculate(
    objects: SecureObjectRepository, tmp_path: Path, unit: WorkUnit, *, operation: PinnedAuthorityOperation
) -> CalculationRevision:
    """Settle the production calculate definition on ``unit`` and return the one revision it wrote."""
    calculations = CalculationRevisionCatalogueRepository(objects=objects)
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=objects),
        calculation_repository=calculations,
        bucket_event_repository=BucketEventHistoryRepository(objects=objects),
    ) as ports:
        definition = build_modelo_work_calculate_definition(
            calculation_action_ports_factory=lambda **_composition: ports,
            attachment_store_factory=lambda _bucket_id: AttachmentStore(objects=objects),
        )
        supervisor, _projections = supervisor_with_projections(
            tmp_path=tmp_path,
            profile_objects=objects,
            authority_operation=operation,
            registry=OperationRegistry(
                definitions=(definition,),
                public_registrations=(build_modelo_work_calculate_registration(definition),),
            ),
        )

        async def settle() -> OperationTerminalCondition:
            operation_id = await supervisor.submit(
                OperationRequest[BaseModel](
                    definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
                    subject_ref=unit.work_unit_id,
                    payload=ModeloWorkCalculateRequest(work_unit_id=unit.work_unit_id, actor="operator-A"),
                ),
                operation_id="5" * 64,
            )
            receipt = (await run_to_settlement(supervisor, operation_id)).terminal_receipt
            assert receipt is not None
            return receipt.condition

        assert asyncio.run(settle()) is OperationTerminalCondition.SUCCEEDED

    (revision,) = calculations.load(operation=operation).revisions.values()
    return revision


def _assert_every_box_zero(revision: CalculationRevision) -> None:
    boxes = {str(casilla): value for casilla, value in revision.casilla_values.items()}
    assert {boxes[number] for number in ("07", "08", "09", "28", "30")} == {Decimal("0")}


def test_a_stated_quarter_calculates_at_zero_with_the_statement_in_its_provenance(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    unit, statement = _work_unit(secure_objects, stated=True, operation=operation)

    revision = _calculate(secure_objects, tmp_path, unit, operation=operation)

    _assert_every_box_zero(revision)
    assert statement in {row.source_ref for row in revision.source_provenance}
    reasons = {issue.reason for issue in revision.source_issues}
    assert "withholding_period_attested_empty" in reasons
    assert "withholding_period_unstated_empty" not in reasons
    # The zero is proven, so its note withholds nothing.
    for action in ("verify", "export", "file"):
        require_work_unit_calculation_unblocked(work_unit=unit, revision=revision, action=action, operation=operation)


def test_an_unstated_quarter_calculates_at_zero_and_waits_for_the_profile_before_it_is_checked(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    unit, statement = _work_unit(secure_objects, stated=False, operation=operation)

    revision = _calculate(secure_objects, tmp_path, unit, operation=operation)

    _assert_every_box_zero(revision)
    assert statement not in {row.source_ref for row in revision.source_provenance}
    (note,) = [issue for issue in revision.source_issues if issue.reason == "withholding_period_unstated_empty"]
    assert note.fact is not None
    assert note.fact.sentence is CalculationNoteSentence.WITHHOLDING_PERIOD_UNSTATED_EMPTY
    assert dict(note.fact.values)["field"] == M111_NO_RETENCIONES_PROFILE_PATH
    assert "withholding_period_attested_empty" not in {issue.reason for issue in revision.source_issues}
    for action in ("verify", "export", "file"):
        with pytest.raises(ModeloCalculationBlockedError) as blocked:
            require_work_unit_calculation_unblocked(
                work_unit=unit, revision=revision, action=action, operation=operation
            )
        assert (
            blocked.value.translated_message
            == "application.modelo.calc_diagnostic.withholding_period_unstated_empty.what"
        )


def test_reading_the_calculation_of_an_uncalculated_declaration_says_none_exists_yet(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    unit, _statement = _work_unit(secure_objects, stated=False, operation=operation)

    def bundle(
        _profile_id: str,
        *,
        operation: PinnedAuthorityOperation,
        mutation_writer: Callable[[Callable[[], None]], None] | None = None,
    ) -> VerificationRepositoryBundle:
        del operation, mutation_writer
        return build_test_verification_repository_bundle()

    definition = build_modelo_work_revision_definition(bundle)
    registration = build_modelo_work_revision_registration(definition, bundle)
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
                definition_id=MODELO_WORK_REVISION_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(_BUCKET),
                payload=ModeloWorkRevisionRequest(profile_id=UUID(_BUCKET), work_unit_id=unit.work_unit_id),
            ),
            definition_contract_digest=registration.contract.definition_contract_digest,
        )
    )

    refusal = get_registered_error_code(ModeloWorkNotCalculatedError)
    assert refusal.code == "REFUSED_MODELO_WORK_NOT_CALCULATED"
    assert receipt.condition is OperationTerminalCondition.REFUSED, receipt
    assert receipt.refusal_ref == refusal.code
    assert detail.error_code == refusal.code
    verdict = detail.precondition_verdict()
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.work.calculate"


def test_no_choice_of_revision_finds_one_in_an_uncalculated_declaration(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    unit, _statement = _work_unit(secure_objects, stated=False, operation=operation)
    calculations = CalculationRevisionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)

    refusals: list[ModeloWorkNotCalculatedError] = []
    for selector in ModeloCalculationRevisionSelector:
        if selector is ModeloCalculationRevisionSelector.EXPLICIT:
            continue
        with pytest.raises(ModeloWorkNotCalculatedError) as refused:
            select_modelo_calculation_revision(
                unit, selector=selector, calculation_repository=calculations, operation=operation
            )
        refusals.append(refused.value)
    with pytest.raises(ModeloWorkNotCalculatedError) as export_refused:
        select_exportable_revision(unit, calculation_repository=calculations, operation=operation)

    for refusal in (*refusals, export_refused.value):
        facts = {key: str(value) for key, value in (refusal.context or {}).items()}
        for language in OutputLanguage:
            words = tr(str(refusal.translated_message), locale=language.value, **facts)
            assert str(unit.modelo) in words
            assert facts["period"] in words
            assert "%{" not in words
