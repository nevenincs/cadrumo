"""Scenario bodies for test_modelo_100_tarifa_real, called by its authored-source and published-authority tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from test_support.authority_operation import pinned_operation_for_tests

from .....core.aggregation import BindingSourceKind
from .....core.casilla_id import CasillaId, validated_casilla_id
from ..formula_runtime import calculate_registry_snapshot
from ..ids import BindingId, RelationId
from ..schema import RegistrySnapshot
from .authored_editions import authored_revisions_where, manual_editions_printing
from .modelo_100_registry_support import (
    M100_NO_DESCENDANT_MATERNIDAD_BINDINGS,
    M100_NO_LET_PROPERTY_BINDINGS,
    neutral_binding_values,
)

# The Modelo 100 edition these cuotas are computed for: the newest authored one whose
# AEAT Renta manual prints the Cataluna scale rows (base, cuota) the expected cuotas
# below are derived from. A later Cataluna scale prints other cuota figures, so the
# printed rows, not the edition's binding set, select the year.
TARIFF_EXERCISE = max(
    set(manual_editions_printing("renta", "17.707,20 1.938,11", "33.007,20 4.200,18"))
    & {revision.valid_from.year for revision in authored_revisions_where("100", lambda revision: True)}
)


# Every other scalar binding the chosen edition declares, at its neutral value: the
# tariff scenarios exercise no maritime, guarderia or births deduction, and an
# unsupplied binding is a refusal rather than a zero. Relations arrive on their own.
_NEUTRAL_DECIMAL_BINDINGS, _NEUTRAL_BOOLEAN_BINDINGS, _, _ = neutral_binding_values(
    binding
    for revision in authored_revisions_where("100", lambda revision: revision.valid_from.year == TARIFF_EXERCISE)
    for binding in revision.bindings
    if binding.source is not BindingSourceKind.RELATION_PREFILL
)

# -----------------------------------------------------------------------
# Expected values — derived from LIRPF 2024 tables, not engine output.
#
# Base liquidable general: 35,400 EUR (Pere shape per contract spec).
#
# Escala estatal (LIRPF Art. 63, unchanged 2024):
#   0-12,450        @ 9.500% -> 1,182.75
#   12,450-20,200   @ 12.00% -> 930.00   (cumul 2,112.75)
#   20,200-35,200   @ 15.00% -> 2,250.00 (cumul 4,362.75)
#   35,200-35,400   @ 18.50% -> 37.00    (cumul 4,399.75)
#
# Mínimo del contribuyente (LIRPF Art. 57): 5,550 EUR.
# Tarifa on mínimo (escala estatal, same brackets):
#   0-5,550 @ 9.500% = 527.25
#
# Cuota íntegra estatal (LIRPF Art. 62):
#   0545 = 4,399.75 - 527.25 = 3,872.50
#
# Escala autonómica Cataluña 2024 (LIRPF Art. 74, Ley Cataluña 5/2020):
#   0-12,450.00       @ 10.500% -> 1,307.25
#   12,450-17,707.20  @ 12.000% -> 630.86   (cumul 1,938.11)
#   17,707.20-21,000  @ 14.000% -> 460.99   (cumul 2,399.10)
#   21,000-33,007.20  @ 15.000% -> 1,801.08 (cumul 4,200.18)
#   33,007.20-35,400  @ 18.800% -> 449.85   (cumul 4,650.03)
#
# Mínimo del contribuyente (same 5,550 EUR, autonómica):
#   0-5,550 @ 10.500% = 582.75
#
# Cuota íntegra autonómica (LIRPF Art. 73-74):
#   0546 = 4,650.03 - 582.75 = 4,067.28
# -----------------------------------------------------------------------

# contract fix: casilla 0505 is now computed via formula renta-2024-base-liquidable-
# general-sometida-a-gravamen (max(0, 0500 - 0527)).  Tests must supply the leaf
# manual casilla 0003 (trabajo ingresos íntegros) rather than 0505 directly.
# Casilla 0019 ("otros gastos", art. 19.2.f LIRPF) deducts min(2.000, rendimiento
# íntegro) before 0432/0500, so the leaf input must be inflated by 2,000 EUR to
# net the intended 35,400 EUR base liquidable general.
# With 0003=37400 and all reductions zero the chain produces:
#   0019 = min(2000, 37400) = 2000  (otros gastos, art. 19.2.f LIRPF)
#   0500 = 37400 - 2000 = 35400  (base liquidable general)
#   0527 = 0      (no anualidades alimentos)
#   0505 = 35400  (max(0, 35400 - 0))
BASE_LIQUIDABLE_GENERAL = Decimal("35400")

# Input leaf to feed through the computation chain; see formula chain comment above.
# 37,400 nets to 35,400 after the 2,000 EUR "otros gastos" deduction (0019).
TRABAJO_INGRESOS_INTEGROS = Decimal("37400")

EXPECTED_CUOTA_INTEGRA_ESTATAL = Decimal("3872.50")

EXPECTED_CUOTA_INTEGRA_AUTONOMICA = Decimal("4067.28")

EXPECTED_MINIMO_CONTRIBUYENTE = Decimal("5550.00")

TOLERANCE = Decimal("0.01")


TRABAJO_INGRESOS_INTEGROS_CASILLA: CasillaId = validated_casilla_id(
    "0003", surface="test_modelo_100_tarifa_real.casilla"
)

BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA: CasillaId = validated_casilla_id(
    "0505", surface="test_modelo_100_tarifa_real.casilla"
)

MINIMO_CONTRIBUYENTE_ESTATAL_CASILLA: CasillaId = validated_casilla_id(
    "0511", surface="test_modelo_100_tarifa_real.casilla"
)

MINIMO_CONTRIBUYENTE_AUTONOMICA_CASILLA: CasillaId = validated_casilla_id(
    "0512", surface="test_modelo_100_tarifa_real.casilla"
)

MINIMO_DESCENDIENTES_CASILLA: CasillaId = validated_casilla_id("0513", surface="test_modelo_100_tarifa_real.casilla")

MINIMO_ASCENDIENTES_CASILLA: CasillaId = validated_casilla_id("0515", surface="test_modelo_100_tarifa_real.casilla")

ANUALIDADES_TOTAL_CASILLA: CasillaId = validated_casilla_id("0527", surface="test_modelo_100_tarifa_real.casilla")

CUOTA_INTEGRA_ESTATAL_CASILLA: CasillaId = validated_casilla_id("0545", surface="test_modelo_100_tarifa_real.casilla")

CUOTA_INTEGRA_AUTONOMICA_CASILLA: CasillaId = validated_casilla_id(
    "0546", surface="test_modelo_100_tarifa_real.casilla"
)

CUOTA_LIQUIDA_INCREMENTADA_ESTATAL_CASILLA: CasillaId = validated_casilla_id(
    "0585", surface="test_modelo_100_tarifa_real.casilla"
)

CUOTA_LIQUIDA_INCREMENTADA_AUTONOMICA_CASILLA: CasillaId = validated_casilla_id(
    "0586", surface="test_modelo_100_tarifa_real.casilla"
)

CUOTA_LIQUIDA_INCREMENTADA_TOTAL_CASILLA: CasillaId = validated_casilla_id(
    "0587", surface="test_modelo_100_tarifa_real.casilla"
)

RETENCIONES_TRABAJO_CASILLA: CasillaId = validated_casilla_id("0592", surface="test_modelo_100_tarifa_real.casilla")

CUOTA_RESULTANTE_CASILLA: CasillaId = validated_casilla_id("0595", surface="test_modelo_100_tarifa_real.casilla")

TOTAL_PAGOS_A_CUENTA_CASILLA: CasillaId = validated_casilla_id("0609", surface="test_modelo_100_tarifa_real.casilla")

CUOTA_DIFERENCIAL_CASILLA: CasillaId = validated_casilla_id("0610", surface="test_modelo_100_tarifa_real.casilla")

ANUALIDADES_PRIMER_HIJO_CASILLA: CasillaId = validated_casilla_id("1741", surface="test_modelo_100_tarifa_real.casilla")


# -----------------------------------------------------------------------
# contract supplement scenarios — LIRPF Art. 57.2/57.3, Art. 58, Art. 59.
#
# Casilla 0515 (mínimo por ascendientes) remains a manual input casilla —
# operators supply the statutory amount directly, as on the AEAT form.
# Casilla 0511 (mínimo del contribuyente) is computed, including its own
# Art. 57.2/57.3 age-bracket supplement from the taxpayer's real birth date.
# Casilla 0513 (mínimo por descendientes, this module's engine) is likewise
# computed from the active profile's real descendientes facts, via the
# ``renta-profile-minimo-descendientes-estatal`` binding
# (Option A engine) — no fabricated
# manual input on 0513 for an unrelated Art. 57.2 age concept.
#
# Pere age 70 profile (contract-A): base liquidable general 35,400 EUR.
#   Mínimo contribuyente base: 5,550 EUR + edad 65-74 supplement 1,150 EUR
#   (Art. 57.2), both computed by the 0511 formula from a real 1954 birth
#   date (age 70 at 2024 year-end) — 6,700 EUR total.
#
# Escala estatal — tarifa(35400) = 4,399.75 (from contract derivation).
# tarifa_estatal(6700):
#   0-6,700 @ 9.500% = 636.50
#
# Cuota íntegra estatal (0545) = 4,399.75 - 636.50 = 3,763.25 EUR.
#
# Escala autonómica Cataluña 2024 — tarifa_cat(35400) = 4,650.03 (from contract).
# tarifa_cat(6700):
#   0-6,700 @ 10.500% = 703.50
#
# Cuota íntegra autonómica (0546) = 4,650.03 - 703.50 = 3,946.53 EUR.
#
# Two descendants (one under 3) scenario (contract-B):
# base = 35,400 EUR; mínimo contribuyente = 5,550 (computed, no age supplement).
# Mínimo descendientes (Art. 58, computed by this module's engine): first
#   child (elder, no menor-3) 2,400 + second child (younger, menor-3) 2,700
#   + menor-3 supplement 2,800 = 7,900 EUR total -> casilla 0513 = 7,900
#   (registry `renta-2024-minimo-descendientes-menor-tres-anos-2024` = 2,800,
#   not the 3,000 the pre-engine version of this test hand-computed).
# Total mínimo personal y familiar = 5,550 + 7,900 = 13,450 EUR.
# tarifa_estatal(13450):
#   0-12,450 @ 9.500% = 1,182.75
#   12,450-13,450 @ 12.000% = 120.00  (cumul 1,302.75)
#
# Cuota íntegra estatal = 4,399.75 - 1,302.75 = 3,097.00 EUR.
#
# Ascendant over 75 scenario (contract-C):
# base = 35,400 EUR; mínimo contribuyente = 5,550 (computed).
# Mínimo ascendientes (Art. 59): 1,150 (>65) + 1,400 (>75) = 2,550 EUR
#   -> casilla 0515 = 2,550.
# Total mínimo personal y familiar = 5,550 + 2,550 = 8,100 EUR.
# tarifa_estatal(8100):
#   0-8,100 @ 9.500% = 769.50
#
# Cuota íntegra estatal = 4,399.75 - 769.50 = 3,630.25 EUR.
# -----------------------------------------------------------------------

EXPECTED_CUOTA_ESTATAL_PERE_70 = Decimal("3763.25")

EXPECTED_CUOTA_AUTONOMICA_PERE_70 = Decimal("3946.53")

EXPECTED_CUOTA_ESTATAL_2DESCENDANTS_1UNDER3 = Decimal("3097.00")

EXPECTED_CUOTA_ESTATAL_ASCENDANT_OVER75 = Decimal("3630.25")


PERE_AGE_70_BIRTH_DATE_BINDINGS: dict[BindingId, date] = {
    # Seventy at the tariff exercise's year-end, so the over-65 supplement applies.
    "renta-profile-taxpayer-birth-date": date(TARIFF_EXERCISE - 70, 3, 1),
}


def base_binding_values() -> dict[BindingId, Decimal]:
    return {
        **_NEUTRAL_DECIMAL_BINDINGS,
        "renta-profile-has-economic-activity": Decimal("1"),
        "renta-profile-income-family-excluded-capital-mobiliario": Decimal("0"),
        "renta-profile-income-family-excluded-capital-inmobiliario": Decimal("0"),
        **M100_NO_LET_PROPERTY_BINDINGS,
        "renta-profile-income-family-excluded-ganancias-patrimoniales": Decimal("0"),
        "renta-profile-estimacion-directa": Decimal("1"),
        "renta-modelo-100-estimacion-directa-es-normal": Decimal("1"),
        # declaration_type = 1 (individual) → 0461 computed = 0
        "renta-profile-declaration-type": Decimal("1"),
        "renta-profile-family-minor-children-in-unit": Decimal("0"),
        # Art. 81.2 LIRPF guarderia bindings (b7ad3a993): zero in scenarios
        # without childcare deduction (mínimo del contribuyente chain only).
        "renta-profile-incremento-guarderia": Decimal("0"),
        # Art. 58/61 LIRPF mínimo por descendientes aggregate
        # (Option A engine): zero baseline for a
        # childless profile; scenarios that exercise real descendientes
        # override this key directly.
        **M100_NO_DESCENDANT_MATERNIDAD_BINDINGS,
        "renta-profile-minimo-descendientes-estatal": Decimal("0"),
        # Parte autonómica (casilla 0514): every scenario in this file
        # runs a Cataluña-resident profile, which is absent from the wired
        # per-CCAA divergence table, so the autonómico aggregate mirrors the
        # estatal one exactly — zero baseline here for the same reason.
        "renta-profile-minimo-descendientes-autonomico": Decimal("0"),
        # No ascendant rows: the mínimo por ascendientes aggregates and the Madrid count are zero.
        "renta-profile-minimo-ascendientes-estatal": Decimal("0"),
        "renta-profile-minimo-ascendientes-autonomico": Decimal("0"),
        "renta-profile-deduccion-madrid-cuidado-ascendientes-count": Decimal("0"),
        # matrimonio-sobrevenido bindings (81feae7b0): zero = marriage pre-dates filing year.
        "renta-profile-marriage-full-year": Decimal("0"),
        "renta-profile-marriage-month-start": Decimal("0"),
        "renta-profile-marriage-month-end": Decimal("0"),
        # BIN-pendiente fresh-filer baseline: the previous_filing binding
        # for casilla 1388 (LIRPF Art. 48 base liquidable negativa carry)
        # resolves to zero when no prior Modelo 100 filing exists in the
        # test corpus. Test fixtures with no carry exercise this baseline.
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
        # LIRPF art. 64/75 anualidades separate-escala eligibility flag.
        # 1 = the non-custodial payer without the mínimo por
        # descendientes (the form-faithful default). Only read inside the
        # régimen predicate when 0527 > 0 AND 0527 < 0505, so it is inert for
        # every non-anualidades scenario.
        "renta-profile-anualidades-sin-minimo-descendientes": Decimal("1"),
        # Casilla 0598 adds the withholding suffered on urban rental carried on
        # as an economic activity to the rental box 0153; no such activity here.
        "renta-retencion-soportada-arrendamiento-actividad": Decimal("0"),
    }


# The boolean predicates the scenarios do not already answer as 1/0 quantities.
NEUTRAL_BOOLEAN_BINDINGS: dict[BindingId, bool] = {
    binding_id: value
    for binding_id, value in _NEUTRAL_BOOLEAN_BINDINGS.items()
    if binding_id not in base_binding_values()
}


# Art. 57.1.b LIRPF age supplement requires a taxpayer birth_date; supply a
# representative date outside the 65/75 brackets for non-age scenarios.
BIRTH_DATE_BINDINGS: dict[BindingId, date] = {
    "renta-profile-taxpayer-birth-date": date(1975, 6, 15),
}


# RD 439/2007 Art. 110 pagos-fraccionados relations; zero in scenarios that
# do not exercise M130/M131 cross-model integration.
RELATION_VALUES: dict[RelationId, Decimal] = {
    "renta-modelo-130-pagos-fraccionados": Decimal("0"),
    "renta-modelo-131-pagos-fraccionados": Decimal("0"),
}


# -----------------------------------------------------------------------
# contract tests — LIRPF arts. 50, 63, 64, and 75 casilla 0505 formula derivation.
#
# Root cause: casilla 0505 (base liquidable general sometida a gravamen)
# was manual — when not supplied the engine used 0 and cuota silently
# became 0.  The fix adds formula renta-2024-base-liquidable-general-
# sometida-a-gravamen: max(0, [0500] - [0527]).
#
# 0500 = base liquidable general (formula, feeds from rendimiento trabajo).
# 0527 = anualidades alimentos hijos (formula, sum of casillas
#        1741, 1744, 1749, 1754, 1759 — arts. 64/75 LIRPF).
#
# Oracle: LIRPF Art. 63 escala estatal 2024 (unchanged from prior years).
#
# Scenario A: base_liquidable 19,896 EUR, no anualidades.
#   tarifa(19,896):
#     0-12,450 @ 9.500% = 1,182.75
#     12,450-19,896 @ 12.00% = 7,446 * 0.12 = 893.52  (cumul 2,076.27)
#   tarifa(mínimo 5,550 @ 9.500%) = 527.25
#   Cuota íntegra estatal = 2,076.27 - 527.25 = 1,549.02 EUR
#   (LIRPF 2024 Art. 62-63 / AEAT Renta 2024 Manual Part 1)
#
# Scenario B: base_liquidable 19,896 EUR, anualidades judicial 3,000 EUR.
#   0505 = max(0, 19896 - 3000) = 16,896
#   tarifa(16,896):
#     0-12,450 @ 9.500% = 1,182.75
#     12,450-16,896 @ 12.00% = 4,446 * 0.12 = 533.52  (cumul 1,716.27)
#   Retired shortcut cuota = 1,716.27 - 527.25 = 1,189.02 EUR
#
# LIRPF art. 20 (reducción por obtención de rendimientos del trabajo): the work
# income of these scenarios is chosen above the edition's upper phase-out bound
# (19,747.5 EUR of rendimiento neto previo, parameter renta-trabajo-reduccion-art-20),
# so casilla 0023 = 0 and the base is 0003 - 2,000 (art. 19.2.f) with no art. 20
# reduction; a lower income would be reduced and would change every figure below.
# -----------------------------------------------------------------------

# 21,896 nets to 19,896 after the 2,000 EUR "otros gastos" deduction (0019,
# art. 19.2.f LIRPF).
BASE_19896 = Decimal("21896")

ANUALIDADES_3000 = Decimal("3000")

EXPECTED_0505_NO_ANUALIDADES = Decimal("19896.00")

# LIRPF art. 64/75: 0505 is the FULL base liquidable general — the
# anualidades are NOT subtracted from the base. They enter only through the
# separate-escala term inside the régimen branch, so 0505 is unchanged whether
# or not anualidades are declared.
EXPECTED_0505_WITH_ANUALIDADES = Decimal("19896.00")

EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES = Decimal("1549.02")

# Separate-escala cuota (LIRPF art. 63 tramos, 9,5% first bracket):
#   escala(3.000) + escala(16.896) - escala(5.550 + 1.980)
#   = 285,00 + 1.716,27 - 715,35 = 1.285,92 EUR.
# The old 1.189,02 shortcut value (escala(16.896) - escala(5.550)) under-taxed.
EXPECTED_CUOTA_ESTATAL_19896_SEPARATE_ESCALA = Decimal("1285.92")

# The retired shortcut value, retained only as the lower bound in the ordering
# assertion that proves the fix raises the cuota above the defect.
SHORTCUT_CUOTA_ESTATAL_19896 = Decimal("1189.02")


# -----------------------------------------------------------------------
# contract tests — M100 2024 settlement-chain tail (renta-2024-final-settlement).
#
# Root cause: casillas 0587, 0595, 0598, 0609, 0610, 0670 had no formulas
# in the 2024 revision; all stayed at 0 forever.
#
# The fix adds construct renta-2024-final-settlement with 6 formulas:
#   0587 = 0585 + 0586  (cuota liquida incrementada total)
#   0595 = 0587 - 0588 - 0589 - 0590 - 0591  (cuota resultante)
#   0598 = copy(0153)   (retenciones arrendamientos urbanos)
#   0609 = sum(0592..0606)  (total pagos a cuenta, 14 operands)
#   0610 = 0595 - 0609  (cuota diferencial)
#   0670 = 0610 - 0611 + 0612 ... + 0669  (resultado declaracion, 17 ops)
#
# Test strategy: structural identity checks per RD 439/2007 Art. 110.
# We do NOT assert absolute euro values computed from the same chain.
# We verify:
#   - 0587 = 0585 + 0586 (structural identity)
#   - 0609 equals the single retención operand supplied (0592 = single source)
#   - 0610 = 0595 - 0609 (structural identity)
#   - Anti-tautology: cuota diferencial decreases when retención increases
#
# Authority: RD 439/2007 Art. 110, LIRPF Art. 99, AEAT 2024 form BOE.
# -----------------------------------------------------------------------

TRABAJO_BASE_55500 = Decimal("55500")

RETENCION_1824 = Decimal("1824")

RETENCION_3648 = Decimal("3648")  # doubled retención for anti-tautology


def check_m100_minimo_contribuyente_computed_not_zero(tariff_snapshot: RegistrySnapshot) -> None:
    """After contract fix, casilla 0511 must equal the LIRPF Art. 57 base value.

    This is the regression guard for Cluster T: before contract, casilla 0511
    defaulted to 0 (no formula, no binding in 2024 revision). After contract it
    is computed from the parameter ``renta-2024-minimo-contribuyente-base-2024``.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[MINIMO_CONTRIBUYENTE_ESTATAL_CASILLA] == EXPECTED_MINIMO_CONTRIBUYENTE, (
        f"casilla 0511 (mínimo contribuyente estatal) is "
        f"{result.values[MINIMO_CONTRIBUYENTE_ESTATAL_CASILLA]!r}; "
        f"expected {EXPECTED_MINIMO_CONTRIBUYENTE!r} per LIRPF Art. 57. "
        f"If this is 0.00 the Cluster-T regression has re-appeared: "
        f"check {TARIFF_EXERCISE}/formulas/0166-renta-minimo-contribuyente-estatal.toml "
        f"and {TARIFF_EXERCISE}/parameters/0030-renta-2024-minimo-contribuyente-base-2024.toml."
    )
    assert result.values[MINIMO_CONTRIBUYENTE_AUTONOMICA_CASILLA] == EXPECTED_MINIMO_CONTRIBUYENTE, (
        f"casilla 0512 (mínimo contribuyente autonómica) is "
        f"{result.values[MINIMO_CONTRIBUYENTE_AUTONOMICA_CASILLA]!r}; "
        f"expected {EXPECTED_MINIMO_CONTRIBUYENTE!r} per LIRPF Art. 57 / Art. 74."
    )


