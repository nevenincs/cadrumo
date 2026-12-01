"""Modelo 303's régimen general Tipo % boxes [02], [05] and [08] carry their row's rate in the fichero BOE.

The design that leaves the three boxes free (three integers and two decimals)
has the record write each box's value, so the calculation states the row's
rate whether or not the row carries a base. Every later design prints the boxes
as constants the record writes itself, and there the boxes stay operator entry.
The expected rate is the ordinary Spanish tier rate the IVA rate schedule
publishes for the quarter, an oracle independent of the Modelo 303 parameters
the calculation reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Final

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.modelo import Modelo
from ....core.period import Period
from ....core.prior_domiciliation_election import PriorDomiciliationElection
from ....core.result_disposition import ResultDisposition
from ....domain.bienes_inversion.tests.explicit_parameters import params_for
from ....domain.calculations.export_field_kind import CasillaFieldKind
from ....domain.calculations.registry.errors import FilingYearOutsideSupportEnvelopeError
from ....domain.calculations.registry.ids import BindingId, RelationId
from ....domain.calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from ....domain.calculations.registry.m303_schema_vocabulary import m303_regime_composition_simplified_scope
from ....domain.calculations.registry.schema_exports import ExportFieldDefinition, ExportLayoutDefinition
from ....domain.filing.protocols import ModeloInputValue
from ....domain.filing.schema import ModeloDraft
from ....domain.iva.lookup import lookup_rate
from ....domain.iva.regimen_simplificado_rows import (
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from ....domain.iva.schema import EUMemberState, IvaRateKind
from ....domain.modelos.calculation_revision_m303_handoff import M303FilingInstanceEvidence
from ....domain.submission.models import ModeloDraftStatus
from ...aggregation.m303_arrivals import M303SupplierRegimeArrival, resolve_m303_prorrata_transition_arrival
from ...calculations.tests.filing_evidence import regimen_simplificado_filing_evidence
from ..draft_construction import build_draft
from ..export import render_filing_layout
from ..export_producer import filing_producer_values
from ..producer_snapshot import M303FilingFacts, build_filing_producer_snapshot
from ..runtime import ModeloOperatorProfile, RegistrySchemaAccessor, build_runtime_schema_provider
from .export_support import field_slice
from .producer_snapshot_support import (
    TAXPAYER_TAX_ID,
    elections,
    empty_m303_export_arrivals,
    m303_exonerado_390_evidence,
    m303_profile,
    producer_snapshot_presenter,
    taxpayer_identity,
)

pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_MODELO: Final = "303"
_QUARTERS: Final = ("1T", "2T", "3T", "4T")
_ES: Final = EUMemberState.from_registry("es")
#: Each régimen general row's Tipo % box and the ordinary tier the row declares.
_TIPO_BOX_TIER: Final[Mapping[CasillaId, IvaRateKind]] = {
    validated_casilla_id("02"): IvaRateKind("super_reduced"),
    validated_casilla_id("05"): IvaRateKind("reduced"),
    validated_casilla_id("08"): IvaRateKind("general"),
}
#: The ledger base and cuota each row's carriers read, by tier.
_ROW_CARRIERS: Final = {"super-reducido": "super_reduced", "reducido": "reduced", "general": "general"}


def _provider(period: Period, operation: PinnedAuthorityOperation) -> RegistrySchemaAccessor:
    return build_runtime_schema_provider(
        filing_year=period.filing_year, period=period, modelos=(_MODELO,), operation=operation
    )


def _supported_quarters() -> tuple[Period, ...]:
    support = published_supported_filing_years()
    assert support is not None
    quarters: list[Period] = []
    with bundled_indexed_authority().operation() as operation:
        for year in sorted(support.years):
            for code in _QUARTERS:
                try:
                    operation.snapshot(_MODELO, filing_year=year, period=code)
                except FilingYearOutsideSupportEnvelopeError:
                    continue
                quarters.append(Period.from_year_and_code(year, code))
    return tuple(quarters)


def _tipo_field(layout: ExportLayoutDefinition, casilla_id: CasillaId) -> tuple[str, ExportFieldDefinition] | None:
    for record in layout.records:
        for field in record.fields:
            if field.casilla_id == casilla_id:
                return record.id, field
    return None


def _ordinary_rate(casilla_id: CasillaId, period: Period, operation: PinnedAuthorityOperation) -> Decimal:
    return lookup_rate(_ES, _TIPO_BOX_TIER[casilla_id], period.end_date, operation=operation).pct


def _wire(rate: Decimal) -> bytes:
    """A Tipo % slot's five digits: three integers and two implied decimals."""
    return f"{int(rate.scaleb(2)):05d}".encode("ascii")


