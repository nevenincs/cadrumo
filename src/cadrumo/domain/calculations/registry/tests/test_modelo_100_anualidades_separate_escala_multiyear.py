"""M100 anualidades por alimentos separate-escala in every filing-grade edition with the per-child block, and the below-floor input surface.

The 2020 and 2021 revisions remain authored but lie below the published
filing-year floor, so their casilla 0527 input surface is inspected on the
authored declarations and their filing selection must refuse.

LIRPF art. 64 (estatal) / art. 75 (autonómica) grant judicial anualidades por
alimentos a favor de los hijos a SEPARATE-escala treatment: the art. 63 escala
is applied separately to the anualidades (casilla 0527) and to the rest of the
base liquidable general (0505 - 0527), and the total is minorada by the escala
applied to the mínimo personal y familiar INCREMENTADO EN 1.980 EUR, floored at
0. This module proves this régimen for the 2020-2023 revisions in addition to
2024/2025, where casilla 0505 is now computed (max(0, 0500)) rather than a
manual input.

Casilla 0527 input surface differs by year, verified against the bundled AEAT
Diseño de Registros for each revision. 2020 and 2021 both carry 0527 (IMPALIM)
as a single scalar `tipo_ImpPositivo` field (2021 XSD: `maxOccurs="1"`) with no
per-child structure, so it is a direct manual input in both years. 2022 and
2023 introduce a 5-child "Hijo/Hija N: Importe de las anualidades por alimentos
satisfechas" repeating block (casillas 1741/1744/1747.../1759) and 0527 is
computed as their sum (the 2021 revision's now-deleted
`renta-anualidades-alimentos-hijos-suma` formula wrongly summed casillas
1741/1744/1749/1754/1759, which in 2021 are unrelated Anexo C
aportaciones/contribuciones a sistemas de previsión social fields, not the
per-child anualidades block that only exists from 2022 onward).

Non-tautological grounding: the expected cuota is DERIVED from the LIRPF art. 63
escala general estatal tramos (external BOE authority, bundled ley-35-2006.html;
verified per-year against each renta-{year}-escala-estatal-base-general registry
parameter — 2021-2024 carry 6 tramos, the 300.000 € split having arrived via
Ley 11/2020 effective 2021), applied
through the separate-escala ASSEMBLY that art. 64 mandates (escala(0527) +
escala(0505 - 0527) - escala(mínimo + 1.980), floored). The lookup_bracket
primitive is separately tested; what these tests exercise is the if_then_else
régimen assembly. The actual computed 0505 and 0521 are read from the engine
and fed into the derivation, so the tests are robust to the upstream
base-liquidable / mínimo chain and pin the assembly, not those inputs. The
ordering shortcut < separate < no-benefit is the structural anchor: the fix
raises the cuota above the retired subtract-from-base shortcut while keeping the
benefit genuine (below the no-benefit single escala).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.casilla_id import CasillaId, validated_casilla_id
from ..authority import PinnedAuthorityOperation
from ..formula_runtime import calculate_registry_snapshot
from ..runtime_graph import expression_casilla_refs
from ..schema import RegistrySnapshot
from ..schema_references import TemporalProjectionDirection
from ..tests.published_authority import assert_projected_outside_support
from .authored_editions import (
    authored_revisions_where,
    filing_grade_exercises,
    filing_year_envelope,
    single_exercise_editions,
)
from .modelo_100_registry_support import M100_NO_DESCENDANT_MATERNIDAD_BINDINGS, M100_NO_LET_PROPERTY_BINDINGS
from .published_authority import (
    PublishedGovernedFactSource,
    published_authored_revision,
    published_revision,
    published_supported_filing_years,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

#: The per-child "Hijo/Hija 1: Importe de las anualidades" box the per-child block opens with.
_FIRST_CHILD_ANUALIDADES = validated_casilla_id("1741", surface="test_m100_anualidades_multiyear")


def _computes_0527_from_child_block(year: int) -> bool:
    revision = published_authored_revision("100", year=year)
    return any(
        str(formula.target_casilla_id) == "0527"
        and _FIRST_CHILD_ANUALIDADES in expression_casilla_refs(formula.expression)
        for formula in revision.formulas
    )


# The filing-grade exercises whose edition sums 0527 from the per-child block, which
# the escala table below is grounded for; the authored exercises below the support
# floor keep 0527 as a manual scalar.
_SEPARATE_ESCALA_YEARS = tuple(year for year in filing_grade_exercises("100") if _computes_0527_from_child_block(year))
_MANUAL_ANUALIDADES_YEARS = tuple(
    year for year in single_exercise_editions("100") if year < filing_year_envelope().floor
)
assert _SEPARATE_ESCALA_YEARS
assert _MANUAL_ANUALIDADES_YEARS
# The authored revisions below the support floor that declare 1741-1759 as Anexo C
# pension fields; the retired sum formula wrongly read those fields into 0527.
_ANEXO_C_PENSION_FIELD_IDS = ("1741", "1744", "1749", "1754", "1759")
_ANEXO_C_OVERLAP_REVISIONS = tuple(
    str(revision.id)
    for revision in authored_revisions_where(
        "100",
        lambda revision: (
            revision.valid_from.year < PublishedGovernedFactSource().supported_filing_years().floor
            and set(_ANEXO_C_PENSION_FIELD_IDS) <= {str(casilla.id) for casilla in revision.casillas}
        ),
    )
)
assert _ANEXO_C_OVERLAP_REVISIONS, "no below-floor Modelo 100 revision declares the Anexo C pension fields"
_TOLERANCE = Decimal("0.01")

# LIRPF art. 63 escala general estatal tramos (BOE consolidated Ley 35/2006
# art. 63; verified byte-identical against each
# renta-{year}-escala-estatal-base-general registry parameter). The split into
# a 300.000 EUR / 24,5% top bracket arrived via Ley 11/2020 effective filing
# year 2021, so 2021-2023 carry 6 tramos.
_ESTATAL_TRAMOS_2021_2023: tuple[tuple[Decimal, Decimal | None, Decimal, Decimal], ...] = (
    (Decimal("0"), Decimal("12450"), Decimal("0"), Decimal("0.095")),
    (Decimal("12450"), Decimal("20200"), Decimal("1182.75"), Decimal("0.12")),
    (Decimal("20200"), Decimal("35200"), Decimal("2112.75"), Decimal("0.15")),
    (Decimal("35200"), Decimal("60000"), Decimal("4362.75"), Decimal("0.185")),
    (Decimal("60000"), Decimal("300000"), Decimal("8950.75"), Decimal("0.225")),
    (Decimal("300000"), None, Decimal("62950.75"), Decimal("0.245")),
)


def _escala(amount: Decimal, year: int) -> Decimal:
    """Cuota per the LIRPF art. 63 escala general estatal tramos for `year`."""
    assert year in _SEPARATE_ESCALA_YEARS, f"no grounded escala tramos table for {year}"
    for lower, upper, fixed, rate in _ESTATAL_TRAMOS_2021_2023:
        if upper is None or amount <= upper:
            return fixed + (amount - lower) * rate
    raise AssertionError(f"amount {amount!r} outside escala range for {year}")


def _c(value: str) -> CasillaId:
    return validated_casilla_id(value, surface="test_m100_anualidades_multiyear")


_LATER_NEUTRAL_BINDINGS: dict[str, Decimal] = {
    "renta-profile-incremento-guarderia": Decimal("0"),
    # The edition-specific Art. 81 maternidad cotizaciones fact; this filer has no descendants.
    "renta-profile-deduccion-maternidad-cotizaciones": Decimal("0"),
    "renta-maritime-gross-navigation-income": Decimal("0"),
    "renta-maritime-annual-salary": Decimal("0"),
    "renta-maritime-qualifying-days": Decimal("0"),
    "renta-profile-unidad-familiar-otros-miembros-base": Decimal("0"),
    "renta-profile-madrid-nacimiento-adopcion-eligible-count": Decimal("0"),
    # Madrid cuidado de ascendientes arrives with a later edition; no ascendant rows, so its count is zero.
    "renta-profile-deduccion-madrid-cuidado-ascendientes-count": Decimal("0"),
}
_LATER_NEUTRAL_BOOLEAN_BINDINGS: dict[str, bool] = {"renta-maritime-path-rebeca": False}

_TRABAJO_INGRESOS = Decimal("16896")
_ANUALIDADES = Decimal("3000")
_ANUALIDADES_ABOVE_BASE = Decimal("25000")


def _anualidades_casilla(year: int) -> CasillaId:
    # 2022-2023 introduce the per-child "Hijo/Hija N: Importe de las
    # anualidades..." block and compute 0527 from casilla 1741
    # (renta-{year}-anualidades-alimentos-hijos-suma). The 2020-2021 manual
    # 0527 surface is covered on the authored declarations below.
    assert year in _SEPARATE_ESCALA_YEARS
    return _c("1741")


def _run(
    snapshot: RegistrySnapshot,
    year: int,
    *,
    anualidades: Decimal | None,
    flag: Decimal = Decimal("1"),
) -> dict[CasillaId, Decimal]:
    inputs: dict[CasillaId, Decimal] = {_c("0003"): _TRABAJO_INGRESOS}
    if anualidades is not None:
        inputs[_anualidades_casilla(year)] = anualidades
    binding_values = {
        "renta-profile-has-economic-activity": Decimal("1"),
        "renta-profile-income-family-excluded-capital-mobiliario": Decimal("0"),
        "renta-profile-income-family-excluded-capital-inmobiliario": Decimal("0"),
        **M100_NO_LET_PROPERTY_BINDINGS,
        "renta-profile-income-family-excluded-ganancias-patrimoniales": Decimal("0"),
        "renta-profile-estimacion-directa": Decimal("1"),
        "renta-modelo-100-estimacion-directa-es-normal": Decimal("1"),
        "renta-profile-anualidades-sin-minimo-descendientes": flag,
        "renta-profile-minimo-descendientes-estatal": Decimal("0"),
        "renta-profile-minimo-descendientes-autonomico": Decimal("0"),
        # No ascendant rows: the mínimo por ascendientes aggregates are zero.
        "renta-profile-minimo-ascendientes-estatal": Decimal("0"),
        "renta-profile-minimo-ascendientes-autonomico": Decimal("0"),
        # An individual filer without minor children in the unit, and no
        # negative general base carried in from earlier ejercicios.
        "renta-profile-declaration-type": Decimal("1"),
        "renta-profile-family-minor-children-in-unit": Decimal("0"),
        "renta-base-liquidable-negativa-general-anterior": Decimal("0"),
        "renta-base-liquidable-negativa-general-em4-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-gyp-ahorro-em4-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-gyp-ahorro-em3-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-gyp-ahorro-em2-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-gyp-ahorro-em1-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-rcm-ahorro-em4-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-rcm-ahorro-em3-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-rcm-ahorro-em2-pendiente-inicio": Decimal("0"),
        "renta-saldo-negativo-rcm-ahorro-em1-pendiente-inicio": Decimal("0"),
        "renta-base-liquidable-negativa-general-em3-pendiente-inicio": Decimal("0"),
        "renta-base-liquidable-negativa-general-em2-pendiente-inicio": Decimal("0"),
        "renta-retencion-soportada-arrendamiento-actividad": Decimal("0"),
        # Casillas 0245-0247 are computed from the marriage facts in every edition
        # from 2022; an unmarried filer supplies them as neutral zeros.
        "renta-profile-marriage-full-year": Decimal("0"),
        "renta-profile-marriage-month-start": Decimal("0"),
        "renta-profile-marriage-month-end": Decimal("0"),
    }
    # An edition that computes the maternity deducción (casilla 0611) needs its
    # binding; neutral zero for a filer with no descendants.
    declared = {binding.id for binding in snapshot.revision.bindings}
    if set(M100_NO_DESCENDANT_MATERNIDAD_BINDINGS) <= declared:
        binding_values.update(M100_NO_DESCENDANT_MATERNIDAD_BINDINGS)
    # Later editions add the Art. 81.2 guardería increment, the maritime-worker
    # exemption and a births count; this filer has none, so each is neutral where declared.
    binding_values.update(
        {binding_id: value for binding_id, value in _LATER_NEUTRAL_BINDINGS.items() if binding_id in declared}
    )
    boolean_binding_values = {
        binding_id: value for binding_id, value in _LATER_NEUTRAL_BOOLEAN_BINDINGS.items() if binding_id in declared
    }
    relation_values = {
        "renta-modelo-130-pagos-fraccionados": Decimal("0"),
        "renta-modelo-131-pagos-fraccionados": Decimal("0"),
    }
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        date_context={"filing_period": date(year, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=binding_values,
        boolean_binding_values=boolean_binding_values,
        relation_values=relation_values,
        date_binding_values={"renta-profile-taxpayer-birth-date": date(1975, 6, 15)},
    )
    return {_c(k): result.values[_c(k)] for k in ("0505", "0521", "0527", "0528", "0530", "0532", "0545")}


def _snapshot(authority: PinnedAuthorityOperation, year: int) -> RegistrySnapshot:
    return authority.snapshot("100", filing_year=year, period="0A")


@pytest.mark.parametrize("year", _SEPARATE_ESCALA_YEARS)
def test_separate_escala_estatal_assembly_matches_lirpf_tramos(
    registry_authority: PinnedAuthorityOperation, year: int
) -> None:
    """Casilla 0528/0530/0532 implement the art. 64 separate-escala assembly."""
    snapshot = _snapshot(registry_authority, year)
    values = _run(snapshot, year, anualidades=_ANUALIDADES)

    c0505 = values[_c("0505")]
    c0521 = values[_c("0521")]
    c0527 = values[_c("0527")]
    assert c0527 == _ANUALIDADES, f"{year}: 0527 = {c0527!r}; expected {_ANUALIDADES!r}"
    assert c0527 < c0505, f"{year}: régimen requires anualidades ({c0527!r}) < base ({c0505!r})"

    expected_0528 = _escala(c0527, year) + _escala(c0505 - c0527, year)
    expected_0530 = _escala(c0521 + Decimal("1980"), year)
    expected_0532 = max(Decimal("0"), expected_0528 - expected_0530)

    assert abs(values[_c("0528")] - expected_0528) <= _TOLERANCE, (
        f"{year}: 0528 (escala s/ base, separate) = {values[_c('0528')]!r}; "
        f"expected escala({c0527}) + escala({c0505 - c0527}) = {expected_0528!r} per LIRPF art. 64."
    )
    assert abs(values[_c("0530")] - expected_0530) <= _TOLERANCE, (
        f"{year}: 0530 (escala s/ mínimo + 1.980) = {values[_c('0530')]!r}; "
        f"expected escala({c0521 + Decimal('1980')}) = {expected_0530!r} per LIRPF art. 64."
    )
    assert abs(values[_c("0532")] - expected_0532) <= _TOLERANCE, (
        f"{year}: 0532 (cuota base liq. general estatal, floored) = {values[_c('0532')]!r}; "
        f"expected max(0, {expected_0528!r} - {expected_0530!r}) = {expected_0532!r}."
    )


@pytest.mark.parametrize("year", _SEPARATE_ESCALA_YEARS)
def test_separate_escala_ordering_shortcut_below_separate_below_no_benefit(
    registry_authority: PinnedAuthorityOperation, year: int
) -> None:
    """shortcut < separate < no-benefit for the anualidades filer."""
    snapshot = _snapshot(registry_authority, year)
    separate = _run(snapshot, year, anualidades=_ANUALIDADES)
    no_benefit = _run(snapshot, year, anualidades=None)

    c0505 = separate[_c("0505")]
    c0521 = separate[_c("0521")]
    c0527 = separate[_c("0527")]

    cuota_separate = separate[_c("0545")]
    cuota_no_benefit = no_benefit[_c("0545")]
    # Retired subtract-from-base shortcut: escala(0505 - 0527) - escala(0521).
    cuota_shortcut = max(Decimal("0"), _escala(c0505 - c0527, year) - _escala(c0521, year))
    # No-benefit single escala on the full base: escala(0505) - escala(0521).
    cuota_no_benefit_derived = max(Decimal("0"), _escala(c0505, year) - _escala(c0521, year))

    assert abs(cuota_no_benefit - cuota_no_benefit_derived) <= _TOLERANCE, (
        f"{year}: no-benefit cuota {cuota_no_benefit!r} != derived {cuota_no_benefit_derived!r}"
    )
    assert cuota_shortcut < cuota_separate < cuota_no_benefit, (
        f"{year}: ordering shortcut ({cuota_shortcut!r}) < separate ({cuota_separate!r}) "
        f"< no-benefit ({cuota_no_benefit!r}) violated; the separate-escala régimen is "
        f"mis-wired or the benefit is not genuine."
    )


@pytest.mark.parametrize("year", _SEPARATE_ESCALA_YEARS)
def test_regime_off_shared_custody_reduces_to_single_escala(
    registry_authority: PinnedAuthorityOperation, year: int
) -> None:
    """Flag off (custodia compartida) collapses to the ordinary single escala."""
    snapshot = _snapshot(registry_authority, year)
    off = _run(snapshot, year, anualidades=_ANUALIDADES, flag=Decimal("0"))
    no_benefit = _run(snapshot, year, anualidades=None)

    assert off[_c("0505")] == no_benefit[_c("0505")], (
        f"{year}: 0505 must be the full base regardless of the régimen flag"
    )
    assert abs(off[_c("0545")] - no_benefit[_c("0545")]) <= _TOLERANCE, (
        f"{year}: flag-off cuota {off[_c('0545')]!r} must equal the single-escala "
        f"no-benefit cuota {no_benefit[_c('0545')]!r} (LIRPF art. 64 denies the régimen "
        f"to a payer who retains the mínimo por descendientes)."
    )


@pytest.mark.parametrize("year", _SEPARATE_ESCALA_YEARS)
def test_regime_off_when_anualidades_reach_base(registry_authority: PinnedAuthorityOperation, year: int) -> None:
    """Anualidades >= base liquidable general → régimen off (art. 64 condition)."""
    snapshot = _snapshot(registry_authority, year)
    over = _run(snapshot, year, anualidades=_ANUALIDADES_ABOVE_BASE)
    no_benefit = _run(snapshot, year, anualidades=None)

    assert over[_c("0527")] >= over[_c("0505")], (
        f"{year}: scenario requires anualidades ({over[_c('0527')]!r}) >= base ({over[_c('0505')]!r})"
    )
    assert abs(over[_c("0545")] - no_benefit[_c("0545")]) <= _TOLERANCE, (
        f"{year}: anualidades>=base cuota {over[_c('0545')]!r} must equal the single-escala "
        f"no-benefit cuota {no_benefit[_c('0545')]!r} (art. 64 applies only when anualidades "
        f"< base liquidable general)."
    )


@pytest.mark.parametrize("year", _MANUAL_ANUALIDADES_YEARS)
def test_pre_floor_casilla_0527_is_authored_manual_and_selection_projects_backward(
    registry_authority: PinnedAuthorityOperation, year: int
) -> None:
    """2020-2021 declare 0527 (IMPALIM) as a plain manual scalar; selection reads the year from the floor."""
    revision = published_authored_revision("100", year=year)
    casilla = next(c for c in revision.casillas if c.id == _c("0527"))
    assert casilla.input_kind == "manual"
    assert casilla.formula is None
    assert not [formula.id for formula in revision.formulas if formula.target_casilla_id == _c("0527")]

    supported_years = published_supported_filing_years()
    assert supported_years is not None
    assert year < supported_years.floor
    assert_projected_outside_support(
        registry_authority.reading_snapshot("100", filing_year=year, period="0A"),
        TemporalProjectionDirection.BACKWARD,
    )


@pytest.mark.parametrize("revision_id", _ANEXO_C_OVERLAP_REVISIONS)
def test_anexo_c_overlap_revision_casilla_0527_is_manual_and_not_derived_from_pension_fields(
    revision_id: str,
) -> None:
    """Anexo C overlap regression: 0527 must not derive from the Anexo C pension fields.

    In these revisions, casillas 1741/1744/1749/1754/1759 are Anexo C
    aportaciones/contribuciones a sistemas de previsión social fields (a
    contribuyente-reduccion-derecho text flag plus per-exercise pension
    pending-application amounts) — NOT the per-child anualidades por alimentos
    block that only exists from 2022 onward. Casilla 0527 (IMPALIM) is a
    single scalar manual input per the revision's bundled AEAT XSD
    (`maxOccurs="1"`, no repeating child structure). No formula may read the
    Anexo C fields into 0527 (the retired sum formula did). The year lies below
    the filing floor, so the authored declarations are what is inspected.
    """
    revision = published_revision("100", revision_id)
    anexo_c_ids = {_c(value) for value in _ANEXO_C_PENSION_FIELD_IDS}
    assert anexo_c_ids <= {casilla.id for casilla in revision.casillas}

    assert "renta-anualidades-alimentos-hijos-suma" not in {formula.id for formula in revision.formulas}
    assert not [formula.id for formula in revision.formulas if formula.target_casilla_id == _c("0527")]
    anualidades = next(casilla for casilla in revision.casillas if casilla.id == _c("0527"))
    assert anualidades.input_kind == "manual"
    assert anualidades.formula is None