def check_m100_cuota_integra_estatal_matches_lirpf_tables(tariff_snapshot: RegistrySnapshot) -> None:
    """Cuota íntegra estatal (0545) must equal the LIRPF 2024 table result.

    Expected derivation (LIRPF Art. 62-63, escala estatal 2024):
      tarifa(35400) - tarifa(5550) = 4399.75 - 527.25 = 3,872.50 EUR.

    This was previously over-stated as 3,132.75 EUR (Cluster T: mínimo personal
    = 0, so the mínimo deduction step was silently skipped).
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    cuota_estatal = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota_estatal - EXPECTED_CUOTA_INTEGRA_ESTATAL) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) = {cuota_estatal!r}; "
        f"expected {EXPECTED_CUOTA_INTEGRA_ESTATAL!r} per LIRPF {TARIFF_EXERCISE} tables. "
        f"Cluster T regression: if 0545 = 3132.75 the mínimo personal deduction "
        f"is not being applied (0511/0512 zero)."
    )


def check_m100_cuota_integra_autonomica_cataluna_matches_lirpf_tables(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Cuota íntegra autonómica (0546) must equal the Cataluña 2024 table result.

    Expected derivation (LIRPF Art. 73-74, Ley 5/2020 Cataluña escala 2024):
      tarifa_cat(35400) - tarifa_cat(5550) = 4650.03 - 582.75 = 4,067.28 EUR.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    cuota_autonomica = result.values[CUOTA_INTEGRA_AUTONOMICA_CASILLA]
    assert abs(cuota_autonomica - EXPECTED_CUOTA_INTEGRA_AUTONOMICA) <= TOLERANCE, (
        f"cuota íntegra autonómica (0546) = {cuota_autonomica!r}; "
        f"expected {EXPECTED_CUOTA_INTEGRA_AUTONOMICA!r} per LIRPF {TARIFF_EXERCISE} / Cataluña tables."
    )


def check_m100_cuota_integra_estatal_is_positive(tariff_snapshot: RegistrySnapshot) -> None:
    """Any non-zero base liquidable general must produce positive cuota íntegra.

    This is the weakest possible guard: cuota must be > 0 for a taxpayer
    with a taxable base above the mínimo personal threshold (35,400 > 5,550).
    Cluster T manifested precisely here — the cuota was reported as zero or
    massively understated because the mínimo deduction was 0.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[CUOTA_INTEGRA_ESTATAL_CASILLA] > Decimal("0"), (
        "cuota íntegra estatal (0545) must be positive for base_liquidable > mínimo"
    )
    assert result.values[CUOTA_INTEGRA_AUTONOMICA_CASILLA] > Decimal("0"), (
        "cuota íntegra autonómica (0546) must be positive for base_liquidable > mínimo"
    )


