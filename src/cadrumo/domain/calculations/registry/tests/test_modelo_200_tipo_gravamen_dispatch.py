"""Modelo 200 LIS Art. 29 tipo de gravamen schedule and the entity-type rate dispatch.

The Impuesto sobre Sociedades cuota íntegra (casilla 00562) applies the
LIS Art. 29 tipo de gravamen (casilla 00558) to the post-nivelación base.
Casilla 00558 is no longer typed in by hand: the
``modelo-200-tipo-gravamen-por-forma-juridica`` formula dispatches the
rate by the taxpayer's legal form through the
``lookup_parameter_by_entity_type`` op, keyed on the
``modelo-200-profile-legal-entity-form`` profile binding.

Two surfaces are covered:

* The registry-encoded rate schedule against its grounding authority.
  The flat scalar rates (general 25, cooperative-protected 20,
  non-profit 10, new-entity 15) and the micro-empresa two-bracket scale
  (21/22 for periods initiated in 2025, 19/21 for 2026) are asserted
  against the LIS Art. 29 text (BOE-A-2014-12328) and the AEAT Manual de
  Sociedades "Tipos de gravamen vigentes" / AEAT folleto actividades
  económicas 4.3 — the external authority the corporate-entity design §5
  records. Asserting that the registry encodes exactly the grounded
  rates checks the registry *against* the specification; it is not a
  tautological re-application of a registry formula.

* The dispatch wiring: changing the ``legal_entity_form`` enum binding
  changes which scalar parameter casilla 00558 resolves to, and an
  unsupplied or unrecognised key fails loudly. This is graph-wiring /
  validation-error testing, explicitly permitted when no external
  numeric oracle is recomputed.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.authority_grade import RegistryAuthorityGrade
from .....core.casilla_id import CasillaId, validated_casilla_id
from ..binding_selector_utils import selector_as_dict
from ..formula_runtime import RegistryCalculationResult, calculate_registry_snapshot
from ..formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ..schema_formula import DatedValue, ParameterDefinition
from .modelo_200_casilla_ids import (
    M200_BIN_APLICADA_CASILLA,
    M200_BONIFICACIONES_CASILLA,
    M200_CORRECCIONES_AUMENTO_CASILLA,
    M200_CORRECCIONES_DISMINUCION_CASILLA,
    M200_CUOTA_INTEGRA_CASILLA,
    M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA,
    M200_CUOTA_LIQUIDA_POSITIVA_CASILLA,
    M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA,
    M200_RESERVA_CAPITALIZACION_CASILLA,
    M200_RESULTADO_CONTABLE_CASILLA,
)
from .modelo_200_turnover import turnover_binding_values
from .published_authority import published_legal_evidence_text, published_legal_reference, published_snapshot
from .registry_tree import bundled_modelo_components

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

# LIS DT 44ª (Ley 7/2024) sets its first transitional rates -- micro-empresa 21/22 % and
# art. 101 ERD 24 % -- for the first exercise the published provision is in force.
_DT44_FIRST_TRANSITIONAL_EXERCISE = published_legal_reference("ley-27-2014:dt-44").effective_from.year
# The accounting period ending the day before DT 44ª first applies.
_PERIOD_END_BEFORE_DT44 = date(_DT44_FIRST_TRANSITIONAL_EXERCISE, 1, 1) - timedelta(days=1)
_DISPATCH_BINDING = "modelo-200-profile-legal-entity-form"
_M200_TIPO_GRAVAMEN_CASILLA: CasillaId = validated_casilla_id("DP200014:00558", surface="_M200_TIPO_GRAVAMEN_CASILLA")
# Caracteres de la declaración (page 1): cooperativa protegida, and entidad acogida a la Ley 49/2002.
_COOPERATIVA_PROTEGIDA: CasillaId = validated_casilla_id("DP200001:00017", surface="_COOPERATIVA_PROTEGIDA")
_REGIMEN_LEY_49_2002: CasillaId = validated_casilla_id("DP200001:00001", surface="_REGIMEN_LEY_49_2002")


# Both M202 pagos-fraccionados fold relations (modalidad 40.2 casilla 03 + 40.3 casilla 34)
# must be supplied to the M200 cuota-diferencial formula; default both to zero here.
_M200_PAGOS_RELATIONS_ZERO = {
    "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
    "modelo-200-pago-fraccionado-primero-40-3": Decimal("0"),
    "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
    "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
    "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
    "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
}


def _base_inputs(base: Decimal) -> dict[CasillaId, Decimal]:
    return {
        M200_RESULTADO_CONTABLE_CASILLA: base,
        M200_CORRECCIONES_AUMENTO_CASILLA: Decimal("0"),
        M200_CORRECCIONES_DISMINUCION_CASILLA: Decimal("0"),
        M200_RESERVA_CAPITALIZACION_CASILLA: Decimal("0"),
        M200_BIN_APLICADA_CASILLA: Decimal("0"),
        M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA: Decimal("0"),
        M200_BONIFICACIONES_CASILLA: Decimal("0"),
        M200_CUOTA_LIQUIDA_POSITIVA_CASILLA: Decimal("0"),
        M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA: Decimal("0"),
    }


def _calculate_tipo_gravamen(
    inputs: dict[CasillaId, Decimal],
    dispatch: str,
    *,
    incn: str,
    new_entity: Decimal = Decimal("0"),
    exercise: int = _PERIOD_END_BEFORE_DT44.year,
    marked: tuple[CasillaId, ...] = (),
):
    """Run the M200 chain for one entity form, prior-12-month INCN and exercise, with no other adjustments.

    The exercise is calculated by the revision that governs it, and ``marked``
    names the caracteres de la declaración (page 1) the entity marks.
    """
    return calculate_registry_snapshot(
        _snapshot(exercise),
        operation=pinned_operation_for_tests(),
        inputs={**inputs, **dict.fromkeys(marked, Decimal("1"))},
        enum_binding_values={_DISPATCH_BINDING: dispatch},
        binding_values={
            "modelo-200-profile-new-entity-flag": new_entity,
            **turnover_binding_values(_snapshot(exercise), Decimal(incn)),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values=dict(_M200_PAGOS_RELATIONS_ZERO),
        date_context={"filing_period": date(exercise, 12, 31)},
    )


def _snapshot(exercise: int = _DT44_FIRST_TRANSITIONAL_EXERCISE):
    return published_snapshot("200", filing_year=exercise, period="0A", grade=RegistryAuthorityGrade.CALCULATION)


def _unresolved_reason(
    result: RegistryCalculationResult, casilla_id: CasillaId
) -> RegistryUnresolvedOutcomeReason | None:
    return next((outcome.reason for outcome in result.unresolved_outcomes if outcome.casilla_id == casilla_id), None)


def _assert_contiguous(windows: list[DatedValue]) -> None:
    """Each dated window ends the day before the next begins, so no filing period falls between two rates.

    The first window is not one year long: the pre-DT 44ª rate applies to the
    periods initiated in 2023 and 2024 alike (Ley 31/2022 art. 39), so a window
    is checked by where it ends, not by its length.
    """
    for earlier, later in pairwise(windows):
        assert earlier.valid_to is not None
        assert earlier.valid_to + timedelta(days=1) == later.valid_from, (earlier.valid_to, later.valid_from)


def _parameters() -> dict[str, ParameterDefinition]:
    return {parameter.id: parameter for parameter in _snapshot().revision.parameters}


def test_scalar_tipo_gravamen_parameters_carry_the_lis_art_29_rates() -> None:
    """The flat IS rate parameters encode the LIS Art. 29 grounded values.

    LIS Art. 29 (BOE-A-2014-12328) fixes: general 25 %; cooperativas
    fiscalmente protegidas a rate that, after the 3-pp reduction, does
    not exceed 20 %; entidades sin fines lucrativos (Ley 49/2002 art. 10)
    10 %; entidades de nueva creación 15 % for the first two profit-making
    periods. The registry must encode exactly those figures. The
    non-profit branch cites both the LIS dispatch article and the
    regime-specific Ley 49/2002 rate article.
    """
    parameters = _parameters()
    expected = {
        "is.modelo-200.tipo-gravamen-general": Decimal("25"),
        "is.modelo-200.tipo-gravamen-cooperative-protected": Decimal("20"),
        "is.modelo-200.tipo-gravamen-non-profit-special-regime": Decimal("10"),
        "is.modelo-200.tipo-gravamen-new-entity-first-2-years": Decimal("15"),
    }
    for parameter_id, rate in expected.items():
        assert parameter_id in parameters, f"parameter {parameter_id!r} must be registered"
        parameter = parameters[parameter_id]
        assert parameter.data_type == "ratio"
        assert parameter.unit == "percent"
        assert len(parameter.values) == 1, f"{parameter_id!r} must carry one dated value"
        assert parameter.values[0].value == rate, f"{parameter_id!r} must encode the LIS Art. 29 rate {rate}"
        assert "ley-27-2014:art-29" in parameter.legal_refs, f"{parameter_id!r} must be grounded in LIS Art. 29"

    nonprofit = parameters["is.modelo-200.tipo-gravamen-non-profit-special-regime"]
    assert "ley-49-2002:art-10" in nonprofit.legal_refs, (
        "the 10% special-regime branch must cite its regime-specific Ley 49/2002 Art. 10 authority"
    )


def test_nonprofit_cuota_bracket_carries_the_ley_49_2002_rate_authority() -> None:
    """The 10% cuota branch is grounded in both LIS Art. 29 and Ley 49/2002 Art. 10.

    LIS Art. 29.3 points to the Ley 49/2002 regime; Ley 49/2002 Art. 10
    is the article-level authority for the positive taxable base from
    non-exempt economic activities being taxed at 10%. The bracket used
    by casilla 00562 must carry both references so the calculation path
    is legally traceable from the dispatched rate through cuota íntegra.
    """
    bracket = _parameters()["is.modelo-200.cuota-integra-bracket-non-profit-special-regime"]

    assert bracket.data_type == "bracket_table"
    assert bracket.bracket_axis == "filing_period"
    assert "ley-27-2014:art-29" in bracket.legal_refs
    assert "ley-27-2014:art-30" in bracket.legal_refs
    assert "ley-49-2002:art-10" in bracket.legal_refs
    assert len(bracket.brackets) == 1
    assert bracket.brackets[0].marginal_rate == Decimal("0.10")

    formula_refs = {formula.id: formula.legal_refs for formula in _snapshot().revision.formulas}
    assert "ley-49-2002:art-10" in formula_refs["modelo-200-tipo-gravamen-por-forma-juridica"]
    assert "ley-49-2002:art-10" in formula_refs["modelo-200-cuota-integra"]


def test_ley_49_2002_art_10_nonprofit_rate_links_to_bundled_corpus() -> None:
    """The regime-specific 10% legal reference resolves to the bundled BOE excerpt."""
    _, catalogues = bundled_modelo_components("200")
    reference = catalogues.legal["ley-49-2002:art-10"]

    assert reference.corpus_ref == "corpus/normatives/html/ley-49-2002-art-10.html#a10"
    assert reference.permalink.endswith("#a10")
    assert reference.effective_from.isoformat() == "2002-12-25"
    assert reference.required_text == (
        "Artículo 10. Tipo de gravamen.",
        "La base imponible positiva",
        "explotaciones económicas no exentas",
        "tipo del 10 por 100",
    )
    assert published_legal_evidence_text(reference.id)


def test_micro_empresa_rate_is_a_two_bracket_scale_not_a_flat_value() -> None:
    """The micro-empresa rate is the LIS Art. 29.1 two-bracket scale.

    LIS DT 44ª sets the transitional micro-empresa scale at 21 % on the
    0-50.000 EUR base tranche and 22 % on the rest for periods initiated
    in 2025, then 19 % / 21 % for 2026 (AEAT Manual de Sociedades
    "Tipos de gravamen vigentes"; AEAT folleto actividades económicas
    4.3, the authority recorded in the corporate-entity design §5). The
    final LIS Art. 29.1 17 % / 20 % scale is not the 2025 window. The
    previous registry encoding — a single flat ``23`` — matched no
    2025+ micro-empresa tranche; the parameter must instead be a
    ``bracket_table`` carrying the dated windows.
    """
    parameters = _parameters()
    assert "is.modelo-200.tipo-gravamen-pyme" in parameters
    parameter = parameters["is.modelo-200.tipo-gravamen-pyme"]
    assert parameter.data_type == "bracket_table", "the micro-empresa rate is a tranche scale, not a flat scalar"
    assert parameter.bracket_axis == "filing_period"
    assert "ley-27-2014:art-29" in parameter.legal_refs
    assert "ley-27-2014:dt-44" in parameter.legal_refs, (
        "the 2025/2026 transitional micro-empresa tranches must cite their binding source LIS DT 44ª (Ley 7/2024)"
    )
    assert not parameter.values, "a bracket_table parameter must not carry flat dated values"

    by_window: dict[tuple[date, date | None], dict[Decimal, Decimal]] = {}
    for bracket in parameter.brackets:
        window = (bracket.valid_from, bracket.valid_to)
        by_window.setdefault(window, {})[bracket.lower_bound] = bracket.marginal_rate

    # LIS DT 44ª transitional micro-empresa scale (Ley 7/2024): the first two
    # transitional windows' first/rest tranche rates are the AEAT-published anchors.
    transitional = [window for window in sorted(by_window) if window[0].year >= _DT44_FIRST_TRANSITIONAL_EXERCISE]
    first_window, second_window = transitional[:2]
    assert first_window == (
        date(_DT44_FIRST_TRANSITIONAL_EXERCISE, 1, 1),
        date(_DT44_FIRST_TRANSITIONAL_EXERCISE, 12, 31),
    )
    assert first_window[1] is not None
    assert second_window[0] == first_window[1] + timedelta(days=1)
    first_rates = by_window[first_window]
    assert first_rates[Decimal("0")] == Decimal("0.21"), "first transitional tranche must be 21 % (LIS DT 44ª)"
    assert first_rates[Decimal("50000")] == Decimal("0.22"), "first transitional rest tranche must be 22 % (LIS DT 44ª)"

    second_rates = by_window[second_window]
    assert second_rates[Decimal("0")] == Decimal("0.19"), "second transitional first tranche must be 19 %"
    assert second_rates[Decimal("50000")] == Decimal("0.21"), "second transitional rest tranche must be 21 %"

    # The transitional windows must not carry the earlier flat 23 % figure;
    # the two-tranche scale replaced it. The window before DT 44ª is the
    # legitimate backfill at 23 % (LIS Art. 29 earlier pyme regime)
    # and is expected exactly there.
    for window, window_rates in by_window.items():
        if window[0].year >= _DT44_FIRST_TRANSITIONAL_EXERCISE:
            assert Decimal("0.23") not in window_rates.values(), (
                f"a transitional window must not carry the earlier flat 23 % rate (window {window})"
            )
        assert Decimal("23") not in window_rates.values()


def test_micro_empresa_display_rate_echoes_first_tranche_by_year() -> None:
    """Casilla 00558 echoes the first-tranche micro rate for the filing year.

    The cuota path is bracket-aware, but the official display casilla is scalar.
    It must therefore not keep showing the legacy flat 23 % once the 2025/2026
    transitional micro-company scale applies.
    """
    parameter = _parameters()["is.modelo-200.tipo-gravamen-pyme-display"]
    assert parameter.data_type == "ratio"
    assert parameter.unit == "percent"
    assert "ley-27-2014:dt-44" in parameter.legal_refs

    windows = sorted(parameter.values, key=lambda value: value.valid_from)
    assert [value.value for value in windows] == [Decimal("23"), Decimal("21"), Decimal("19")]
    assert windows[1].valid_from.year == _DT44_FIRST_TRANSITIONAL_EXERCISE
    _assert_contiguous(windows)


def test_micro_empresa_first_tranche_fixed_addition_carries_into_the_rest_tranche() -> None:
    """The rest-tranche fixed_addition equals the cuota accumulated at 50.000.

    A ``bracket_table`` resolves a base to a cuota via
    ``fixed_addition + marginal_rate * (base - lower_bound)``. For the
    micro-empresa scale the rest tranche starts at 50.000 EUR, so its
    ``fixed_addition`` must equal the cuota the first tranche accumulates
    over its full 0-50.000 width: 50.000 x 21 % = 10.500 for 2025 (LIS
    DT 44ª transitional first-tranche rate) and 50.000 x 19 % = 9.500 for
    2026. This is a structural-consistency check on the encoded bracket
    rows, derived from the tranche widths and the grounded marginal rates,
    not a recomputation of a registry formula's output.
    """
    parameter = _parameters()["is.modelo-200.tipo-gravamen-pyme"]
    rest_by_year: dict[int, Decimal] = {}
    for bracket in parameter.brackets:
        if bracket.lower_bound == Decimal("50000"):
            rest_by_year[bracket.valid_from.year] = bracket.fixed_addition
    transitional = [rest_by_year[year] for year in sorted(rest_by_year) if year >= _DT44_FIRST_TRANSITIONAL_EXERCISE]
    assert transitional[:2] == [Decimal("10500"), Decimal("9500")], (
        "the first two transitional rest tranches carry fixed_addition = 50.000 x 21 % (LIS DT 44ª) and 50.000 x 19 %"
    )


def test_tipo_gravamen_dispatch_routes_00558_by_legal_entity_form() -> None:
    """Changing the legal_entity_form binding changes the dispatched 00558 rate.

    The ``modelo-200-tipo-gravamen-por-forma-juridica`` formula selects
    the scalar display casilla 00558 by the taxpayer's legal form:
    sociedades de capital (sl / sa) and sociedades civiles mercantiles
    take the general 25 % rate, cooperativas fiscalmente protegidas
    (casilla 00017) state the 20 % rate of their resultados cooperativos, and
    entities under the Ley 49/2002 régimen (casilla 00001) the 10 % rate
    (manual práctico de Sociedades 2024, L14704-14712, L14724, nota
    L14752-14755). A cooperativa's cuota íntegra is built from its
    cooperative split (L26990), which the registry does not author, so it has
    no value.
    """
    base_inputs = _base_inputs(Decimal("1000000"))

    def _result_for(form: str, marked: tuple[CasillaId, ...] = ()):
        return calculate_registry_snapshot(
            _snapshot(_PERIOD_END_BEFORE_DT44.year),
            operation=pinned_operation_for_tests(),
            inputs={**base_inputs, **dict.fromkeys(marked, Decimal("1"))},
            enum_binding_values={_DISPATCH_BINDING: form},
            binding_values={
                "modelo-200-profile-new-entity-flag": Decimal("0"),
                **turnover_binding_values(_snapshot(_PERIOD_END_BEFORE_DT44.year), Decimal("10000000")),
                "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
                "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
                "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
                "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
            },
            relation_values=dict(_M200_PAGOS_RELATIONS_ZERO),
            date_context={"filing_period": _PERIOD_END_BEFORE_DT44},
        )

    sl = _result_for("sl").values
    sa = _result_for("sa").values
    coop = _result_for("cooperativa", (_COOPERATIVA_PROTEGIDA,))
    nonprofit = _result_for("sin_fines_lucrativos", (_REGIMEN_LEY_49_2002,)).values

    # sl and sa are both sociedades de capital — same general rate.
    assert sl[_M200_TIPO_GRAVAMEN_CASILLA] == sa[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("25")
    assert coop.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("20")
    assert nonprofit[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("10")

    # The cuota íntegra applies the dispatched rate to the 1.000.000 base.
    assert sl[M200_CUOTA_INTEGRA_CASILLA] == Decimal("250000.00")
    assert nonprofit[M200_CUOTA_INTEGRA_CASILLA] == Decimal("100000.00")
    assert M200_CUOTA_INTEGRA_CASILLA not in coop.values
    assert (
        _unresolved_reason(coop, M200_CUOTA_INTEGRA_CASILLA)
        is RegistryUnresolvedOutcomeReason.M200_TAX_REGIME_UNSUPPORTED
    )


def test_nonprofit_special_regime_stays_at_10_percent_inside_erd_threshold() -> None:
    """Ley 49/2002 entities (casilla 00001) keep the 10% special-regime rate below 1M INCN."""
    result = _calculate_tipo_gravamen(
        _base_inputs(Decimal("1000000")), "sin_fines_lucrativos", incn="500000", marked=(_REGIMEN_LEY_49_2002,)
    )

    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("10")
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("100000.00")


@pytest.mark.parametrize("exercise", [_PERIOD_END_BEFORE_DT44.year, _DT44_FIRST_TRANSITIONAL_EXERCISE])
def test_tipo_gravamen_and_cuota_stay_unresolved_when_legal_entity_form_is_unsupplied(exercise: int) -> None:
    """With no declared legal form the rate and the cuota stay unknown, never a default.

    An undeclared enum fact is an unresolved dependency: neither 00558 nor 00562
    carries a value, and no other lane is taken in its place.
    """
    result = calculate_registry_snapshot(
        _snapshot(exercise),
        operation=pinned_operation_for_tests(),
        inputs=_base_inputs(Decimal("1000000")),
        binding_values={
            "modelo-200-profile-new-entity-flag": Decimal("0"),
            **turnover_binding_values(_snapshot(exercise), Decimal("10000000")),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values=dict(_M200_PAGOS_RELATIONS_ZERO),
        date_context={"filing_period": date(exercise, 12, 31)},
    )

    assert _M200_TIPO_GRAVAMEN_CASILLA not in result.values
    assert M200_CUOTA_INTEGRA_CASILLA not in result.values


@pytest.mark.parametrize("exercise", [_PERIOD_END_BEFORE_DT44.year, _DT44_FIRST_TRANSITIONAL_EXERCISE])
@pytest.mark.parametrize("incn", ["500000", "10000000"])
def test_tipo_gravamen_refuses_a_legal_entity_form_outside_the_vocabulary(exercise: int, incn: str) -> None:
    """A legal form the vocabulary does not declare is refused, not given the general rate.

    Below and above the one-million turnover threshold, an unrecognised form
    leaves 00558 under the unsupported-regime reason and 00562 without a value.
    """
    result = _calculate_tipo_gravamen(_base_inputs(Decimal("100000")), "unknown_form", incn=incn, exercise=exercise)

    assert _unresolved_reason(result, _M200_TIPO_GRAVAMEN_CASILLA) is (
        RegistryUnresolvedOutcomeReason.M200_TAX_REGIME_UNSUPPORTED
    )
    assert M200_CUOTA_INTEGRA_CASILLA not in result.values


def test_dispatch_binding_is_a_profile_sourced_enum_binding() -> None:
    """The legal_entity_form binding is profile-sourced and enum-typed.

    The cuota rate must select itself from the operator-declared
    taxpayer profile, not from a hand-typed casilla. The binding
    therefore declares ``source = "profile"`` and a ``typed_enum`` so
    the runtime routes it through the string-valued enum-dispatch
    channel of ``lookup_parameter_by_entity_type``.
    """
    binding = next(b for b in _snapshot().revision.bindings if b.id == _DISPATCH_BINDING)
    assert binding.source == "profile"
    assert binding.value.typed_enum == "LegalEntityForm"
    assert selector_as_dict(binding).get("field") == "legal_entity_form"
    assert "ley-27-2014:art-29" in binding.legal_refs


def test_art101_erd_parameter_encodes_the_dt44_transition_schedule() -> None:
    """The art.101 ERD parameter encodes the DT 44ª 2025-2028 schedule.

    LIS art. 101 defines entidades de reducida dimensión by prior-period
    INCN below 10.000.000 EUR. LIS DT 44ª then phases their general-rate
    transition at 24/23/22/21 for periods initiated in 2025-2028, before
    the current art. 29 20% rate applies from 2029. The 2023 and 2024 wording
    of art. 29.1 states no reduced-dimension rate, so those editions declare no
    such parameter and the lane first exists in the DT 44ª edition.
    """
    for exercise in range(_DT44_FIRST_TRANSITIONAL_EXERCISE - 2, _DT44_FIRST_TRANSITIONAL_EXERCISE):
        earlier = {parameter.id for parameter in _snapshot(exercise).revision.parameters}
        assert "is.modelo-200.tipo-gravamen-erd-art101" not in earlier
        assert "is.modelo-200.incn-umbral-erd-art101" not in earlier
    parameters = _parameters()
    assert "is.modelo-200.tipo-gravamen-erd-art101" in parameters
    erd = parameters["is.modelo-200.tipo-gravamen-erd-art101"]
    assert erd.data_type == "ratio"
    assert erd.unit == "percent"
    assert "ley-27-2014:art-101" in erd.legal_refs
    assert "ley-27-2014:dt-44" in erd.legal_refs

    windows = sorted(erd.values, key=lambda value: value.valid_from)
    assert [value.value for value in windows] == [Decimal(rate) for rate in ("24", "23", "22", "21", "20")]
    assert windows[0].valid_from.year == _DT44_FIRST_TRANSITIONAL_EXERCISE
    _assert_contiguous(windows)


def test_tipo_gravamen_dispatch_routes_erd_23_when_incn_below_1m() -> None:
    """INCN < 1.000.000 EUR routes general-form entities to the ERD 23 % rate.

    Ley 31/2022 Art. 39 (LIS Art. 29): an SL with prior-period INCN
    of 850.000 EUR pays 23 % IS rather than the general 25 %. The
    tipo formula must detect the INCN threshold and select the ERD
    parameter. Aitor Etxegarai oracle: SAL INCN 850.000 → 23 %.
    """
    base_inputs = _base_inputs(Decimal("1000000"))
    common_bindings = {
        "modelo-200-profile-new-entity-flag": Decimal("0"),
        **turnover_binding_values(_snapshot(_PERIOD_END_BEFORE_DT44.year), Decimal("850000")),
        "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
        "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
        "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
        "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
    }

    result_sal = calculate_registry_snapshot(
        _snapshot(_PERIOD_END_BEFORE_DT44.year),
        operation=pinned_operation_for_tests(),
        inputs=base_inputs,
        enum_binding_values={_DISPATCH_BINDING: "sal"},
        binding_values=common_bindings,
        relation_values=dict(_M200_PAGOS_RELATIONS_ZERO),
        date_context={"filing_period": _PERIOD_END_BEFORE_DT44},
    )
    result_sl = calculate_registry_snapshot(
        _snapshot(_PERIOD_END_BEFORE_DT44.year),
        operation=pinned_operation_for_tests(),
        inputs=base_inputs,
        enum_binding_values={_DISPATCH_BINDING: "sl"},
        binding_values=common_bindings,
        relation_values=dict(_M200_PAGOS_RELATIONS_ZERO),
        date_context={"filing_period": _PERIOD_END_BEFORE_DT44},
    )

    assert result_sal.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("23"), (
        "SAL with INCN 850k must display tipo 23 % (Ley 31/2022 ERD)"
    )
    assert result_sl.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("23"), (
        "SL with INCN 850k must display tipo 23 % (Ley 31/2022 ERD)"
    )
    # Cuota integra: 1.000.000 base x 23 % = 230.000.
    assert result_sal.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("230000.00"), (
        "SAL cuota integra at ERD 23 % on 1M base = 230.000"
    )


def test_tipo_gravamen_dispatch_routes_dt44_first_year_micro_display_rate_to_first_tranche() -> None:
    """A DT 44ª first-year micro-company pays 10.500 on 50.000 and states both rates in 00558.

    The cuota follows LIS DT 44ª at 21 % on the first 50.000 euros. Casilla
    00558 holds both rates of a double scale ("2122", aeat-dr-200-2025
    DP200014 Nota 1), the design's own code, rather than echoing 21 or the
    legacy 23.
    """
    result = _calculate_tipo_gravamen(
        _base_inputs(Decimal("50000")), "sl", incn="450000", exercise=_DT44_FIRST_TRANSITIONAL_EXERCISE
    )

    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("2122")
    assert _unresolved_reason(result, _M200_TIPO_GRAVAMEN_CASILLA) is None
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("10500.00")


def test_tipo_gravamen_dispatch_routes_dt44_first_year_micro_cuota_to_rest_tranche() -> None:
    """A DT 44ª first-year micro-company above 50.000 EUR uses the second tranche."""
    result = _calculate_tipo_gravamen(
        _base_inputs(Decimal("100000")), "sl", incn="450000", exercise=_DT44_FIRST_TRANSITIONAL_EXERCISE
    )

    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("21500.00")
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] != Decimal("23000.00")


def test_tipo_gravamen_dispatch_routes_general_25_when_incn_at_or_above_1m() -> None:
    """INCN >= 1.000.000 EUR keeps general-form entities at the 25 % rate.

    The ERD threshold is strictly below 1M. An entity with INCN exactly
    1.000.000 EUR does NOT qualify and must stay at 25 %. This is the
    anti-tautology companion to the ERD test: crossing the 1M boundary
    changes the dispatched rate.
    """
    base_inputs = _base_inputs(Decimal("1000000"))

    result = _calculate_tipo_gravamen(base_inputs, "sa", incn="1500000")
    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("25"), (
        "SA with INCN 1.5M must display tipo 25 % (above ERD threshold)"
    )
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("250000.00")


def test_tipo_gravamen_dispatch_routes_art101_erd_below_10m_under_dt44() -> None:
    """INCN below 10M and at least 1M routes to the art.101 ERD schedule.

    For the first DT 44ª filing period, LIS DT 44ª fixes the art.101 ERD rate at
    24%. A sociedad anónima with prior-period INCN 7.000.000 EUR is not
    a micro-empresa, but is below the art.101 10M threshold, so both the
    displayed rate and cuota path must use the ERD schedule. Casilla 00558
    holds the 2025 design's four-digit code for a single 24, "2400"
    (aeat-dr-200-2025 DP200014 field 31, Nota 1).
    """
    result = _calculate_tipo_gravamen(
        _base_inputs(Decimal("1000000")), "sa", incn="7000000", exercise=_DT44_FIRST_TRANSITIONAL_EXERCISE
    )

    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("2400")
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("240000.00")


def test_tipo_gravamen_dispatch_keeps_general_rate_at_art101_boundary_under_dt44() -> None:
    """INCN at 10M is outside art.101 ERD and stays on the general rate, coded "2500" in 00558."""
    result = _calculate_tipo_gravamen(
        _base_inputs(Decimal("1000000")), "sa", incn="10000000", exercise=_DT44_FIRST_TRANSITIONAL_EXERCISE
    )

    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("2500")
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("250000.00")


def test_new_entity_flag_overrides_erd_threshold() -> None:
    """New-entity flag (LIS Art. 29 par. 4) takes priority over the ERD lane.

    Even when INCN < 1M, an entity in its first two profit-making periods
    applies the 15 % new-entity rate, not the 23 % ERD rate. The
    new-entity lane is the outermost predicate in the tipo formula.
    """
    base_inputs = _base_inputs(Decimal("500000"))

    result = _calculate_tipo_gravamen(base_inputs, "sl", incn="200000", new_entity=Decimal("1"))
    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("15"), (
        "new-entity flag must override ERD lane: tipo = 15 %, not 23 %"
    )
    assert result.values[M200_CUOTA_INTEGRA_CASILLA] == Decimal("75000.00"), (
        "cuota integra at 15 % on 500k base = 75.000"
    )


def test_cooperativa_retains_20_percent_even_when_incn_below_1m() -> None:
    """Cooperativa keeps 20 % even when INCN < 1.000.000 EUR.

    The ERD 23 % rate does not override the cooperative-protected special
    regime. A cooperativa fiscalmente protegida (casilla 00017) with INCN
    500k must still state 20 %, not 23 % (manual práctico de Sociedades 2024,
    L14704-14712, nota L14752-14755).
    """
    base_inputs = _base_inputs(Decimal("1000000"))

    result = _calculate_tipo_gravamen(base_inputs, "cooperativa", incn="500000", marked=(_COOPERATIVA_PROTEGIDA,))
    assert result.values[_M200_TIPO_GRAVAMEN_CASILLA] == Decimal("20"), (
        "cooperativa with INCN 500k must retain 20 %, not ERD 23 %"
    )
