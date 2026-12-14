"""Development-only Modelo 130 runtime and authored-source grounding checks."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.authority_grade import RegistryAuthorityGrade
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.resources.bundled_data import bundled_path
from cadrumo.core.text_fold import normalise_corpus_text
from cadrumo.domain.calculations.registry.binding_selector_utils import selector_as_dict
from cadrumo.domain.calculations.registry.binding_temporal import BindingTemporalKind
from cadrumo.domain.calculations.registry.bindings import CasillaObservation, RegistryModeloObservation
from cadrumo.domain.calculations.registry.bindings_previous_filing import resolve_previous_filing_binding_values
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.schema import ModeloDefinition
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.schema_input_kind import InputKind
from cadrumo.domain.calculations.registry.temporal import select_revision
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope, open_ended_revision
from cadrumo.domain.calculations.registry.tests.registry_observations import registry_grounded_modelo_observation
from dev.registry.compiler.authority import compiled_bundled_authority

from .profile_schema_support import committed_registry_validator

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]

_ModeloFixture = tuple[ModeloDefinition, RegistryCatalogues]

_HORIZON = filing_year_envelope().horizon
_M130_REVISION = str(open_ended_revision("130").id)


_M130_INGRESOS_CASILLA: CasillaId = validated_casilla_id("01")
_M130_GASTOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id("gastos-deducibles-previos")
# The normal modality keeps box 02 equal to the supplied expenses, with no art. 30.2.ª provision.
_M130_NORMAL_MODALITY = {"modelo-130-estimacion-directa-modalidad": "directa_normal"}
_M130_PAGOS_PREVIOS_CASILLA: CasillaId = validated_casilla_id("05")
_M130_RETENCIONES_CASILLA: CasillaId = validated_casilla_id("06")
_M130_PAGO_FRACCIONADO_CASILLA: CasillaId = validated_casilla_id("07")
_M130_AGRARIAN_VOLUME_CASILLA: CasillaId = validated_casilla_id("08")
_M130_AGRARIAN_WITHHELD_CASILLA: CasillaId = validated_casilla_id("10")
_M130_DIFERENCIA_PREVIA_CASILLA: CasillaId = validated_casilla_id("14")
_M130_CARRY_FORWARD_CASILLA: CasillaId = validated_casilla_id("15")
_M130_HOME_DEDUCTION_CASILLA: CasillaId = validated_casilla_id("16")
_M130_DIFERENCIA_CASILLA: CasillaId = validated_casilla_id("17")
_M130_PRIOR_RETURN_CASILLA: CasillaId = validated_casilla_id("18")
_M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: CasillaId = validated_casilla_id("0224")
_M100_RENDIMIENTO_SOURCE_1479_CASILLA: CasillaId = validated_casilla_id("1479")
_M100_RENDIMIENTO_SOURCE_1553_CASILLA: CasillaId = validated_casilla_id("1553")
_M100_RENDIMIENTO_SOURCE_1577_CASILLA: CasillaId = validated_casilla_id("1577")
_M100_RENDIMIENTO_SOURCE_CASILLAS = (
    _M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA,
    _M100_RENDIMIENTO_SOURCE_1479_CASILLA,
    _M100_RENDIMIENTO_SOURCE_1553_CASILLA,
    _M100_RENDIMIENTO_SOURCE_1577_CASILLA,
)
_REQUIRED_SURFACES = {
    "approval",
    "calculation",
    "deadline",
    "export",
    "extractor",
    "filing",
    "portal",
    "reconciliation",
    "review",
    "workflow",
}
_M130_EXTRACTION_PROFILE_TARGET_LEGAL_REFS = frozenset(
    {
        "ley-35-2006:art-27",
        "ley-35-2006:art-28",
        "ley-35-2006:art-30",
        "ley-35-2006:art-99",
        "orden-eha-672-2007:art-1",
        "rd-439-2007:art-110",
        "rd-439-2007:art-30",
        "rd-439-2007:art-95",
    }
)
_M130_STATUTORY_CLOSE = {1: (4, 20), 2: (7, 20), 3: (10, 20), 4: (1, 30)}
# Per supported filing year, in envelope order: each quarter's official close and domiciliación
# cutoff as (month, day) in the year the statutory month falls in; a quarter with no cutoff has None.
_M130_DEADLINE_DAYS_BY_SUPPORTED_YEAR = (
    (((4, 20), (4, 15)), ((7, 20), (7, 15)), ((10, 20), (10, 15)), ((1, 30), (1, 25))),
    (((4, 20), (4, 15)), ((7, 20), (7, 15)), ((10, 20), (10, 15)), ((1, 30), (1, 25))),
    (((4, 22), (4, 17)), ((7, 22), (7, 17)), ((10, 21), (10, 16)), ((1, 30), (1, 27))),
    (((4, 21), (4, 15)), ((7, 21), (7, 16)), ((10, 20), (10, 15)), ((1, 30), (1, 27))),
    (((4, 20), (4, 15)), ((7, 20), (7, 15)), ((10, 20), (10, 15)), ((2, 1), None)),
)
_M130_SUPPORTED_DEADLINES = dict(zip(filing_year_envelope().years, _M130_DEADLINE_DAYS_BY_SUPPORTED_YEAR, strict=True))


@pytest.fixture(scope="module")
def modelo_130_registry():
    authority = compiled_bundled_authority()
    return authority.modelo("130"), authority.catalogues


def _snapshot_130(
    _modelo_130_registry: _ModeloFixture,
    *,
    period: str = "1T",
    filing_year: int = _HORIZON,
    grade: RegistryAuthorityGrade = RegistryAuthorityGrade.FILING,
):
    return compiled_bundled_authority().snapshot("130", filing_year=filing_year, period=period, grade=grade)


def _decimal_value(observation: CasillaObservation) -> Decimal:
    """Return a numeric casilla observation's value, narrowed from its text/numeric union."""
    value = observation.value
    assert isinstance(value, Decimal)
    return value