def check_m100_cuota_estatal_pere_age_70_with_age_supplement(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Pere age 70 (LIRPF Art. 57.2 +1,150) produces correct cuota estatal.

    Mínimo contribuyente = 5,550 + 1,150 age supplement, both computed by the
    0511 formula from a real 1954 birth date (age 70 at 2024 year-end) —
    6,700 EUR total. Casilla 0513 (mínimo por descendientes) is left at its
    computed zero: the profile carries no descendientes facts, which is the
    legally correct outcome, not a fabricated Art. 57.2 substitute.
    Expected: tarifa(35400) - tarifa(6700) = 4,399.75 - 636.50 = 3,763.25 EUR.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values={
            **base_binding_values(),
            **M100_NO_DESCENDANT_MATERNIDAD_BINDINGS,
            "renta-profile-minimo-descendientes-estatal": Decimal("0"),
            "renta-profile-minimo-descendientes-autonomico": Decimal("0"),
            # No ascendant rows: the mínimo por ascendientes aggregates and the Madrid count are zero.
            "renta-profile-minimo-ascendientes-estatal": Decimal("0"),
            "renta-profile-minimo-ascendientes-autonomico": Decimal("0"),
            "renta-profile-deduccion-madrid-cuidado-ascendientes-count": Decimal("0"),
        },
        relation_values=RELATION_VALUES,
        date_binding_values=PERE_AGE_70_BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    minimo_contribuyente_estatal = result.values[MINIMO_CONTRIBUYENTE_ESTATAL_CASILLA]
    assert minimo_contribuyente_estatal == Decimal("6700.00"), (
        f"casilla 0511 (mínimo del contribuyente estatal) for a real age-70 birth "
        f"date = {minimo_contribuyente_estatal!r}; expected 6700.00 (5550 base + "
        f"1150 Art. 57.2 edad 65-74 supplement)."
    )
    cuota_estatal = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota_estatal - EXPECTED_CUOTA_ESTATAL_PERE_70) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) with Art. 57.2 age supplement = {cuota_estatal!r}; "
        f"expected {EXPECTED_CUOTA_ESTATAL_PERE_70!r} from LIRPF tables. "
        f"mínimo total = 5550 + 1150 = 6700 EUR."
    )
    cuota_autonomica = result.values[CUOTA_INTEGRA_AUTONOMICA_CASILLA]
    assert abs(cuota_autonomica - EXPECTED_CUOTA_AUTONOMICA_PERE_70) <= TOLERANCE, (
        f"cuota íntegra autonómica (0546) with Art. 57.2 age supplement = {cuota_autonomica!r}; "
        f"expected {EXPECTED_CUOTA_AUTONOMICA_PERE_70!r} from Cataluña {TARIFF_EXERCISE} escala."
    )


