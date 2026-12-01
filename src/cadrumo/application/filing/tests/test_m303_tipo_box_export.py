"""Modelo 303's régimen general Tipo % boxes [02], [05] and [08] carry their row's rate in the fichero BOE.

The design that leaves the three boxes free (three integers and two decimals)
has the record write each box's value, so the calculation states the row's
rate whether or not the row carries a base. Every later design prints the boxes
as constants the record writes itself, and there the boxes stay operator entry.
The expected rate is the ordinary Spanish tier rate the IVA rate schedule
publishes for the quarter, an oracle independent of the Modelo 303 parameters
the calculation reads.

That design also files the 5 % electricity supplies in rows [01]-[03] beside
the 4 % operations, and [02] then states the rate of the larger cuota. Equal
cuotas leave [02] open with a typed reason rather than a chosen rate.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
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
from ....domain.calculations.registry.formula_runtime import RegistryCalculationResult, calculate_registry_snapshot
from ....domain.calculations.registry.formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ....domain.calculations.registry.ids import BindingId, RelationId
from ....domain.calculations.registry.m303_orden_resolution import resolve_m303_regimen_simplificado_snapshot
from ....domain.calculations.registry.m303_schema_vocabulary import m303_regime_composition_simplified_scope
from ....domain.calculations.registry.schema_exports import ExportFieldDefinition, ExportLayoutDefinition
from ....domain.filing.protocols import ModeloInputValue
from ....domain.filing.schema import ModeloDraft
from ....domain.invoices.enums import IvaRate, iva_rate_percentage
from ....domain.iva.lookup import lookup_rate
from ....domain.iva.regimen_simplificado_rows import (
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoFilingRows,
)
from ....domain.iva.schema import EUMemberState, IvaRateKind
from ....domain.modelos.calculation_revision_m303_handoff import M303FilingInstanceEvidence
from ....domain.submission.models import ModeloDraftStatus
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...aggregation.iva_ledger_apportionment import resolve_iva_ledger_binding_values
from ...aggregation.m303_arrivals import M303SupplierRegimeArrival, resolve_m303_prorrata_transition_arrival
from ...aggregation.tests.iva_authority_support import aggregate_iva_ledger_observations
from ...calculations.tests.filing_evidence import regimen_simplificado_filing_evidence
from ..draft_construction import build_draft, draft_input_channels, filing_period_date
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
#: The 5 % reduced supplies the design that leaves [02] free files in rows [01]-[03].
_ELECTRICITY_BASE: Final = "modelo-303-iva-repercutido-reducido-5-base"
_ELECTRICITY_CUOTA: Final = "modelo-303-iva-repercutido-reducido-5-cuota"
_ELECTRICITY_BINDINGS: Final = (_ELECTRICITY_BASE, _ELECTRICITY_CUOTA)
#: The working figures those carriers bind, base then cuota.
_ELECTRICITY_CARRIERS: Final = ("iva.repercutido.reducido.transitorio-electricidad.base", "iva.repercutido.reducido.transitorio-electricidad")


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


def _inputs(
    period: Period, operation: PinnedAuthorityOperation, *, with_bases: bool
) -> dict[CasillaId | BindingId | RelationId, ModeloInputValue]:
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
    revision = _provider(period, operation).get_snapshot(_MODELO).revision
    declared = {binding.id for binding in revision.bindings} | {casilla.id for casilla in revision.casillas}
    for carrier in (*_ELECTRICITY_BINDINGS, *_ELECTRICITY_CARRIERS):
        if carrier in declared:
            inputs[carrier] = zero
    return inputs


def _build(
    period: Period,
    operation: PinnedAuthorityOperation,
    inputs: Mapping[CasillaId | BindingId | RelationId, ModeloInputValue],
) -> ModeloDraft:
    draft = build_draft(
        modelo=_MODELO,
        period=period,
        profile=ModeloOperatorProfile(tax_id=TAXPAYER_TAX_ID, display_name="Tipo box export"),
        inputs=inputs,
        schema_provider=_provider(period, operation),
    )
    return draft.model_copy(update={"status": ModeloDraftStatus.APROBADO})


def _draft(period: Period, operation: PinnedAuthorityOperation, *, with_bases: bool) -> ModeloDraft:
    return _build(period, operation, _inputs(period, operation, with_bases=with_bases))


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


def _electricity_track_start(operation: PinnedAuthorityOperation) -> date:
    """The first day the Spanish 5 % reduced track the rate schedule publishes is in force."""
    fact = operation.governed_fact("iva-rate-schedule")
    wanted = {("member_state", "es"), ("kind", "reduced"), ("rate_role", "coexisting-5")}
    starts = [
        variant.valid_from
        for variant in fact.variants
        if variant.valid_from is not None
        and wanted <= {(selector.name, selector.value) for selector in variant.selectors}
    ]
    assert starts
    return min(starts)


def _quarter_of(day: date) -> Period:
    return Period.from_year_and_code(day.year, f"{(day.month - 1) // 3 + 1}T")


def _electricity_rate(on_date: date) -> Decimal:
    rate = iva_rate_percentage(IvaRate.from_registry("RATE_5"), on_date)
    assert rate is not None
    return rate * 100


def _electricity_inputs(
    period: Period,
    operation: PinnedAuthorityOperation,
    *,
    four: tuple[str, str],
    five: tuple[str, str],
) -> dict[CasillaId | BindingId | RelationId, ModeloInputValue]:
    inputs = _inputs(period, operation, with_bases=False)
    inputs["iva.repercutido.super-reducido.base"] = Decimal(four[0])
    inputs["iva.repercutido.super-reducido"] = Decimal(four[1])
    inputs["modelo-303-iva-repercutido-super-reducido-cuota"] = Decimal(four[1])
    for carrier, value in zip(_ELECTRICITY_CARRIERS, five, strict=True):
        inputs[carrier] = Decimal(value)
    inputs[_ELECTRICITY_BASE] = Decimal(five[0])
    inputs[_ELECTRICITY_CUOTA] = Decimal(five[1])
    return inputs


def _electricity_draft(
    period: Period,
    operation: PinnedAuthorityOperation,
    *,
    four: tuple[str, str],
    five: tuple[str, str],
) -> ModeloDraft:
    return _build(period, operation, _electricity_inputs(period, operation, four=four, five=five))


def _calculated(
    period: Period,
    operation: PinnedAuthorityOperation,
    inputs: Mapping[CasillaId | BindingId | RelationId, ModeloInputValue],
) -> RegistryCalculationResult:
    snapshot = _provider(period, operation).get_snapshot(_MODELO)
    channels = draft_input_channels(snapshot, inputs)
    return calculate_registry_snapshot(
        snapshot,
        inputs=channels.casilla_inputs,
        date_context={"filing_period": filing_period_date(period)},
        binding_values=channels.binding_inputs,
        text_inputs=channels.text_casilla_inputs or None,
    )


def _values(draft: ModeloDraft) -> dict[CasillaId, Decimal | str | int | date | None]:
    return {value.casilla_id: value.value for value in draft.values}


_BOX_01: Final = validated_casilla_id("01")
_BOX_02: Final = validated_casilla_id("02")
_BOX_03: Final = validated_casilla_id("03")


@pytest.mark.parametrize(
    ("four", "five", "larger"),
    [
        (("1000.00", "40.00"), ("1000.00", "50.00"), "five"),
        (("2000.00", "80.00"), ("1000.00", "50.00"), "four"),
        (("0.00", "0.00"), ("1000.00", "50.00"), "five"),
        (("1000.00", "40.00"), ("0.00", "0.00"), "four"),
    ],
    ids=["five-larger", "four-larger", "five-only", "four-only"],
)
def test_electricity_at_five_percent_shares_rows_01_to_03_and_box_02_states_the_larger_cuotas_rate(
    four: tuple[str, str], five: tuple[str, str], larger: str, *, operation: PinnedAuthorityOperation
) -> None:
    start = _electricity_track_start(operation)
    period = _quarter_of(start)
    draft = _electricity_draft(period, operation, four=four, five=five)
    values = _values(draft)

    assert values[_BOX_01] == Decimal(four[0]) + Decimal(five[0])
    assert values[_BOX_03] == Decimal(four[1]) + Decimal(five[1])
    expected = _electricity_rate(start) if larger == "five" else _ordinary_rate(_BOX_02, period, operation)
    assert values[_BOX_02] == expected

    payload, layout = _rendered(period, draft, operation)
    located = _tipo_field(layout, _BOX_02)
    assert located is not None
    assert payload[field_slice(layout, located[0], located[1].id)] == _wire(expected)


def test_equal_four_and_five_percent_cuotas_leave_box_02_open_with_the_tie_reason(
    *, operation: PinnedAuthorityOperation
) -> None:
    period = _quarter_of(_electricity_track_start(operation))
    inputs = _electricity_inputs(period, operation, four=("1250.00", "50.00"), five=("1000.00", "50.00"))

    open_result = _calculated(period, operation, inputs)
    assert _BOX_02 not in open_result.values
    assert open_result.values[_BOX_01] == Decimal("2250.00")
    assert open_result.values[_BOX_03] == Decimal("100.00")
    (outcome,) = (item for item in open_result.unresolved_outcomes if item.casilla_id == _BOX_02)
    assert outcome.reason is RegistryUnresolvedOutcomeReason.M303_TIPO_02_CUOTA_TIE
    assert _values(_build(period, operation, inputs)).get(_BOX_02) is None


def _sale(row_id: str, *, on_date: date, base: str, rate: str, cuota: str) -> Transaction:
    taxable_base, iva_amount = Decimal(base), Decimal(cuota)
    recorded = datetime.combine(on_date, time(12), tzinfo=UTC)
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=row_id,
                booked_date=on_date,
                value_date=on_date,
                amount=taxable_base + iva_amount,
                currency="EUR",
                counterparty="Cliente",
                description=f"suministro {row_id}",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="c" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=recorded,
                    provider_name="manual-ledger",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "business_pct": None,
            "taxable_base": taxable_base,
            "iva_rate": Decimal(rate),
            "iva_amount": iva_amount,
            "iva_category": None,
            "exemption_article": None,
            "art_104_tres_exclusion": None,
            "prorrata_reference": None,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "fx_rate": None,
            "value_in_eur": None,
            "classified_at": recorded,
            "classified_by": "manual",
        },
    )


def test_a_five_percent_reduced_sale_reaches_the_electricity_carriers_and_not_the_ten_percent_row(
    *, operation: PinnedAuthorityOperation
) -> None:
    start = _electricity_track_start(operation)
    period = _quarter_of(start)
    rows = (
        _sale("five", on_date=start, base="1400.00", rate="0.05", cuota="70.00"),
        _sale("ten", on_date=start, base="2500.00", rate="0.10", cuota="250.00"),
    )
    catalogue = TransactionCatalogue.model_validate({"transactions": {row.transaction_id: row for row in rows}})
    aggregation = aggregate_iva_ledger_observations(catalogue, period=period)
    assert aggregation.issues == ()
    revision = _provider(period, operation).get_snapshot(_MODELO).revision
    values = resolve_iva_ledger_binding_values(revision, aggregation.observations, operation=operation)

    assert values[_ELECTRICITY_BASE] == Decimal("1400.00")
    assert values[_ELECTRICITY_CUOTA] == Decimal("70.00")
    assert values["modelo-303-iva-repercutido-reducido-base"] == Decimal("2500.00")
    assert values["modelo-303-iva-repercutido-reducido-cuota"] == Decimal("250.00")


def test_a_five_percent_reduced_sale_before_the_electricity_rate_is_refused(
    *, operation: PinnedAuthorityOperation
) -> None:
    earlier = _electricity_track_start(operation) - timedelta(days=1)
    row = _sale("five", on_date=earlier, base="1400.00", rate="0.05", cuota="70.00")
    catalogue = TransactionCatalogue.model_validate({"transactions": {row.transaction_id: row}})
    aggregation = aggregate_iva_ledger_observations(catalogue, period=_quarter_of(earlier))
    assert aggregation.issues != ()
    assert aggregation.observations == ()


def test_a_design_with_its_own_five_percent_rows_keeps_rows_01_to_03_at_four_percent(
    *, operation: PinnedAuthorityOperation
) -> None:
    for period in _fixed_box_quarters():
        bindings = {binding.id for binding in _provider(period, operation).get_snapshot(_MODELO).revision.bindings}
        assert not bindings & set(_ELECTRICITY_BINDINGS), period