def test_modelo_130_supported_year_deadline_census_dates_sources_and_ownership(
    modelo_130_registry: _ModeloFixture,
) -> None:
    modelo, catalogues = modelo_130_registry
    windows = {
        (window.filing_year, window.period.registry_token): (revision, window)
        for revision in modelo.revisions.values()
        for window in revision.deadline_windows
    }

    assert sum(len(revision.deadline_windows) for revision in modelo.revisions.values()) == len(windows) == 20
    for revision in modelo.revisions.values():
        assert set(revision.constructs[0].deadline_windows) == {window.id for window in revision.deadline_windows}
    committed_registry_validator(catalogues).validate_modelo(modelo)

    calendar_refs = {f"aeat-calendario-contribuyente-{year}" for year in filing_year_envelope().years}
    baseline = modelo.revisions[_M130_REVISION]
    assert calendar_refs <= set(baseline.source_refs)
    assert calendar_refs <= set(baseline.constructs[0].source_refs)
    for source_ref in calendar_refs:
        source = catalogues.sources[source_ref]
        assert (source.authority, source.evidence_tier) == ("aeat", "official_source_guidance")
        assert (bundled_path() / source.corpus_path).is_file()

    for filing_year, expected_deadlines in _M130_SUPPORTED_DEADLINES.items():
        expected_periods = {"1T", "2T", "3T", "4T"}
        assert {period for year, period in windows if year == filing_year} == expected_periods
        projected = compiled_bundled_authority().deadline_windows(filing_year, modelos=("130",))
        assert len(projected) == 4
        assert {window.period.registry_token for _, _, window in projected} == expected_periods

        for quarter, (close_day, cutoff_day) in enumerate(expected_deadlines, start=1):
            period = f"{quarter}T"
            revision, window = windows[(filing_year, period)]
            assert select_revision(modelo, filing_year=filing_year, period=period) is revision
            assert window.id == f"modelo-130-{filing_year}-{period.lower()}"
            assert window.filing_year == window.period.filing_year == filing_year
            # RIRPF art. 110: 1-20 April, July and October; 1-30 January of the next year.
            # A statutory last day on a weekend moves to the next working day (Ley 39/2015
            # art. 30.5); the opening day stays on the first of the statutory month.
            statutory_month, statutory_day = _M130_STATUTORY_CLOSE[quarter]
            statutory_year = filing_year + 1 if quarter == 4 else filing_year
            statutory_close = date(statutory_year, statutory_month, statutory_day)
            expected_close = statutory_close
            while expected_close.weekday() >= 5:
                expected_close += timedelta(days=1)
            assert window.opens_on == date(statutory_year, statutory_month, 1)
            assert window.closes_on == expected_close
            assert window.closes_on == date(statutory_year, *close_day)
            assert window.payment_cutoff_on == (None if cutoff_day is None else date(statutory_year, *cutoff_day))
            expected_sources = {"aeat-modelo-130-instructions"}
            if window.closes_on.year <= _HORIZON:
                expected_sources.add(f"aeat-calendario-contribuyente-{window.closes_on.year}")
            assert set(window.source_refs) == expected_sources

    assert windows[(_HORIZON, "4T")][1].payment_cutoff_on is None


def test_modelo_130_extraction_profile_legal_refs_match_target_casillas(
    modelo_130_registry: _ModeloFixture,
) -> None:
    modelo, _catalogues = modelo_130_registry
    revision = modelo.revisions[_M130_REVISION]
    casillas_by_id = {casilla.id: casilla for casilla in revision.casillas}
    profile = next(item for item in revision.extraction_profiles if item.id == "modelo-130-declaracion-pdf")
    target_refs = frozenset(
        legal_ref for target in profile.target_casillas for legal_ref in casillas_by_id[target.casilla_id].legal_refs
    )

    assert target_refs == _M130_EXTRACTION_PROFILE_TARGET_LEGAL_REFS
    assert set(profile.legal_refs) == _M130_EXTRACTION_PROFILE_TARGET_LEGAL_REFS