def check_m100_cuota_estatal_two_descendants_one_under_three(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Two descendants (one under 3) produce correct cuota estatal via Art. 58.

    Casilla 0513 (mínimo por descendientes, computed by this module's
    Option A engine) is supplied here as its resolved binding value
    (7,900 EUR = 2,400 first-tranche + 2,700 second-tranche + 2,800 menor-3
    supplement, from the real 2024 registry parameters — the application-layer
    :func:`~cadrumo.application.modelo.inject_derived_minimo_descendientes_facts`
    derives this same value from the profile's descendientes facts; this
    low-level formula-runtime test supplies the already-resolved binding
    directly, matching the file's existing binding-supply convention).
    Mínimo personal y familiar = 5,550 + 7,900 = 13,450 EUR.
    Expected cuota estatal: tarifa(35400) - tarifa(13450) = 4,399.75 - 1,302.75
    = 3,097.00 EUR.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values={
            **base_binding_values(),
            **M100_NO_DESCENDANT_MATERNIDAD_BINDINGS,
            "renta-profile-minimo-descendientes-estatal": Decimal("7900"),
            "renta-profile-minimo-descendientes-autonomico": Decimal("7900"),
            # No ascendant rows: the mínimo por ascendientes aggregates and the Madrid count are zero.
            "renta-profile-minimo-ascendientes-estatal": Decimal("0"),
            "renta-profile-minimo-ascendientes-autonomico": Decimal("0"),
            "renta-profile-deduccion-madrid-cuidado-ascendientes-count": Decimal("0"),
        },
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    minimo_descendientes_estatal = result.values[MINIMO_DESCENDIENTES_CASILLA]
    assert minimo_descendientes_estatal == Decimal("7900.00"), (
        f"casilla 0513 (mínimo por descendientes estatal) = {minimo_descendientes_estatal!r}; "
        f"expected 7900.00 (2400 + 2700 + 2800 menor-3, per the real {TARIFF_EXERCISE} registry params)."
    )
    cuota_estatal = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota_estatal - EXPECTED_CUOTA_ESTATAL_2DESCENDANTS_1UNDER3) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) with Art. 58 descendants = {cuota_estatal!r}; "
        f"expected {EXPECTED_CUOTA_ESTATAL_2DESCENDANTS_1UNDER3!r}. "
        f"mínimo total = 5550 + 7900 = 13450 EUR."
    )


