"""Modelo 193 registry behaviour for annual Modelo 123 summary links."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.aggregation import BindingAggregationOp, BindingSourceKind, RetencionClave
from cadrumo.core.period import Period
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority, bundled_indexed_authority
from cadrumo.domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.relations import (
    relation_prefill_bindings_for_period,
)
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.calculations.registry.tests.snapshot_support import build_snapshot
from cadrumo.domain.calculations.registry.tests.synthetic_quarterly_relations import (
    relation_values_from_synthetic_quarters,
)
from cadrumo.domain.calculations.registry.withholding_bindings import (
    WithholdingObservation,
    resolve_withholding_binding_values,
)
from cadrumo.domain.deadlines.errors import DeadlineValidationError
from cadrumo.domain.deadlines.festivos import shift_deadline
from dev.registry.compiler.authority import compiled_bundled_authority

from .authored_edition_support import newest_authored_editions, revision_covering, source_first_exercise

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

# The newest Modelo 193 edition the registry authors, whose declarant totals count
# and sum the type 2 records; the edition before it aggregates the quarterly
# Modelo 123 filings instead.
_QUARTERLY_AGGREGATE_EDITION, _RECORD_TOTALS_EDITION = newest_authored_editions("193", 2)
_QUARTERLY_AGGREGATE_REVISION = revision_covering("193", _QUARTERLY_AGGREGATE_EDITION).id
_RECORD_TOTALS_REVISION = revision_covering("193", _RECORD_TOTALS_EDITION).id
# The calendar publication each of those two editions' annual window is read from is that of the
# year it closes in: the earlier closes on the month-end its calendar prints, the later on the
# month-end that calendar moves to the following Monday, which that publication names.
_CALENDAR_REF_SUFFIXES = ("", "-hasta-2-febrero")


def _published_shift(closes_on: date) -> tuple[date, bool, str]:
    """Return the working-day shift AEAT's calendar applies to a close that falls on a weekend."""
    weekend = {5: ("sabado", 2), 6: ("domingo", 1)}.get(closes_on.weekday())
    if weekend is None:
        return closes_on, False, "business_day"
    reason, days = weekend
    return closes_on + timedelta(days=days), True, reason


def test_modelo_193_guidance_and_layout_sources_are_separated() -> None:
    authority = compiled_bundled_authority()
    modelo, catalogues = authority.modelo("193"), authority.catalogues
    note = catalogues.sources["aeat-modelo-193-296-note-2025"]

    assert "aeat-modelo-193-296-note-2025" in modelo.source_refs
    assert note.evidence_tier == "official_source_guidance"
    assert note.authority == "aeat"
    assert note.kind == "manual_pdf"
    assert (bundled_path() / note.corpus_path).is_file()
    record_design = catalogues.sources["aeat-dr-193-2025"]
    assert record_design.evidence_tier == "layout_authority"
    assert str(source_first_exercise(record_design)) in record_design.source_url
    assert catalogues.sources["boe-modelo-193-2011-form"].evidence_tier == "layout_authority"
    # The revision whose workbook parity ref names the 2025 design, which is what
    # the assertions below check. The id was stale -- modelo 193 declares "2024"
    # and "2025-y-siguientes", never "2024-y-siguientes" -- so this raised a
    # KeyError on the lookup and no assertion past this line had ever run.
    revision = modelo.revisions[_RECORD_TOTALS_REVISION]
    assert revision.workbook_parity_refs[0].id == "modelo-193-dr-pdf"
    assert revision.workbook_parity_refs[0].workbook_source == "aeat-dr-193-2025"
    for formula in revision.formulas:
        for citation in formula.source_citations:
            assert catalogues.sources[citation.source_ref].evidence_tier == "official_source_guidance"
    for binding in revision.bindings:
        for citation in binding.source_citations:
            assert catalogues.sources[citation.source_ref].evidence_tier == "official_source_guidance"


def test_modelo_193_validates_and_gates_workflow_surfaces_through_snapshot() -> None:
    authority = compiled_bundled_authority()
    modelo, catalogues = authority.modelo("193"), authority.catalogues

    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=_RECORD_TOTALS_EDITION,
        period="0A",
    )

    assert snapshot.revision.orden_aplicabilidad == ("orden-eha-3377-2011:art-1",)
    construct = snapshot.revision.constructs[0]
    linked_surfaces = {
        link.surface for link in snapshot.revision.application_links if link.id in construct.application_links
    }
    assert {
        "calculation",
        "filing",
        "review",
        "approval",
        "reconciliation",
        "extractor",
        "portal",
        "workflow",
    } <= linked_surfaces