def test_modelo_130_casilla_15_grounding_uses_aeat_instruction_citation(
    modelo_130_registry: _ModeloFixture,
) -> None:
    modelo, catalogues = modelo_130_registry

    art_110 = catalogues.legal["rd-439-2007:art-110"]
    art_110_required_text = normalise_corpus_text("\n".join(art_110.required_text))

    assert art_110.article == "110"
    assert "rd-439-2007:art-110-5" not in catalogues.legal
    assert "20 por ciento del rendimiento neto" in art_110.required_text
    assert "trimestres anteriores del mismo año" in art_110.required_text
    assert "resultados negativos" not in art_110_required_text
    assert "casilla 15" not in art_110_required_text
    assert art_110.notes is not None
    assert "apartado 110.5 vigente" in art_110.notes

    revision = modelo.revisions[_M130_REVISION]
    carry_binding = next(
        binding for binding in revision.bindings if binding.id == "modelo-130-resultados-negativos-anteriores"
    )
    carry_casilla = next(casilla for casilla in revision.casillas if casilla.id == _M130_CARRY_FORWARD_CASILLA)
    instruction_source = catalogues.sources["aeat-modelo-130-instructions"]

    assert carry_binding.source == "previous_filing"
    assert selector_as_dict(carry_binding) == {
        "source_modelo": "130",
        "source_casilla_ids": ("19", "15"),
        "required_source_casilla_ids": ("19",),
        "temporal": {"kind": BindingTemporalKind.PRIOR_QUARTER_EXPANDING_SPAN},
    }
    assert carry_binding.source_refs == ("aeat-modelo-130-instructions",)
    assert carry_binding.source_citations
    assert carry_casilla.input_kind is InputKind.COMPUTED
    assert carry_casilla.formula == "modelo-130-resultados-negativos-anteriores-cap"
    assert carry_casilla.binding is None
    assert carry_casilla.constraints is not None
    assert carry_casilla.constraints.source_refs == ("aeat-modelo-130-instructions",)
    assert instruction_source.evidence_tier == "official_source_guidance"
    assert instruction_source.kind == "instructions"

    citation = carry_binding.source_citations[0]
    assert citation.source_ref == "aeat-modelo-130-instructions"
    assert "importe (sin signo) de los resultados negativos" in citation.required_text
    assert "en ningún caso podrá figurar en la casilla 15 un importe superior" in citation.required_text

    instruction_text = normalise_corpus_text((bundled_path() / instruction_source.corpus_path).read_text("utf-8"))
    for required_text in citation.required_text:
        assert normalise_corpus_text(required_text) in instruction_text


def test_modelo_130_art109_profile_advisory_is_not_a_casilla_17_formula_branch(
    modelo_130_registry: _ModeloFixture,
) -> None:
    modelo, _catalogues = modelo_130_registry
    revision = modelo.revisions[_M130_REVISION]
    formula = next(item for item in revision.formulas if item.id == "modelo-130-diferencia")
    predicate = next(
        item
        for item in revision.verification_predicates
        if item.predicate_id == "modelo-130-art109-exencion-alta-retencion"
    )

    assert "rd-439-2007:art-109" not in formula.legal_refs
    assert "rd-439-2007:art-110-3-b" not in formula.legal_refs
    expression = formula.expression
    assert expression.op == "subtract"
    assert len(expression.args) == 2
    assert expression.args[0].op == "subtract"
    assert tuple(arg.casilla_id for arg in expression.args[0].args) == ("14", "15")
    assert expression.args[1].casilla_id == "16"
    assert predicate.expression == 'profile_flag_enabled("art109_activity_income_withholding_ge_70pct")'
    assert predicate.legal_refs == ("rd-439-2007:art-109",)


def test_modelo_130_validated_snapshot_owns_workflow_surfaces(modelo_130_registry: _ModeloFixture) -> None:
    snapshot = _snapshot_130(modelo_130_registry)

    construct = snapshot.revision.constructs[0]
    linked_by_surface = {
        link.surface: link for link in snapshot.revision.application_links if link.id in construct.application_links
    }
    assert set(linked_by_surface) >= _REQUIRED_SURFACES
    assert all(link.requires_snapshot for link in linked_by_surface.values())


