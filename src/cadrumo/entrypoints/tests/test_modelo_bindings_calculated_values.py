"""The bindings preview carries the value the declaration's current calculation stored.

The calculation, the encrypted store, the read ports and the pinned authority
are the production ones; the taxpayer and the amounts are synthetic.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

from ...adapters.persistence.profile.tests.m130_source_support import seed_m130_income_transaction
from ...application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ...application.modelo.query_read_contracts import (
    ModeloBindingOverride,
    ModeloBindingResolvedRowV1,
    ModeloBindingsResolveProjection,
    ModeloBindingsResolveRequest,
    ModeloQueryReadPorts,
)
from ...application.modelo.query_read_operation import read_modelo_bindings_resolve
from ...application.modelo.typed_binding_validation import resolve_typed_bindings
from ...application.modelo.typed_query_contracts import ModeloBindingValueInvalidError
from ...application.operations.public_period import PublicPeriod
from ...core.authority_grade import RegistryAuthorityGrade
from ...core.errors.error_codes import public_error_context
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.schema_references import TemporalProjectionDirection
from ..modelo_query_read_operation_composition import build_modelo_query_read_ports
from .modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_INCOME_BINDING = "modelo-130-actividad-economica-ingresos-cumulative"
_PRIOR_YEAR_INCOME_BINDING = "irpf.previous_year_economic_activity_net_income"
_MODALITY_BINDING = "modelo-130-estimacion-directa-modalidad"
_MODALITY = "directa_normal"
_INCOME = Decimal("4321.50")


def _request(
    work: SeededOperatorWork, *, period: Period | None = None, overrides: tuple[ModeloBindingOverride, ...] = ()
) -> ModeloBindingsResolveRequest:
    return ModeloBindingsResolveRequest(
        profile_id=UUID(work.work_unit.bucket_id),
        modelo=str(work.work_unit.modelo),
        period=PublicPeriod.from_period(period or work.work_unit.period),
        overrides=overrides,
    )


def _preview(
    work: SeededOperatorWork, *, period: Period | None = None, overrides: tuple[ModeloBindingOverride, ...] = ()
) -> ModeloBindingsResolveProjection:
    return read_modelo_bindings_resolve(
        _request(work, period=period, overrides=overrides), build_modelo_query_read_ports, operation=work.operation
    )


def _row(preview: ModeloBindingsResolveProjection, binding_id: str) -> ModeloBindingResolvedRowV1:
    (row,) = (row for row in preview.bindings if row.binding_id == binding_id)
    return row


@pytest.fixture
def work(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SeededOperatorWork]:
    with seeded_operator_work(tmp_path_factory.mktemp("binding-values"), estimation_regime=_MODALITY) as seeded:
        year = seeded.work_unit.filing_year
        seed_m130_income_transaction(
            amount=_INCOME,
            filing_year=year,
            source_key="binding-values",
            value_date=date(year, 1, 15),
            bucket_id=seeded.work_unit.bucket_id,
        )
        yield seeded


def test_a_declaration_never_calculated_shows_no_value_instead_of_a_zero(work: SeededOperatorWork) -> None:
    preview = _preview(work)

    assert preview.calculation is None
    assert preview.bindings
    assert all(row.calculated is None and row.calculated_row_count == 0 for row in preview.bindings)


def test_the_preview_shows_what_the_current_calculation_stored_and_who_gave_it(work: SeededOperatorWork) -> None:
    work.recalculate()
    applied = work.apply(
        binding=(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=_PRIOR_YEAR_INCOME_BINDING),
                kind=ModeloEditBindingIntentKind.SET_OVERRIDE_VALUE,
                value=Decimal("15000"),
            ),
        )
    )
    assert applied.refusal is None
    stored = work.require_head()

    preview = _preview(work)

    assert preview.calculation is not None
    assert preview.calculation.calculation_revision_id == stored.calculation_revision_id
    assert preview.calculation.work_unit_id == work.work_unit_id
    assert preview.calculation.grade is RegistryAuthorityGrade.FILING
    assert preview.calculation.direction is TemporalProjectionDirection.AUTHORED

    income = _row(preview, _INCOME_BINDING).calculated
    assert income is not None
    assert Decimal(income.value) == _INCOME
    assert (income.supplied_by, income.grade, income.grade_cap_reason) == (
        "declared_source",
        RegistryAuthorityGrade.FILING,
        None,
    )
    typed = _row(preview, _PRIOR_YEAR_INCOME_BINDING).calculated
    assert typed is not None
    assert Decimal(typed.value) == Decimal("15000")
    assert typed.supplied_by == "person"
    modality = _row(preview, _MODALITY_BINDING).calculated
    assert modality is not None
    assert (modality.value, modality.supplied_by) == (_MODALITY, "declared_source")


def test_an_unsaved_override_stands_beside_the_stored_value_and_both_previews_agree(work: SeededOperatorWork) -> None:
    work.recalculate()
    overrides = (ModeloBindingOverride(binding_id=_INCOME_BINDING, value="9.99"),)

    preview = _preview(work, overrides=overrides)
    typed = resolve_typed_bindings(_request(work, overrides=overrides), build_modelo_query_read_ports, work.operation)

    row = _row(preview, _INCOME_BINDING)
    assert row.override == "9.99"
    assert row.calculated is not None
    assert Decimal(row.calculated.value) == _INCOME
    assert typed.bindings == preview.bindings
    assert typed.calculation == preview.calculation


def test_another_period_does_not_borrow_the_calculated_one(work: SeededOperatorWork) -> None:
    work.recalculate()

    preview = _preview(work, period=Period.from_year_and_code(work.work_unit.filing_year, "2T"))

    assert preview.calculation is None
    assert all(row.calculated is None for row in preview.bindings)


def test_an_override_of_an_undeclared_binding_is_refused_by_its_name_and_never_its_value(
    work: SeededOperatorWork,
) -> None:
    unknown = ModeloBindingOverride(binding_id="modelo-130-no-such-binding", value="private-figure")

    with pytest.raises(ModeloBindingValueInvalidError) as refused:
        resolve_typed_bindings(_request(work, overrides=(unknown,)), build_modelo_query_read_ports, work.operation)

    context = public_error_context(refused.value)
    assert context is not None
    assert context["binding_id"] == unknown.binding_id
    assert unknown.value not in str(context) and unknown.value not in str(refused.value)


def test_a_registry_refusal_with_no_override_sent_is_not_blamed_on_a_binding_value(work: SeededOperatorWork) -> None:
    failure = RegistryValidationError("the stored calculation cites an edition the registry refuses")

    def failing_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> ModeloQueryReadPorts:
        raise failure

    with pytest.raises(RegistryValidationError) as refused:
        resolve_typed_bindings(_request(work), failing_ports, work.operation)

    assert refused.value is failure