@pytest.mark.parametrize("revision_id", [_QUARTERLY_AGGREGATE_REVISION, _RECORD_TOTALS_REVISION])
def test_modelo_193_gastos_total_is_explicit_while_rows_keep_their_own_source(revision_id: str) -> None:
    """No scalar source claim exists without a secure contributor observation owner."""
    authority = compiled_bundled_authority()
    modelo = authority.modelo("193")
    revision = modelo.revisions[revision_id]
    total = next(casilla for casilla in revision.casillas if casilla.id == "decl.gastos-total")
    gasto_bindings = tuple(
        binding for binding in revision.bindings if binding.source is BindingSourceKind.GASTO193_CONTRIBUTOR
    )

    assert total.input_kind == "manual"
    assert total.binding is None
    assert gasto_bindings
    assert all(
        binding.aggregation is not None and binding.aggregation.op is BindingAggregationOp.ROWS
        for binding in gasto_bindings
    )


def test_modelo_193_annual_deadline_is_grounded_to_current_revision() -> None:
    authority = compiled_bundled_authority()
    modelo, catalogues = authority.modelo("193"), authority.catalogues

    snapshot = build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year_envelope().horizon,
        period="0A",
    )
    revision = snapshot.revision
    construct = revision.constructs[0]
    windows = {window.id: window for window in revision.deadline_windows}
    schedule = next(item for item in revision.filing_schedules if item.id == "modelo-193-anual")
    deadline_link = next(item for item in revision.application_links if item.id == "modelo-193-deadline")

    assert deadline_link.surface == "deadline"
    assert deadline_link.consumer == "cadrumo.domain.deadlines"
    assert deadline_link.requires_snapshot is True
    assert catalogues.legal["orden-eha-3377-2011:art-1"].evidence_tier == "legal_authority"
    assert catalogues.legal["rd-439-2007:art-108"].evidence_tier == "legal_authority"
    assert catalogues.sources["aeat-modelo-193-procedure"].evidence_tier == "official_source_guidance"
    assert catalogues.sources["boe-modelo-193-2011-form"].evidence_tier == "layout_authority"

    assert "modelo-193-deadline" in construct.application_links
    # This revision owns the 2025 ejercicio, so it enumerates the 2025 window
    # only. It previously listed the 2024 window too, and modelo 193's 2024
    # revision listed the 2025 one -- each revision carried the other's window
    # as well as its own. The authority collects deadline windows across ALL
    # revisions of a modelo without deduplicating, so that duplication returned
    # the same annual deadline twice to an operator asking for the year.
    # A window belongs to the revision covering its PERIOD year, not its
    # filing_year: "2025 0A" is filed in January 2026 and is still the 2025
    # ejercicio.
    window_id = f"modelo-193-{_RECORD_TOTALS_EDITION}-0a"
    assert window_id in construct.deadline_windows
    assert construct.filing_schedules == ("modelo-193-anual",)
    assert schedule.period_kind == "annual"
    assert schedule.periods == ("0A",)
    assert len(schedule.profile_conditions) == 1
    assert schedule.profile_conditions[0].field == "pays_capital_income_with_retencion"

    # The 2024 window moved to the revision that owns the 2024 ejercicio; this
    # snapshot is the 2025-y-siguientes revision and carries its own only.
    expected_windows = {
        # The window stores the NOMINAL statutory close from
        # orden-eha-3377-2011 art. 5, the month-end the plazo names, never AEAT's
        # published operational date. 31 January 2026 is a Saturday, so the
        # operational date IS 2 February -- but that is derived on read by
        # shift_deadline and asserted below beside the stored value. Storing the
        # shifted date instead reports shifted=False / business_day, which states
        # that no shift occurred and discards the statutory date; the two forms
        # are indistinguishable on the operator-facing date alone, which is why
        # both halves are asserted.
        window_id: (
            _RECORD_TOTALS_EDITION,
            str(Period.from_year_and_code(_RECORD_TOTALS_EDITION, "0A")),
            date(_RECORD_TOTALS_EDITION + 1, 1, 1),
            date(_RECORD_TOTALS_EDITION + 1, 1, 31),
        ),
    }
    # The edition spans 2025 onward and declares one window per year, so the
    # 2025 window is asserted among them rather than as the only one, and no
    # two windows may claim the same year.
    assert set(expected_windows) <= set(windows)
    assert len({window.filing_year for window in windows.values()}) == len(windows)
    for window_id, (filing_year, period, opens_on, closes_on) in expected_windows.items():
        window = windows[window_id]
        assert window.filing_year == filing_year
        assert str(window.period) == period
        assert window.period_kind == "annual"
        assert window.opens_on == opens_on
        assert window.closes_on == closes_on
        assert len(window.applicability_conditions) == 1
        assert window.applicability_conditions[0].field == "pays_capital_income_with_retencion"
        # Grounded on art. 5, which establishes the plazo, rather than art. 1,
        # which approves the modelo.
        assert window.legal_refs == ("orden-eha-3377-2011:art-5",)
        # 31 January 2026 is a Saturday: the published 2026 calendar moves the
        # close to Monday 2 February on read, and a year with no published
        # calendar still refuses rather than guessing.
        with bundled_indexed_authority().operation() as operation:
            shift = shift_deadline(window.closes_on, modelo="193", operation=operation)
            assert (shift.adjusted_close_date, shift.shifted, shift.shift_reason) == _published_shift(closes_on)
            unpublished = filing_year_envelope().horizon + 2
            with pytest.raises(
                DeadlineValidationError, match=f"holiday calendar publication for {unpublished} could not be resolved"
            ):
                shift_deadline(date(unpublished, 1, 28), modelo="193", operation=operation)