def test_modelo_130_requires_external_previous_year_income_binding_for_minoracion(
    modelo_130_registry: _ModeloFixture,
) -> None:
    with pytest.raises(RegistryValidationError, match="previous_year_economic_activity_net_income"):
        calculate_registry_snapshot(
            _snapshot_130(modelo_130_registry),
            operation=pinned_operation_for_tests(),
            inputs={_M130_INGRESOS_CASILLA: Decimal("12000.00"), _M130_GASTOS_PREVIOS_CASILLA: Decimal("4000.00")},
            date_context={"filing_period": date(_HORIZON, 4, 20)},
            enum_binding_values=_M130_NORMAL_MODALITY,
            binding_values={"modelo-130-resultados-negativos-anteriores": Decimal("0")},
        )


def test_modelo_130_first_period_carry_forward_defaults_to_zero_for_capped_formula(
    modelo_130_registry: _ModeloFixture,
) -> None:
    result = calculate_registry_snapshot(
        _snapshot_130(modelo_130_registry),
        operation=pinned_operation_for_tests(),
        inputs={
            _M130_INGRESOS_CASILLA: Decimal("10000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("4000"),
            _M130_RETENCIONES_CASILLA: Decimal("100"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("2000"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("10"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
        date_context={"filing_period": date(_HORIZON, 4, 20)},
        enum_binding_values=_M130_NORMAL_MODALITY,
        binding_values={
            "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
        },
    )

    casilla_15 = next(obs for obs in result.observations if obs.casilla_id == _M130_CARRY_FORWARD_CASILLA)
    assert casilla_15.value == Decimal("0")
    assert casilla_15.formula_id == "modelo-130-resultados-negativos-anteriores-cap"
    assert "modelo-130-resultados-negativos-anteriores" in casilla_15.operand_refs
    assert casilla_15.absent_by_design is False

    # Casilla 05 (pagos fraccionados anteriores) is now a bound carry; at 1T the
    # expanding span has no prior same-ejercicio quarter, so it resolves to a
    # clean zero through the same absent-by-design path as casilla 15.
    casilla_05 = next(obs for obs in result.observations if obs.casilla_id == _M130_PAGOS_PREVIOS_CASILLA)
    assert casilla_05.value == Decimal("0")
    assert casilla_05.absent_by_design is True


def test_modelo_130_capped_carry_forward_casilla_input_is_rejected(
    modelo_130_registry: _ModeloFixture,
) -> None:
    with pytest.raises(
        RegistryValidationError,
        match="computed registry casillas cannot be supplied as inputs",
    ):
        calculate_registry_snapshot(
            _snapshot_130(modelo_130_registry),
            operation=pinned_operation_for_tests(),
            inputs={
                _M130_INGRESOS_CASILLA: Decimal("10000"),
                _M130_GASTOS_PREVIOS_CASILLA: Decimal("4000"),
                _M130_RETENCIONES_CASILLA: Decimal("100"),
                _M130_AGRARIAN_VOLUME_CASILLA: Decimal("2000"),
                _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("10"),
                _M130_CARRY_FORWARD_CASILLA: Decimal("999"),  # smuggled — no matching binding_value
                _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
                _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
            },
            date_context={"filing_period": date(_HORIZON, 4, 20)},
            enum_binding_values=_M130_NORMAL_MODALITY,
            binding_values={
                "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
                # modelo-130-resultados-negativos-anteriores deliberately omitted
            },
        )


@pytest.mark.parametrize(
    ("target_period", "prior_period", "filing_date_month"),
    [("3T", "2T", 10), ("4T", "3T", 1)],
)
def test_modelo_130_third_and_fourth_quarter_carry_forward_picks_up_prior_quarter_saldo(
    modelo_130_registry: _ModeloFixture,
    target_period: str,
    prior_period: str,
    filing_date_month: int,
) -> None:
    """Extend regression coverage to 3T and 4T quarters.

    The companion case covers 2T-resolves-from-1T. Structurally the cap rule is
    identical for 3T→2T and 4T→3T, but the parametrised coverage
    locks the full quarterly chain so a future cap regression that
    only affects 3T or 4T cannot land silently.

    No tautological assertion: expected C15 is the prior period's
    saldo seed by binding contract (op=copy aggregation), not a
    re-derivation of any formula under test.
    """

    snapshot = _snapshot_130(modelo_130_registry, period=target_period, grade=RegistryAuthorityGrade.CALCULATION)
    saldo_seed = Decimal("750.00")
    filing_year = _HORIZON

    # The casilla-05 expanding-span carry now requires casilla 07 and casilla 16
    # observations on EVERY same-ejercicio quarter strictly preceding the target.
    # Seed each prior quarter with a chosen 07/16 pair (the prior quarter that
    # carries the saldo seed also carries its casilla 07 and 16). All prior 07
    # are positive here, so casilla 05 = Σ 07_q − Σ 16_q over the prior quarters.
    _prior_07 = {"1T": Decimal("300.00"), "2T": Decimal("400.00"), "3T": Decimal("500.00")}
    _prior_16 = {"1T": Decimal("20.00"), "2T": Decimal("30.00"), "3T": Decimal("40.00")}
    prior_quarters = {"3T": ("1T", "2T"), "4T": ("1T", "2T", "3T")}[target_period]

    def _prior_obs(period: str) -> RegistryModeloObservation:
        casilla_values = {
            _M130_PAGO_FRACCIONADO_CASILLA: _prior_07[period],
            _M130_HOME_DEDUCTION_CASILLA: _prior_16[period],
            validated_casilla_id("19"): -saldo_seed if period == prior_period else Decimal("0"),
        }
        return registry_grounded_modelo_observation(
            modelo="130",
            filing_year=filing_year,
            period=period,
            casilla_values=casilla_values,
        )

    prior_observations = tuple(_prior_obs(period) for period in prior_quarters)
    prior_year_income_observation = registry_grounded_modelo_observation(
        modelo="100",
        filing_year=filing_year - 1,
        period="0A",
        casilla_values={cid: Decimal("0") for cid in _M100_RENDIMIENTO_SOURCE_CASILLAS},
    )

    resolved_bindings = resolve_previous_filing_binding_values(
        snapshot.revision,
        (*prior_observations, prior_year_income_observation),
        filing_year=filing_year,
        period=target_period,
    )

    assert resolved_bindings["modelo-130-resultados-negativos-anteriores"] == saldo_seed
    # casilla 05 = Σ max(0, 07_q) − Σ 16_q computed independently from the seeded
    # prior-quarter inputs (a different code path than the span binding).
    expected_casilla_05 = sum(
        (max(Decimal("0"), _prior_07[q]) for q in prior_quarters),
        Decimal("0"),
    ) - sum((_prior_16[q] for q in prior_quarters), Decimal("0"))
    assert resolved_bindings["modelo-130-pagos-fraccionados-anteriores"] == expected_casilla_05

    enum_bindings = dict(_M130_NORMAL_MODALITY)
    if target_period == "4T":
        enum_bindings["modelo-130-rentas-territoriales-art-68-4"] = "no"
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            _M130_INGRESOS_CASILLA: Decimal("20000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("8000"),
            _M130_RETENCIONES_CASILLA: Decimal("200"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("4000"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("20"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
        date_context={
            "filing_period": date(
                filing_year if target_period != "4T" else filing_year + 1,
                filing_date_month,
                20,
            ),
        },
        enum_binding_values=enum_bindings,
        binding_values={
            "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
            **resolved_bindings,
        },
    )

    casilla_15 = next(obs for obs in result.observations if obs.casilla_id == _M130_CARRY_FORWARD_CASILLA)
    assert casilla_15.value == saldo_seed
    assert casilla_15.absent_by_design is False
    casilla_05 = next(obs for obs in result.observations if obs.casilla_id == _M130_PAGOS_PREVIOS_CASILLA)
    assert casilla_05.value == expected_casilla_05
    assert casilla_05.absent_by_design is False


def test_modelo_130_previous_filing_bound_inputs_must_match_binding_values(modelo_130_registry: _ModeloFixture) -> None:
    with pytest.raises(
        RegistryValidationError,
        match="observation-backed bound casilla projection is inconsistent",
    ):
        calculate_registry_snapshot(
            _snapshot_130(modelo_130_registry, period="2T"),
            operation=pinned_operation_for_tests(),
            inputs={
                _M130_INGRESOS_CASILLA: Decimal("10000"),
                _M130_GASTOS_PREVIOS_CASILLA: Decimal("4000"),
                _M130_RETENCIONES_CASILLA: Decimal("100"),
                _M130_AGRARIAN_VOLUME_CASILLA: Decimal("2000"),
                _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("10"),
                _M130_PAGOS_PREVIOS_CASILLA: Decimal("500"),  # claims 500
                _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
                _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
            },
            date_context={"filing_period": date(_HORIZON, 7, 20)},
            enum_binding_values=_M130_NORMAL_MODALITY,
            binding_values={
                "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
                "modelo-130-pagos-fraccionados-anteriores": Decimal("300"),  # claims 300 — diverges
                "modelo-130-resultados-negativos-anteriores": Decimal("0"),
            },
        )


def test_modelo_130_carry_forward_caps_prior_negative_seed_at_positive_c14(
    modelo_130_registry: _ModeloFixture,
) -> None:
    snapshot_2t = _snapshot_130(modelo_130_registry, period="2T")
    first_period_observation = registry_grounded_modelo_observation(
        modelo="130",
        filing_year=_HORIZON,
        period="1T",
        casilla_values={
            _M130_PAGO_FRACCIONADO_CASILLA: Decimal("38.00"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            validated_casilla_id("19"): Decimal("-62.00"),
        },
    )
    prior_year_income_observation = registry_grounded_modelo_observation(
        modelo="100",
        filing_year=_HORIZON - 1,
        period="0A",
        casilla_values={
            _M100_ACTIVIDAD_ECONOMICA_NET_INCOME_CASILLA: Decimal("20000.00"),
            _M100_RENDIMIENTO_SOURCE_1479_CASILLA: Decimal("0"),
            _M100_RENDIMIENTO_SOURCE_1553_CASILLA: Decimal("0"),
            _M100_RENDIMIENTO_SOURCE_1577_CASILLA: Decimal("0"),
        },
    )
    resolved_bindings = resolve_previous_filing_binding_values(
        snapshot_2t.revision,
        (first_period_observation, prior_year_income_observation),
        filing_year=_HORIZON,
        period="2T",
    )

    assert resolved_bindings["modelo-130-resultados-negativos-anteriores"] == Decimal("62.00")
    assert resolved_bindings["modelo-130-pagos-fraccionados-anteriores"] == Decimal("38.00")

    result = calculate_registry_snapshot(
        snapshot_2t,
        operation=pinned_operation_for_tests(),
        inputs={
            _M130_INGRESOS_CASILLA: Decimal("377"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("0"),
            _M130_RETENCIONES_CASILLA: Decimal("0"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("0"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("0"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
        date_context={"filing_period": date(_HORIZON, 7, 20)},
        enum_binding_values=_M130_NORMAL_MODALITY,
        binding_values=resolved_bindings,
    )

    assert result.values[_M130_DIFERENCIA_PREVIA_CASILLA] == Decimal("37.40")
    assert result.values[_M130_CARRY_FORWARD_CASILLA] == Decimal("37.40")
    assert result.values[_M130_DIFERENCIA_CASILLA] == Decimal("0.00")


def test_modelo_130_second_period_carry_forward_picks_up_first_period_saldo(
    modelo_130_registry: _ModeloFixture,
) -> None:
    """2T pulls the prior quarter's saldo-negativo-fin-periodo seed into C15.

    End-to-end real-behaviour test: build a 1T observation
    carrying `saldo-negativo-fin-periodo = 500` (the persisted seed
    produced when a 1T filing's casilla 17 ran negative), resolve
    the previous-filing bindings for a 2T snapshot through
    `resolve_previous_filing_binding_values`, pass the resolved
    map into `calculate_registry_snapshot`, and assert C15 in the
    2T calculation equals the 1T seed. C17 in 2T must then reflect
    the subtraction.

    The expected C15 value (Decimal('500')) is the 1T seed by
    construction, not a re-derivation of the formula under test —
    the binding's aggregation is `op = "copy"`, so C15 is required
    to equal the seed verbatim. No tautological assertion.
    """

    snapshot_2t = _snapshot_130(modelo_130_registry, period="2T")
    saldo_seed = Decimal("500.00")

    # The 1T filing carries casilla 07 and 16 (now read by the casilla-05
    # expanding-span carry) alongside the saldo seed.
    prior_07 = Decimal("450.00")
    prior_16 = Decimal("25.00")
    first_period_observation = registry_grounded_modelo_observation(
        modelo="130",
        filing_year=_HORIZON,
        period="1T",
        casilla_values={
            _M130_PAGO_FRACCIONADO_CASILLA: prior_07,
            _M130_HOME_DEDUCTION_CASILLA: prior_16,
            validated_casilla_id("19"): -saldo_seed,
        },
    )
    # The M100 income-reduction binding also resolves through the
    # previous-filing pipeline. Supply a zeroed 2025 0A observation
    # so the resolver completes; the test asserts the M130
    # carry-forward path independently.
    prior_year_income_observation = registry_grounded_modelo_observation(
        modelo="100",
        filing_year=_HORIZON - 1,
        period="0A",
        casilla_values={cid: Decimal("0") for cid in _M100_RENDIMIENTO_SOURCE_CASILLAS},
    )

    resolved_bindings = resolve_previous_filing_binding_values(
        snapshot_2t.revision,
        (first_period_observation, prior_year_income_observation),
        filing_year=_HORIZON,
        period="2T",
    )

    assert resolved_bindings["modelo-130-resultados-negativos-anteriores"] == saldo_seed
    # 2T casilla 05 = max(0, 07_1T) − 16_1T over the single prior quarter.
    expected_casilla_05 = max(Decimal("0"), prior_07) - prior_16
    assert resolved_bindings["modelo-130-pagos-fraccionados-anteriores"] == expected_casilla_05

    result = calculate_registry_snapshot(
        snapshot_2t,
        operation=pinned_operation_for_tests(),
        inputs={
            _M130_INGRESOS_CASILLA: Decimal("16000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("6000"),
            _M130_RETENCIONES_CASILLA: Decimal("250"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("3000"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("20"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
        date_context={"filing_period": date(_HORIZON, 7, 20)},
        enum_binding_values=_M130_NORMAL_MODALITY,
        binding_values={
            "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
            **resolved_bindings,
        },
    )

    casilla_15 = next(obs for obs in result.observations if obs.casilla_id == _M130_CARRY_FORWARD_CASILLA)
    assert casilla_15.value == saldo_seed
    assert casilla_15.absent_by_design is False
    casilla_05 = next(obs for obs in result.observations if obs.casilla_id == _M130_PAGOS_PREVIOS_CASILLA)
    assert casilla_05.value == expected_casilla_05
    assert casilla_05.absent_by_design is False

    # Casilla 17 (diferencia) is `(C14 - C15) - C16`; the carry-forward
    # subtracts the seed from the gross diferencia. Structural assert:
    # C17 is strictly less than (C14 - C16) by the seed amount.
    casilla_14 = next(obs for obs in result.observations if obs.casilla_id == _M130_DIFERENCIA_PREVIA_CASILLA)
    casilla_16 = next(obs for obs in result.observations if obs.casilla_id == _M130_HOME_DEDUCTION_CASILLA)
    casilla_17 = next(obs for obs in result.observations if obs.casilla_id == _M130_DIFERENCIA_CASILLA)
    assert _decimal_value(casilla_17) == _decimal_value(casilla_14) - saldo_seed - _decimal_value(casilla_16)


# ---------------------------------------------------------------------------
# Modelo 130 casilla 17 official form formula
# ---------------------------------------------------------------------------


def _casilla_17_and_standard_subtraction(
    modelo_130_registry: _ModeloFixture, inputs: dict[CasillaId, Decimal]
) -> tuple[object, Decimal]:
    """Calculate the 1T 2026 return; give casilla 17 and the standard subtraction (c14 - c15) - c16."""
    result = calculate_registry_snapshot(
        _snapshot_130(modelo_130_registry),
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        date_context={"filing_period": date(_HORIZON, 4, 20)},
        enum_binding_values=_M130_NORMAL_MODALITY,
        binding_values={
            "irpf.previous_year_economic_activity_net_income": Decimal("13000"),
            "modelo-130-resultados-negativos-anteriores": Decimal("0"),
        },
    )
    casilla_17 = next(obs for obs in result.observations if obs.casilla_id == _M130_DIFERENCIA_CASILLA)
    casilla_14 = next(obs for obs in result.observations if obs.casilla_id == _M130_DIFERENCIA_PREVIA_CASILLA)
    casilla_15 = next(obs for obs in result.observations if obs.casilla_id == _M130_CARRY_FORWARD_CASILLA)
    casilla_16 = next(obs for obs in result.observations if obs.casilla_id == _M130_HOME_DEDUCTION_CASILLA)
    expected = _decimal_value(casilla_14) - _decimal_value(casilla_15) - _decimal_value(casilla_16)
    return casilla_17.value, expected


def test_modelo_130_high_casilla_06_amount_does_not_zero_casilla_17(
    modelo_130_registry: _ModeloFixture,
) -> None:
    """Casilla 06 is retenciones amount, so c06/c01 does not create an Art. 109 zero branch.

    A positive apartado-II lane keeps the official casilla 17 result non-zero,
    making the retired branch observable.
    """
    casilla_17, expected = _casilla_17_and_standard_subtraction(
        modelo_130_registry,
        {
            _M130_INGRESOS_CASILLA: Decimal("15000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("5000"),
            _M130_RETENCIONES_CASILLA: Decimal("10500"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("1000000"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("0"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
    )

    assert expected != Decimal("0")
    assert casilla_17 == expected


def test_modelo_130_casilla_17_uses_standard_subtraction_for_low_retention_amount(
    modelo_130_registry: _ModeloFixture,
) -> None:
    """Casilla 17 equals the standard subtraction when the retained amount is small too.

    Oracle values: ingresos (c01) = 50000, gastos (c02) = 10000,
    rendimiento neto (c03) = 40000, retenciones (c06) = 1000.
    Formula chain: c04=8000, c05=0, c07=7000, c12=7000, c13=0, c14=7000,
    c15=0, c16=0 -> c17 = 7000.
    """
    casilla_17, expected = _casilla_17_and_standard_subtraction(
        modelo_130_registry,
        {
            _M130_INGRESOS_CASILLA: Decimal("50000"),
            _M130_GASTOS_PREVIOS_CASILLA: Decimal("10000"),
            # c03 (rendimiento neto) is computed via the
            # ``modelo-130-rendimiento-neto`` formula (c01 − c02);
            # supplying it as input would trip the computed-casilla gate.
            # c05 (pagos fraccionados anteriores) is a bound carry; at 1T the
            # expanding span is empty so it resolves to 0 absent-by-design.
            _M130_RETENCIONES_CASILLA: Decimal("1000"),
            _M130_AGRARIAN_VOLUME_CASILLA: Decimal("0"),
            _M130_AGRARIAN_WITHHELD_CASILLA: Decimal("0"),
            _M130_HOME_DEDUCTION_CASILLA: Decimal("0"),
            _M130_PRIOR_RETURN_CASILLA: Decimal("0"),
        },
    )

    assert casilla_17 == expected, (
        f"Below-threshold case: casilla 17 must equal (c14-c15)-c16 = {expected}; got {casilla_17}"
    )
    # Standard formula must yield a positive payment when income > costs and
    # retenciones are small.
    assert casilla_17 != Decimal("0"), "casilla 17 must not be zero when income=50000 and retenciones=1000"


# ---------------------------------------------------------------------------
# Retención article distinction (Art. 101.5 vs the misattributed "Art. 101.6
# sport/art"). Two grounded guards: (1) M130 has no retención-rate
# computation home, so no activity-article branch belongs in it; (2) the
# sport/artistic professional rate is the REDUCED 7% of art. 95.1.d RIRPF, not a
# distinct 15% "Art. 101.6" case.
# ---------------------------------------------------------------------------


def test_modelo_130_retencion_casilla_is_reported_amount_not_a_rate_computation(
    modelo_130_registry: _ModeloFixture,
) -> None:
    """M130 carries no retención-rate computation, so no Art. 101.5/101.6 branch.

    The retención RATE on professional activities is set by the PAYER under
    art. 95 RIRPF (developing art. 101.5 LIRPF) and reported on Modelo 111;
    Modelo 130 never computes it. In M130 the suffered retención enters as a
    manually-reported amount (casilla 06) subtracted by the official form
    arithmetic. There is therefore no place in M130 to branch
    a retención treatment on the activity article, so the "Art. 101.6
    sport/art" axis has no M130 calculation home: art. 95 RIRPF grounds the
    reported amount's provenance, not a rate the form derives.
    """
    modelo, _catalogues = modelo_130_registry
    revision = modelo.revisions[_M130_REVISION]
    retenciones = next(casilla for casilla in revision.casillas if casilla.id == _M130_RETENCIONES_CASILLA)

    assert retenciones.input_kind is InputKind.MANUAL
    assert retenciones.binding is None
    assert retenciones.formula is None
    # The retención provision (art. 95 RIRPF) grounds the reported amount's
    # provenance; it is not a rate the form computes.
    assert "rd-439-2007:art-95" in retenciones.legal_refs


def test_art_95_rirpf_grounds_sport_and_artistic_activity_at_reduced_7pct(
    modelo_130_registry: _ModeloFixture,
) -> None:
    """Issue #549 grounding: sport/artistic professional activity is the REDUCED
    7% retención of art. 95.1.d RIRPF, not a distinct 15% "Art. 101.6" case.

    The round-22 testimonial asserted an "Art. 101.6 LIRPF (deportivo/artístico)"
    at 15% distinct from the general professional 15% of art. 101.5. Grounded
    against the bundled consolidated RIRPF, that premise is wrong: art. 95.1
    RIRPF sets the general professional rate at 15% and a REDUCED 7% rate for
    contributors in the artistic/sport IAE groups (sección segunda grupos
    851-869 and sección tercera agrupaciones 01/02/03/05 — cine, danza, música,
    espectáculos). There is no 15% sport/art carve-out to model.

    Expected wording is derived from the bundled authoritative consolidated
    RIRPF (rd-439-2007 art. 95), not hand-restated: the test would fail if a
    future change encoded the testimonial's wrong 15% sport/art rate.
    """
    _modelo, catalogues = modelo_130_registry
    art_95 = catalogues.legal["rd-439-2007:art-95"]

    assert art_95.article == "95"
    # The registry declares both the general 15% and the reduced 7% rate; the
    # legal evidence gate cross-checks these phrases against the corpus at build.
    joined_required = "\n".join(art_95.required_text)
    assert "15 por ciento sobre los ingresos íntegros" in joined_required
    assert "7 por ciento" in joined_required

    # Cross-check against the bundled authoritative corpus: the reduced 7% rate
    # is the one that enumerates the artistic/sport IAE groups, and the artistic
    # groups appear only after (within) the 7% clause — never under a 15% rate.
    corpus_path = art_95.corpus_ref.split("#", 1)[0]
    corpus_text = (bundled_path() / f"{corpus_path}.extracted.md").read_text("utf-8")
    normalised = normalise_corpus_text(corpus_text)

    seven_pct_index = normalised.find(normalise_corpus_text("7 por ciento"))
    fifteen_pct_index = normalised.find(normalise_corpus_text("15 por ciento"))
    seccion_tercera_index = normalised.find(normalise_corpus_text("sección tercera"))
    grupo_851_index = normalised.find(normalise_corpus_text("851"))

    # The corpus states the general professional 15% rate first, then the
    # reduced 7% rate, whose clause enumerates the artistic/sport IAE groups.
    assert fifteen_pct_index != -1
    assert seven_pct_index != -1
    assert fifteen_pct_index < seven_pct_index
    assert seccion_tercera_index > seven_pct_index
    assert grupo_851_index > seven_pct_index