def check_m100_cuota_estatal_ascendant_over_75(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Ascendant over 75 produces correct cuota estatal via Art. 59.

    Mínimo ascendientes = 1,150 + 1,400 = 2,550 EUR (Art. 59).
    Mínimo personal y familiar = 5,550 + 2,550 = 8,100 EUR.
    Expected cuota estatal: tarifa(35400) - tarifa(8100) = 4,399.75 - 769.50
    = 3,630.25 EUR.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_INGRESOS_INTEGROS},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values={
            **base_binding_values(),
            # Casilla 0515 is computed from the profile aggregate binding: Art. 59, 1150 + 1400 for one ascendant
            # over 75. The autonomic aggregate mirrors it; this scenario asserts the estatal cuota only.
            "renta-profile-minimo-ascendientes-estatal": Decimal("2550"),
            "renta-profile-minimo-ascendientes-autonomico": Decimal("2550"),
        },
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    minimo_ascendientes = result.values[MINIMO_ASCENDIENTES_CASILLA]
    assert minimo_ascendientes == Decimal("2550"), (
        f"casilla 0515 (mínimo por ascendientes estatal) = {minimo_ascendientes!r}; expected 2550 (Art. 59: 1150 + 1400)."
    )
    cuota_estatal = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota_estatal - EXPECTED_CUOTA_ESTATAL_ASCENDANT_OVER75) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) with Art. 59 ascendant >75 = {cuota_estatal!r}; "
        f"expected {EXPECTED_CUOTA_ESTATAL_ASCENDANT_OVER75!r}. "
        f"mínimo total = 5550 + 2550 = 8100 EUR."
    )