def _draft(period: Period, operation: PinnedAuthorityOperation, *, with_bases: bool) -> ModeloDraft:
    zero = Decimal("0.00")
    inputs: dict[CasillaId | BindingId | RelationId, ModeloInputValue] = {
        "modelo-303-iva-soportado-interiores-cuota": zero,
        "modelo-303-iva-autorepercutido-intracomunitaria-cuota": zero,
        "modelo-303-compensacion-pendiente-anteriores": zero,
        "modelo-303-autoconsumo-promotor-base": zero,
        "modelo-303-profile-state-attribution-ratio": Decimal("100"),
        "decl.ejercicio": Decimal(period.filing_year),
        "decl.periodo": period.code,
    }
    for carrier, tier in _ROW_CARRIERS.items():
        box = next(box for box, kind in _TIPO_BOX_TIER.items() if kind == IvaRateKind(tier))
        base = Decimal("1000.00") if with_bases else zero
        cuota = (base * _ordinary_rate(box, period, operation) / 100).quantize(zero)
        inputs[f"iva.repercutido.{carrier}.base"] = base
        inputs[f"iva.repercutido.{carrier}"] = cuota
        inputs[f"modelo-303-iva-repercutido-{carrier}-cuota"] = cuota
    draft = build_draft(
        modelo=_MODELO,
        period=period,
        profile=ModeloOperatorProfile(tax_id=TAXPAYER_TAX_ID, display_name="Tipo box export"),
        inputs=inputs,
        schema_provider=_provider(period, operation),
    )
    return draft.model_copy(update={"status": ModeloDraftStatus.APROBADO})


def _filing_facts(period: Period, operation: PinnedAuthorityOperation) -> M303FilingFacts:
    register, bienes_register, regularisation = empty_m303_export_arrivals(period.filing_year)
    scope = M303RegimenSimplificadoScopeDecision(
        scope=m303_regime_composition_simplified_scope("general", authority=operation),
    )
    regimen = regimen_simplificado_filing_evidence(
        period=period,
        scope_decision=scope,
        rows=RegimenSimplificadoFilingRows(ejercicio=period.filing_year, activities=()),
        regimen_snapshot=resolve_m303_regimen_simplificado_snapshot(
            registry_snapshot=operation.snapshot(_MODELO, filing_year=period.filing_year, period=period.code),
            scope_decision=scope,
        ),
        dana_eligibility=None,
        operation=operation,
    )
    evidence = M303FilingInstanceEvidence(
        period=period,
        joint_return_elected=False,
        annual_volume_nonzero=False,
        insolvency=None,
        exonerado_390=m303_exonerado_390_evidence(applicable=False),
        regimen_simplificado=regimen,
    )
    return M303FilingFacts(
        joint_return_elected=False,
        annual_volume_nonzero=False,
        insolvency=None,
        exonerado_390=evidence.exonerado_390,
        regimen_simplificado=evidence.regimen_simplificado,
        regimen_simplificado_result=evidence.regimen_simplificado.calculation_result,
        period=period,
        supplier_regime=M303SupplierRegimeArrival(
            period=period, recipient_of_cash_accounting_operations=False, source_ledger_ids=()
        ),
        prorrata_transition=resolve_m303_prorrata_transition_arrival(
            period=period, prorrata_register=register, operation=operation
        ),
        prorrata_register=register,
        differentiated_contributions=(),
        bienes_register=bienes_register,
        regularisation_result=regularisation,
        bienes_parameters=params_for(period.filing_year),
    )


