"""Exact-address preflight proofs for filing projections."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.domain.calculations.registry.tests.published_authority import published_snapshot

from ....core.filing_projection_ref import (
    M303DifferentiatedDeductionProjectionField,
    M303DifferentiatedDeductionProjectionRef,
    M303Exonerado390ActivityField,
    M303Exonerado390ActivityProjectionRef,
    M303ProrrataActivityProjectionField,
    M303ProrrataActivityProjectionRef,
)
from ....core.modelo import Modelo
from ....core.result_disposition import ResultDisposition
from ....domain.calculations.export_field_kind import CasillaFieldKind
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.schema_base import CasillaDataType
from ....domain.calculations.registry.schema_exports import (
    ExportFieldDefinition,
    ExportLayoutDefinition,
    ExportRecordDefinition,
)
from ....domain.filing.errors import FilingExportValidationError
from ..producer_snapshot import build_filing_producer_snapshot
from ..projection import (
    FilingProjectionPlan,
    FilingProjectionValue,
    FilingRecordRenderContext,
    build_m303_filing_projection_plan,
    project_filing_record,
    require_regimen_snapshot_matches_registry,
)
from ..record_renderer import preflight_projection_plan
from .producer_snapshot_support import (
    elections,
    m303_filing_facts,
    m303_profile,
    producer_snapshot_presenter,
    taxpayer_identity,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@pytest.fixture(autouse=True)
def _generation_pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Run every test inside one generation-pinned authority operation."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


# The layout below is synthetic -- it exists to give the preflight an exact
# address to bind -- but a FilingRecordRenderContext must hang off a REAL
# snapshot, because its validator checks layout ownership by identity. The
# snapshot is therefore a carrier, and the only thing it must be is a
# coordinate the authority still admits at filing grade. Modelo 303 / 2025 is
# used because it files and because the projections under test are M303's own,
# so the carrier and the subject now name the same modelo.
_CARRIER_MODELO = "303"
_CARRIER_YEAR = 2025
_CARRIER_PERIOD = "4T"
_CARRIER_LEGAL_REFS = ("orden-eha-3786-2008:art-1",)
_CARRIER_SOURCE_REFS = ("aeat-dr-303-2025",)


def _projection_authority() -> tuple[FilingRecordRenderContext, M303ProrrataActivityProjectionRef]:
    reference = M303ProrrataActivityProjectionRef(
        projection_kind="m303_prorrata_activity",
        slot=1,
        field=M303ProrrataActivityProjectionField.CNAE,
        casilla_id="500",
    )
    field = ExportFieldDefinition(
        id="projection-field",
        offset=1,
        length=4,
        kind=CasillaFieldKind.PROJECTION,
        projection_ref=reference,
        data_type=CasillaDataType.TEXT,
        required=True,
        padding="right_space",
        justification="left",
        signed=False,
        legal_refs=_CARRIER_LEGAL_REFS,
        source_refs=_CARRIER_SOURCE_REFS,
    )
    record = ExportRecordDefinition(
        id="projection-record",
        record_type="detalle",
        order=1,
        encoding="iso-8859-1",
        line_ending="none",
        repeat="projection_rows",
        fields=(field,),
    )
    layout = ExportLayoutDefinition(
        id="projection-layout",
        format="fixed_width",
        records=(record,),
        legal_refs=_CARRIER_LEGAL_REFS,
        source_refs=_CARRIER_SOURCE_REFS,
    )
    base = published_snapshot(_CARRIER_MODELO, filing_year=_CARRIER_YEAR, period=_CARRIER_PERIOD)
    snapshot = base.model_copy(update={"revision": base.revision.model_copy(update={"export_layouts": (layout,)})})
    return FilingRecordRenderContext(
        registry_snapshot=snapshot,
        layout=layout,
        record=record,
        occurrence=1,
    ), reference


def test_projection_value_refuses_raw_reference_and_nonpositive_occurrence() -> None:
    context, reference = _projection_authority()
    payload = {
        "projection_ref": reference.model_dump(mode="python"),
        "record_id": context.record.id,
        "occurrence": 1,
        "value": "722",
    }
    with pytest.raises(ValidationError, match="actual typed projection_ref"):
        FilingProjectionValue.model_validate(payload)
    with pytest.raises(ValidationError, match="greater than 0"):
        FilingProjectionValue(projection_ref=reference, record_id=context.record.id, occurrence=0, value="722")


def test_projection_preflight_accepts_only_the_exact_address_bijection() -> None:
    context, reference = _projection_authority()
    value = FilingProjectionValue(
        projection_ref=reference,
        record_id=context.record.id,
        occurrence=1,
        value="722",
    )
    assert preflight_projection_plan(FilingProjectionPlan(contexts=(context,), values=(value,))) == {
        (context.record.id, 1, reference): "722",
    }

    for invalid_values in (
        (),
        (value, value),
        (
            value,
            value.model_copy(
                update={
                    "projection_ref": M303DifferentiatedDeductionProjectionRef(
                        projection_kind="m303_differentiated_deduction",
                        slot=1,
                        field=M303DifferentiatedDeductionProjectionField.TOTAL,
                        casilla_id="599",
                    ),
                },
            ),
        ),
        (value.model_copy(update={"record_id": "other-record"}),),
        (value.model_copy(update={"occurrence": 2}),),
    ):
        with pytest.raises(FilingExportValidationError):
            preflight_projection_plan(FilingProjectionPlan(contexts=(context,), values=invalid_values))

    with pytest.raises(FilingExportValidationError, match="duplicate record occurrences"):
        preflight_projection_plan(FilingProjectionPlan(contexts=(context, context), values=(value,)))


def test_render_context_and_m303_builder_refuse_nonowned_or_cross_period_authority(
    operation: PinnedAuthorityOperation,
) -> None:
    context, _reference = _projection_authority()
    # A real snapshot that does NOT own the synthetic layout: same coordinate,
    # but its own declared export layouts, so the ownership check must fire.
    unrelated_snapshot = published_snapshot(_CARRIER_MODELO, filing_year=_CARRIER_YEAR, period=_CARRIER_PERIOD)
    with pytest.raises(ValidationError, match="layout is not owned"):
        FilingRecordRenderContext(
            registry_snapshot=unrelated_snapshot,
            layout=context.layout,
            record=context.record,
            occurrence=1,
        )

    producer = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id="12345678Z",
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=m303_filing_facts(period_code="1T"),
        authority=operation,
    )
    snapshot_2026 = published_snapshot("303", filing_year=2026, period="1T")
    snapshot_2025 = published_snapshot("303", filing_year=2025, period="4T")
    with pytest.raises(FilingExportValidationError, match="filing period"):
        build_m303_filing_projection_plan(
            registry_snapshot=snapshot_2025,
            layout=context.layout,
            producer_snapshot=producer,
            authority=operation,
        )
    with pytest.raises(FilingExportValidationError, match="layout is not owned"):
        build_m303_filing_projection_plan(
            registry_snapshot=snapshot_2026,
            layout=context.layout,
            producer_snapshot=producer,
            authority=operation,
        )
    mixed_ref = M303DifferentiatedDeductionProjectionRef(
        projection_kind="m303_differentiated_deduction",
        slot=1,
        field=M303DifferentiatedDeductionProjectionField.TOTAL,
        casilla_id="599",
    )
    admitted_ref = context.record.fields[0].projection_ref
    assert admitted_ref is not None
    unsupported_third_family = M303Exonerado390ActivityProjectionRef(
        projection_kind="m303_exonerado_390_activity",
        slot=1,
        field=M303Exonerado390ActivityField.ACTIVITY_CODE,
    )
    with pytest.raises(FilingExportValidationError, match="mixes or uses an unsupported"):
        project_filing_record(
            registry_snapshot=snapshot_2026,
            layout=context.layout,
            record=context.record,
            refs=(admitted_ref, mixed_ref, unsupported_third_family),
            producer_snapshot=producer,
            authority=operation,
        )


@pytest.mark.parametrize(
    "orden_update",
    (
        {"ejercicio": 2025},
        {"registry_revision_id": "wrong-revision"},
        {"source_ref": "wrong-source"},
    ),
)
def test_m303_projection_refuses_wrong_annual_orden_authority(orden_update: dict[str, object]) -> None:
    producer = build_filing_producer_snapshot(
        modelo=Modelo("303"),
        taxpayer_tax_id="12345678Z",
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.NEGATIVA),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=m303_filing_facts(),
        authority=pinned_operation_for_tests(),
    )
    facts = producer.m303_filing_facts
    assert facts is not None
    evidence = facts.regimen_simplificado
    regimen_snapshot = evidence.regimen_snapshot
    wrong_regimen_snapshot = regimen_snapshot.model_copy(
        update={"orden": regimen_snapshot.orden.model_copy(update=orden_update)},
    )
    wrong_evidence = evidence.model_copy(update={"regimen_snapshot": wrong_regimen_snapshot})
    wrong_facts = facts.model_copy(update={"regimen_simplificado": wrong_evidence})
    wrong_producer = producer.model_copy(update={"m303_filing_facts": wrong_facts})
    snapshot = published_snapshot("303", filing_year=2026, period="1T")

    with pytest.raises(FilingExportValidationError, match="annual Orden"):
        require_regimen_snapshot_matches_registry(snapshot, wrong_producer)