def check_0505_computed_from_0500_no_anualidades(tariff_snapshot: RegistrySnapshot) -> None:
    """Casilla 0505 is computed as max(0, 0500) when no anualidades are present.

    contract regression guard: before the fix, 0505 was manual and silently stayed
    0, making cuota íntegra 0.  After the fix, 0505 = 0500 = base liquidable
    = 19,896 EUR and cuota is non-zero per LIRPF 2024 Art. 62-63 tables.
    The work income (21,896) exceeds the art. 20 phase-out bound, so 0023 = 0.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA] == EXPECTED_0505_NO_ANUALIDADES, (
        f"casilla 0505 = {result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA]!r}; "
        f"expected {EXPECTED_0505_NO_ANUALIDADES!r}. "
        f"If 0505 = 0 the formula regression has re-appeared: "
        f"check 2024/formulas/0168-renta-base-liquidable-general-sometida-a-gravamen.toml."
    )
    cuota = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota - EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) = {cuota!r}; "
        f"expected {EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES!r} per LIRPF 2024 Art. 62-63. "
        f"tarifa(19896) - tarifa(5550) = 2076.27 - 527.25 = 1549.02 EUR."
    )


def check_anualidades_alimentos_separate_escala(tariff_snapshot: RegistrySnapshot) -> None:
    """Anualidades por alimentos hijos get the LIRPF art. 64/75 separate escala.

    With base liquidable 19,896 EUR and judicial anualidades 3,000 EUR (payer
    without the mínimo por descendientes for those children):
      0527 = 3,000 (computed from casilla 1741, first child)
      0505 = max(0, 19,896) = 19,896 EUR  (FULL base; anualidades NOT subtracted)
      escala applied separately:
        cuota íntegra estatal = [escala(3,000) + escala(16,896)] - escala(5,550 + 1,980)
                              = [285.00 + 1,716.27] - 715.35 = 1,285.92 EUR
    Oracle: LIRPF 2024 Art. 63 escala estatal tramos (9,5% first bracket).
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896,
            ANUALIDADES_PRIMER_HIJO_CASILLA: ANUALIDADES_3000,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[ANUALIDADES_TOTAL_CASILLA] == ANUALIDADES_3000, (
        f"casilla 0527 (anualidades total) = {result.values[ANUALIDADES_TOTAL_CASILLA]!r}; expected 3000.00"
    )
    assert result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA] == EXPECTED_0505_WITH_ANUALIDADES, (
        f"casilla 0505 = {result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA]!r}; "
        f"expected {EXPECTED_0505_WITH_ANUALIDADES!r} — the FULL base liquidable general. "
        f"Per LIRPF art. 64/75 the anualidades are NOT subtracted from 0505; they enter "
        f"only through the separate-escala term."
    )
    cuota = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota - EXPECTED_CUOTA_ESTATAL_19896_SEPARATE_ESCALA) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) = {cuota!r}; "
        f"expected {EXPECTED_CUOTA_ESTATAL_19896_SEPARATE_ESCALA!r} per LIRPF 2024 Art. 64. "
        f"[escala(3000) + escala(16896)] - escala(7530) = [285 + 1716.27] - 715.35 = 1285.92 EUR."
    )