def _rendered(
    period: Period, draft: ModeloDraft, operation: PinnedAuthorityOperation
) -> tuple[bytes, ExportLayoutDefinition]:
    snapshot = _provider(period, operation).get_snapshot(_MODELO)
    producer_snapshot = build_filing_producer_snapshot(
        modelo=Modelo(_MODELO),
        taxpayer_tax_id=TAXPAYER_TAX_ID,
        taxpayer_identity=taxpayer_identity(),
        presenter=producer_snapshot_presenter(),
        model_profile=m303_profile(),
        elections=elections(ResultDisposition.INGRESO),
        amendment_evidence=None,
        refund_account=None,
        charge_account=None,
        m303_filing_facts=_filing_facts(period, operation),
    )
    layout = snapshot.revision.export_layouts[0]
    payload = render_filing_layout(
        layout,
        registry_snapshot=snapshot,
        draft=draft,
        headers=filing_producer_values(producer_snapshot),
        producer_snapshot=producer_snapshot,
        prior_domiciliation_election=PriorDomiciliationElection.KEEP,
        product_software_identity=None,
    )
    return payload, layout


def _free_box_quarters() -> tuple[Period, ...]:
    """The quarters whose record writes the Tipo % boxes' own values."""
    with bundled_indexed_authority().operation() as operation:
        return tuple(
            period
            for period in _supported_quarters()
            if all(
                _tipo_field(_provider(period, operation).get_snapshot(_MODELO).revision.export_layouts[0], box)
                is not None
                for box in _TIPO_BOX_TIER
            )
        )


def _fixed_box_quarters() -> tuple[Period, ...]:
    free = set(_free_box_quarters())
    return tuple(period for period in _supported_quarters() if period not in free)


def test_some_supported_quarter_writes_the_tipo_boxes_values_and_some_prints_them_fixed() -> None:
    assert _free_box_quarters()
    assert _fixed_box_quarters()


@pytest.mark.parametrize("with_bases", [True, False], ids=["bases", "no-bases"])
@pytest.mark.parametrize("period", _free_box_quarters(), ids=str)
def test_a_free_tipo_box_carries_and_files_its_rows_rate(
    period: Period, with_bases: bool, *, operation: PinnedAuthorityOperation
) -> None:
    draft = _draft(period, operation, with_bases=with_bases)
    values = {value.casilla_id: value.value for value in draft.values}
    payload, layout = _rendered(period, draft, operation)

    for box in _TIPO_BOX_TIER:
        rate = _ordinary_rate(box, period, operation)
        assert values[box] == rate, (period, box)
        located = _tipo_field(layout, box)
        assert located is not None
        record_id, field = located
        assert field.kind is CasillaFieldKind.CASILLA
        assert payload[field_slice(layout, record_id, field.id)] == _wire(rate), (period, box)


@pytest.mark.parametrize("period", _fixed_box_quarters(), ids=str)
def test_a_tipo_box_the_design_fixes_stays_operator_entry_and_files_the_designs_constant(
    period: Period, *, operation: PinnedAuthorityOperation
) -> None:
    draft = _draft(period, operation, with_bases=True)
    values = {value.casilla_id: value.value for value in draft.values}
    payload, layout = _rendered(period, draft, operation)
    revision = _provider(period, operation).get_snapshot(_MODELO).revision
    casillas = {casilla.id: casilla for casilla in revision.casillas}

    for box in _TIPO_BOX_TIER:
        assert values.get(box) is None, (period, box)
        assert casillas[box].formula is None, (period, box)
        assert _tipo_field(layout, box) is None, (period, box)
    literals = {
        payload[field_slice(layout, record.id, field.id)]
        for record in layout.records
        for field in record.fields
        if field.literal is not None and field.literal.isdigit() and len(field.literal) == len(_wire(Decimal(0)))
    }
    expected = {_wire(_ordinary_rate(box, period, operation)) for box in _TIPO_BOX_TIER}
    assert expected <= literals, (period, expected - literals)