@pytest.mark.parametrize(
    ("revision_id", "filing_year", "calendar_ref_suffix"),
    [
        (_QUARTERLY_AGGREGATE_REVISION, _QUARTERLY_AGGREGATE_EDITION, _CALENDAR_REF_SUFFIXES[0]),
        (_RECORD_TOTALS_REVISION, _RECORD_TOTALS_EDITION, _CALENDAR_REF_SUFFIXES[1]),
    ],
)
def test_modelo_193_deadline_identity_is_the_tax_year(
    revision_id: str,
    filing_year: int,
    calendar_ref_suffix: str,
) -> None:
    opens_on, closes_on = date(filing_year + 1, 1, 1), date(filing_year + 1, 1, 31)
    authority = compiled_bundled_authority()
    modelo = authority.modelo("193")
    window = next(
        candidate
        for candidate in modelo.revisions[revision_id].deadline_windows
        if candidate.filing_year == filing_year
    )

    assert window.filing_year == window.period.filing_year == filing_year
    assert str(window.period) == str(Period.from_year_and_code(filing_year, "0A"))
    assert window.opens_on == opens_on
    assert window.closes_on == closes_on
    assert window.legal_refs == ("orden-eha-3377-2011:art-5",)
    assert f"aeat-calendario-contribuyente-{closes_on.year}{calendar_ref_suffix}" in window.source_refs


def test_modelo_193_relations_resolve_against_modelo_123_registry() -> None:
    authority = compiled_bundled_authority()
    snapshot = authority.snapshot("193", filing_year=_RECORD_TOTALS_EDITION, period="0A")
    snapshot_123 = authority.snapshot("123", filing_year=_RECORD_TOTALS_EDITION, period="1T")

    modelo_123_outputs = {casilla.id for casilla in snapshot_123.revision.casillas}
    relation_source_casilla_ids = {
        source_casilla_id
        for _binding, provider in relation_prefill_bindings_for_period(snapshot.revision, period="0A")
        for source_casilla_id in provider.declared_source_casilla_ids
    }
    assert relation_source_casilla_ids <= modelo_123_outputs
    assert {
        tuple(provider.required_source_periods)
        for _binding, provider in relation_prefill_bindings_for_period(snapshot.revision, period="0A")
    } == {("1T", "2T", "3T", "4T")}


def test_modelo_193_quarterly_aggregate_edition_sums_modelo_123_quarterly_observations() -> None:
    year = _QUARTERLY_AGGREGATE_EDITION
    authority = compiled_bundled_authority()
    snapshot = authority.snapshot("193", filing_year=year, period="0A")
    snapshot_123 = authority.snapshot("123", filing_year=year, period="1T")
    relation_values = relation_values_from_synthetic_quarters(
        snapshot, snapshot_123, source_modelo="123", filing_year=year
    )
    binding_values = {"modelo-193-perceptores-anual": Decimal("2")}
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        date_context={"filing_period": date(year, 12, 31)},
        binding_values=binding_values,
        relation_values=relation_values,
    )

    entries_by_target = {entry.target_casilla_id: entry for entry in result.entries}
    assert "decl.total-perceptores" not in entries_by_target
    assert result.values["decl.total-perceptores"] == Decimal("2")
    assert "modelo-193-123-base-anual" in entries_by_target["decl.base-total"].operand_refs
    assert "modelo-193-123-retenciones-anual" in entries_by_target["decl.retenciones-total"].operand_refs