def check_anti_tautology_anualidades_changes_cuota(tariff_snapshot: RegistrySnapshot) -> None:
    """Anti-tautology + ordering: the separate escala sits strictly between the
    retired shortcut and the no-benefit single escala.

    Three cuota íntegra estatal values pinned to real LIRPF 2024 art. 63 tramos:
      - no benefit (single escala on full base):  1549.02 EUR
      - separate escala (the correct value):      1285.92 EUR
      - retired shortcut (the under-declaration): 1189.02 EUR
    Ordering shortcut < separate < no-benefit is a property (not a recomputation
    of the formula under test): the fix RAISES the cuota above the defect while
    keeping the benefit genuine (below the no-benefit single escala). If the
    separate-escala régimen were not wired, the with-anualidades cuota would
    collapse to either the shortcut or the no-benefit value.
    """
    result_no_anualidades = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )
    result_with_anualidades = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896,
            ANUALIDADES_PRIMER_HIJO_CASILLA: ANUALIDADES_3000,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    cuota_no = result_no_anualidades.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    cuota_with = result_with_anualidades.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert cuota_with < cuota_no, (
        f"cuota with anualidades ({cuota_with!r}) must be below the no-benefit single escala "
        f"({cuota_no!r}); the separate-escala benefit is genuine."
    )
    assert cuota_with > SHORTCUT_CUOTA_ESTATAL_19896, (
        f"cuota with anualidades ({cuota_with!r}) must be ABOVE the retired shortcut "
        f"({SHORTCUT_CUOTA_ESTATAL_19896!r}); the fix closes the under-declaration. If "
        f"cuota_with equals the shortcut, the separate-escala régimen is not wired."
    )
    assert abs(cuota_with - EXPECTED_CUOTA_ESTATAL_19896_SEPARATE_ESCALA) <= TOLERANCE, (
        f"cuota with anualidades = {cuota_with!r}; expected the separate-escala value "
        f"{EXPECTED_CUOTA_ESTATAL_19896_SEPARATE_ESCALA!r} (LIRPF art. 64 tramos)."
    )


def check_anualidades_regime_off_shared_custody_reduces_to_single_escala(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Flag off (shared custody) → régimen off → ordinary single escala on full base.

    LIRPF art. 64 denies the separate escala to a payer who retains the mínimo
    por descendientes (custodia compartida splits it 50/50). With the eligibility
    flag = 0 the régimen predicate collapses and the cuota is the ordinary single
    escala on the full base — identical to the no-anualidades value (1549.02 EUR),
    since 0505 carries no anualidades subtraction.
    """
    bindings = base_binding_values()
    bindings["renta-profile-anualidades-sin-minimo-descendientes"] = Decimal("0")
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896,
            ANUALIDADES_PRIMER_HIJO_CASILLA: ANUALIDADES_3000,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=bindings,
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA] == EXPECTED_0505_NO_ANUALIDADES
    cuota = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota - EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) with shared-custody flag off = {cuota!r}; "
        f"expected the single-escala value {EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES!r}."
    )


def check_anualidades_regime_off_when_anualidades_exceed_base(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Régimen off when anualidades >= base liquidable general.

    LIRPF art. 64 applies only "cuando el importe de aquellas sea inferior a la
    base liquidable general". With anualidades (22,000) above the base (19,896)
    the régimen predicate's less_than(0527, 0505) fails and the cuota reduces to
    the ordinary single escala on the full base.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: BASE_19896,
            ANUALIDADES_PRIMER_HIJO_CASILLA: Decimal("22000"),
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    assert result.values[BASE_LIQUIDABLE_GENERAL_GRAVAMEN_CASILLA] == EXPECTED_0505_NO_ANUALIDADES
    cuota = result.values[CUOTA_INTEGRA_ESTATAL_CASILLA]
    assert abs(cuota - EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES) <= TOLERANCE, (
        f"cuota íntegra estatal (0545) with anualidades >= base = {cuota!r}; "
        f"expected the single-escala value {EXPECTED_CUOTA_ESTATAL_19896_NO_ANUALIDADES!r}."
    )


def check_0587_equals_sum_of_liquida_incrementada(tariff_snapshot: RegistrySnapshot) -> None:
    """Casilla 0587 must equal 0585 + 0586 per renta-cuota-liquida-incrementada-total.

    contract regression guard: before the fix, 0587 had no formula and stayed 0
    even when 0585 and 0586 were computed and positive. After the fix, 0587 is
    computed and equals the sum of both cuota liquida incrementada values.
    Authority: LIRPF Art. 50, AEAT forma BOE 2024.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_BASE_55500},
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    c0585 = result.values[CUOTA_LIQUIDA_INCREMENTADA_ESTATAL_CASILLA]
    c0586 = result.values[CUOTA_LIQUIDA_INCREMENTADA_AUTONOMICA_CASILLA]
    c0587 = result.values[CUOTA_LIQUIDA_INCREMENTADA_TOTAL_CASILLA]

    assert c0587 > Decimal("0"), (
        f"casilla 0587 = {c0587!r}; must be positive (formula regression: was silently 0 before fix). "
        f"Check 2024/formulas/0169-renta-cuota-liquida-incrementada-total.toml."
    )
    assert abs(c0587 - (c0585 + c0586)) <= TOLERANCE, (
        f"0587 ({c0587!r}) must equal 0585 ({c0585!r}) + 0586 ({c0586!r}). "
        f"Structural identity failure in renta-cuota-liquida-incrementada-total."
    )