def _perceptor_observation(
    source_id: str,
    *,
    base: str,
    withholding: str,
    transaction_date: date,
    clave: str = "A",
    accrual_year: int | None = None,
) -> WithholdingObservation:
    zero = Decimal("0")
    return WithholdingObservation(
        source_id=source_id,
        perceptor_tax_id="00001500M",
        perceptor_legal_name="TITULAR SINTETICO",
        transaction_date=transaction_date,
        clave=RetencionClave.from_registry(clave),
        percibido_dinerario=Decimal(base),
        retencion_practicada=Decimal(withholding),
        base_retenciones=Decimal(base),
        accrual_year=accrual_year,
        incapacity_cash_perception=zero,
        incapacity_cash_withholding=zero,
        incapacity_kind_value=zero,
        incapacity_kind_ingreso_a_cuenta=zero,
        incapacity_kind_repercutido=zero,
        foral_retention_estatal=zero,
        foral_retention_navarra=zero,
        foral_retention_araba=zero,
        foral_retention_gipuzkoa=zero,
        foral_retention_bizkaia=zero,
    )


@pytest.mark.usefixtures("governed_fact_scope")
def test_modelo_193_declarant_totals_count_and_sum_the_type_2_records(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """Positions 136-174 count and sum the perceptor records; modelo 123 is only a cross-check."""
    year = _RECORD_TOTALS_EDITION
    authority = compiled_bundled_authority()
    snapshot = authority.snapshot("193", filing_year=year, period="0A")
    snapshot_123 = authority.snapshot("123", filing_year=year, period="1T")
    relation_values = relation_values_from_synthetic_quarters(
        snapshot, snapshot_123, source_modelo="123", filing_year=year
    )
    # One holder on three type-2 records: clave A paid twice in the exercise (one
    # record), a settlement of the previous exercise's accrual, and a clave B payment.
    observations = (
        _perceptor_observation("a-1", base="100.00", withholding="19.00", transaction_date=date(year, 2, 1)),
        _perceptor_observation("a-2", base="40.00", withholding="7.60", transaction_date=date(year, 8, 1)),
        _perceptor_observation(
            "settled", base="300.00", withholding="57.00", transaction_date=date(year, 3, 10), accrual_year=year - 1
        ),
        _perceptor_observation("b-1", base="10.00", withholding="1.90", transaction_date=date(year, 4, 1), clave="B"),
    )
    binding_values = resolve_withholding_binding_values(snapshot.revision, observations, authority=governed_fact_scope)
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        date_context={"filing_period": date(year, 12, 31)},
        binding_values=binding_values,
        relation_values=relation_values,
    )

    entries_by_target = {entry.target_casilla_id: entry for entry in result.entries}
    assert result.values["decl.total-perceptores"] == Decimal("3")
    assert result.values["decl.base-total"] == Decimal("450.00")
    assert result.values["decl.retenciones-total"] == Decimal("85.50")
    assert entries_by_target["decl.base-total"].operand_refs == ("modelo-193-perceptor-rows-base-total",)
    assert entries_by_target["decl.retenciones-total"].operand_refs == ("modelo-193-perceptor-rows-retenciones-total",)
    # The quarterly modelo 123 relation still resolves, as evidence that enters no total.
    evidence = {
        binding.id: provider
        for binding, provider in relation_prefill_bindings_for_period(snapshot.revision, period="0A")
    }
    assert set(evidence) == {"modelo-193-123-base-anual", "modelo-193-123-retenciones-anual"}
    assert {provider.dependency_role for provider in evidence.values()} == {"factual_evidence"}
    assert set(evidence) <= set(relation_values)
    assert relation_values["modelo-193-123-base-anual"] != result.values["decl.base-total"]


@pytest.mark.usefixtures("governed_fact_scope")
def test_modelo_193_perceptor_count_counts_type_2_records_in_every_supported_year(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """Every design states positions 136-144 as the number of type-2 records, so no year counts distinct NIFs."""
    authority = compiled_bundled_authority()
    support = authority.catalogues.require_supported_filing_years()
    for year in range(support.floor, support.horizon + 1):
        snapshot = authority.snapshot("193", filing_year=year, period="0A")
        casilla = next(casilla for casilla in snapshot.revision.casillas if casilla.id == "decl.total-perceptores")
        binding = next(binding for binding in snapshot.revision.bindings if binding.id == casilla.binding)
        assert binding.source == "withholding", (year, binding.id, binding.source)
        # One holder on two type-2 records (claves A and B): a distinct-NIF count says 1.
        observations = (
            _perceptor_observation("a-1", base="100.00", withholding="19.00", transaction_date=date(year, 2, 1)),
            _perceptor_observation(
                "b-1", base="10.00", withholding="1.90", transaction_date=date(year, 4, 1), clave="B"
            ),
        )
        binding_values = resolve_withholding_binding_values(
            snapshot.revision, observations, authority=governed_fact_scope
        )
        assert binding_values[binding.id] == Decimal("2"), year