def check_0609_equals_retencion_trabajo_operand(tariff_snapshot: RegistrySnapshot) -> None:
    """Casilla 0609 must equal the supplied retenciones trabajo (0592) per RD 439/2007 Art. 110.

    With only casilla 0592 (retenciones trabajo) supplied and all other 0609
    operands zero, 0609 must exactly equal the supplied amount. This confirms
    the 14-operand sum in renta-total-pagos-a-cuenta is wired correctly.
    Authority: RD 439/2007 Art. 109-110, LIRPF Art. 99.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_BASE_55500,
            RETENCIONES_TRABAJO_CASILLA: RETENCION_1824,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    c0609 = result.values[TOTAL_PAGOS_A_CUENTA_CASILLA]
    assert c0609 == RETENCION_1824, (
        f"casilla 0609 (total pagos a cuenta) = {c0609!r}; "
        f"expected {RETENCION_1824!r} (sole 0592 operand). "
        f"formula regression: before fix, 0609 had no formula and stayed 0. "
        f"Check 2024/formulas/0172-renta-total-pagos-a-cuenta.toml."
    )


def check_0610_equals_0595_minus_0609(tariff_snapshot: RegistrySnapshot) -> None:
    """Casilla 0610 must equal 0595 - 0609 per renta-cuota-diferencial.

    Structural identity: cuota diferencial = cuota resultante - total pagos a cuenta.
    This holds for any non-zero retención supplied via 0592.
    Authority: LIRPF Art. 79, AEAT 2024 form BOE.
    """
    result = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_BASE_55500,
            RETENCIONES_TRABAJO_CASILLA: RETENCION_1824,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    c0595 = result.values[CUOTA_RESULTANTE_CASILLA]
    c0609 = result.values[TOTAL_PAGOS_A_CUENTA_CASILLA]
    c0610 = result.values[CUOTA_DIFERENCIAL_CASILLA]

    assert abs(c0610 - (c0595 - c0609)) <= TOLERANCE, (
        f"0610 ({c0610!r}) must equal 0595 ({c0595!r}) - 0609 ({c0609!r}). "
        f"Structural identity failure in renta-cuota-diferencial."
    )
    assert c0610 < c0595, f"0610 ({c0610!r}) must be less than 0595 ({c0595!r}) when retenciones > 0."


def check_anti_tautology_higher_retencion_reduces_cuota_diferencial(
    tariff_snapshot: RegistrySnapshot,
) -> None:
    """Anti-tautology: doubling retenciones must halve the remaining cuota diferencial gap.

    If 0609 -> 0610 subtraction is not wired, both scenarios yield the same
    0610 regardless of 0592. This test catches a wiring break in the 14-operand
    sum or the 0610 formula.
    Authority: RD 439/2007 Art. 110.
    """
    result_low = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_BASE_55500,
            RETENCIONES_TRABAJO_CASILLA: RETENCION_1824,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )
    result_high = calculate_registry_snapshot(
        tariff_snapshot,
        operation=pinned_operation_for_tests(),
        inputs={
            TRABAJO_INGRESOS_INTEGROS_CASILLA: TRABAJO_BASE_55500,
            RETENCIONES_TRABAJO_CASILLA: RETENCION_3648,
        },
        date_context={"filing_period": date(TARIFF_EXERCISE, 12, 31)},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "cataluna"},
        binding_values=base_binding_values(),
        relation_values=RELATION_VALUES,
        date_binding_values=BIRTH_DATE_BINDINGS,
        boolean_binding_values=NEUTRAL_BOOLEAN_BINDINGS,
    )

    c0610_low = result_low.values[CUOTA_DIFERENCIAL_CASILLA]
    c0610_high = result_high.values[CUOTA_DIFERENCIAL_CASILLA]
    assert c0610_high < c0610_low, (
        f"0610 with doubled retenciones ({c0610_high!r}) must be less than with "
        f"half retenciones ({c0610_low!r}). "
        f"If equal, the 0609 -> 0610 subtraction is not wired."
    )
    # The delta in 0610 must equal the delta in 0609 (doubled retenciones)
    expected_delta = RETENCION_3648 - RETENCION_1824
    actual_delta = c0610_low - c0610_high
    assert abs(actual_delta - expected_delta) <= TOLERANCE, (
        f"0610 delta = {actual_delta!r}; expected {expected_delta!r} "
        f"(doubled retenciones delta = {expected_delta!r} EUR)."
    )
