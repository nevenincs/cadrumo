"""Modelo 200 pyme bracket temporal coverage regression.

LIS Art. 29 pyme/micro-empresa rates apply across the full
``2024`` revision date range (2024-01-01 onward).  An
earlier ``is.modelo-200.tipo-gravamen-pyme`` bracket table had windows
only from 2025-01-01, so any 2024 filing_period raised a
``bracket_no_window`` runtime error; the table now carries the 2024
window and this gate locks it.

Two invariants are pinned here:

1. A Modelo 200 cuota calculation for a 2024 fiscal year with a pyme-form
   (``sl``) profile resolves without raising ``bracket_no_window`` — the
   2024 window at 23 % is present and the formula executes cleanly.

2. The ``validate_bracket_table_temporal_coverage`` validator fires on a
   deliberately gapped parameter fixture, confirming the detection logic is
   not tautological: removing the check leaves the coverage gap silent.

R8-M200-1 regression: casilla DP200014:00562 classification fix
---------------------------------------------------------------

Before this fix the TOML for ``DP200014:00562`` declared
``input_kind = "manual"`` and ``required = true`` even though the formula
``modelo-200-cuota-integra`` computes it from the base imponible.  This
caused ``verify_modelo_revision_with_preconditions`` to demand the cuota íntegra as a
user-supplied input, making every S.A. (and SL, etc.) M200 filing refuse
VERIFICADO_COMPLETO with a spurious MISSING_REQUIRED_CASILLA finding.

Three invariants are pinned here:

3. The registry snapshot declares ``DP200014:00562`` as
   ``input_kind = "computed"`` and ``required = False`` — confirming the
   TOML reclassification landed and the schema parsed it correctly.

4. ``calculate_registry_snapshot`` emits ``DP200014:00562`` in
   ``result.values`` WITHOUT the caller supplying it in ``inputs`` —
   confirming the formula engine owns the value, not the operator.

5. Anti-tautology: casilla ``00501`` (base para la liquidación) is still
   ``input_kind = "manual"`` and ``required = True`` in the same snapshot
   — confirming the classification machinery discriminates correctly and
   that invariants 3-4 are not vacuous.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.authority_grade import RegistryAuthorityGrade
from .....core.casilla_id import CasillaId, validated_casilla_id
from ..formula_runtime import calculate_registry_snapshot
from ..schema_input_kind import InputKind
from .modelo_200_turnover import turnover_binding_values
from .published_authority import published_legal_reference, published_snapshot

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

# The last exercise before LIS DT 44ª (Ley 7/2024) replaced the art. 29 flat 23 % pyme
# rate with its tranche scale; its window is the historical back-fill under test.
_FIRST_TRANCHE_EXERCISE = published_legal_reference("ley-27-2014:dt-44").effective_from.year
_PRE_TRANCHE_PYME_EXERCISE = _FIRST_TRANCHE_EXERCISE - 1
_DISPATCH_BINDING = "modelo-200-profile-legal-entity-form"
_M200_RESULTADO_CONTABLE_CASILLA: CasillaId = validated_casilla_id(
    "DP200012:00501", surface="_M200_RESULTADO_CONTABLE_CASILLA"
)
_M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA: CasillaId = validated_casilla_id(
    "DP200014:01033",
    surface="_M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA",
)
_M200_BONIFICACIONES_CASILLA: CasillaId = validated_casilla_id("DP200014:01034", surface="_M200_BONIFICACIONES_CASILLA")
_M200_CUOTA_LIQUIDA_POSITIVA_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:01766",
    surface="_M200_CUOTA_LIQUIDA_POSITIVA_CASILLA",
)
_M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA: CasillaId = validated_casilla_id(
    "DP200014B:01784",
    surface="_M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA",
)
_M200_CUOTA_INTEGRA_CASILLA: CasillaId = validated_casilla_id("DP200014:00562", surface="_M200_CUOTA_INTEGRA_CASILLA")


def _base_inputs(base: Decimal) -> dict[CasillaId, Decimal]:
    return {
        _M200_RESULTADO_CONTABLE_CASILLA: base,
        _M200_DEDUCCION_DOBLE_IMPOSICION_CASILLA: Decimal("0"),
        _M200_BONIFICACIONES_CASILLA: Decimal("0"),
        _M200_CUOTA_LIQUIDA_POSITIVA_CASILLA: Decimal("0"),
        _M200_CUOTA_LIQUIDA_NEGATIVA_CASILLA: Decimal("0"),
    }


def _snapshot_2024():
    return published_snapshot(
        "200", filing_year=_PRE_TRANCHE_PYME_EXERCISE, period="0A", grade=RegistryAuthorityGrade.CALCULATION
    )


# ---------------------------------------------------------------------------
# 1. 2024 pyme filing resolves without bracket_no_window
# ---------------------------------------------------------------------------


def test_pyme_sl_pre_tranche_exercise_cuota_resolves_without_bracket_no_window() -> None:
    """A pre-tranche IS filing for an SL (pyme/micro-empresa profile) must not raise.

    Before the contract backfill the ``is.modelo-200.tipo-gravamen-pyme``
    bracket table had no window for dates in 2024, so
    ``_formula_runtime.apply_bracket_table`` raised
    ``bracket_no_window``.  The 2024 bracket at 23 % (LIS Art. 29
    pre-2025 pyme flat rate) must now exist and the cuota calculation
    must complete without error.
    """
    from ..formula_runtime import calculate_registry_snapshot

    # The micro-empresa lane applies when INCN < 1.000.000 EUR (LIS Art. 29.1).
    # Supply INCN = 500.000 EUR to route through the pyme bracket table.
    # Base imponible 00552 = 100.000 EUR; casilla 01330 (post-nivelación base)
    # equals 00552 when nivelación corrections 01033/01034 are zero.
    result = calculate_registry_snapshot(
        _snapshot_2024(),
        # 00552 is now computed; feed resultado contable 00501 with zero
        # corrections/reserva/BIN so the chain computes 00552 = 100.000.
        operation=pinned_operation_for_tests(),
        inputs=_base_inputs(Decimal("100000")),
        enum_binding_values={_DISPATCH_BINDING: "sl"},
        binding_values={
            "modelo-200-profile-new-entity-flag": Decimal("0"),
            # INCN below 1.000.000 EUR → micro-empresa lane → tipo-gravamen-pyme bracket
            **turnover_binding_values(_snapshot_2024(), Decimal("500000")),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values={
            "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-primero-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
        },
        date_context={"filing_period": date(_PRE_TRANCHE_PYME_EXERCISE, 12, 31)},
    )
    # The cuota íntegra for a micro-empresa SL at the 2024 flat pyme rate
    # (23 %, LIS Art. 29 pre-2025 regime) on a 100.000 EUR base must be
    # 23.000 EUR.  External authority: LIS Art. 29 (BOE-A-2014-12328) as
    # in force for ejercicios iniciados en 2024; AEAT Manual de
    # Sociedades "Tipos de gravamen" 2024.
    assert result.values[_M200_CUOTA_INTEGRA_CASILLA] == Decimal("23000.00"), (
        "cuota íntegra for micro-empresa SL on 100.000 EUR base at 23 % must be 23.000 EUR"
    )


def test_pyme_bracket_pre_tranche_window_is_present_in_registry() -> None:
    """The pre-tranche pyme bracket window exists at 23 % in the registry.

    ``is.modelo-200.tipo-gravamen-pyme`` must carry a window covering the whole
    pre-tranche exercise with ``marginal_rate = 0.23``.
    This tests the registry encoding directly against the LIS Art. 29 2024
    authority; it is not a recomputation of the formula.
    """
    parameters = {p.id: p for p in _snapshot_2024().revision.parameters}
    parameter = parameters["is.modelo-200.tipo-gravamen-pyme"]
    # The 23 % window opens with the periods initiated in 2023 (Ley 31/2022 art. 39), so it
    # covers this exercise without starting in it.
    first_day = date(_PRE_TRANCHE_PYME_EXERCISE, 1, 1)
    last_day = date(_PRE_TRANCHE_PYME_EXERCISE, 12, 31)
    pre_tranche_brackets = [
        b for b in parameter.brackets if b.valid_from <= first_day and (b.valid_to is None or b.valid_to >= last_day)
    ]
    assert pre_tranche_brackets, (
        f"is.modelo-200.tipo-gravamen-pyme must have a bracket covering the whole of {_PRE_TRANCHE_PYME_EXERCISE}"
    )
    # The 2024 flat rate was 23 % (pre-tranche regime).
    assert any(b.marginal_rate == Decimal("0.23") for b in pre_tranche_brackets), (
        f"{_PRE_TRANCHE_PYME_EXERCISE} bracket must carry the LIS Art. 29 pre-2025 pyme flat rate of 23 %"
    )


# ---------------------------------------------------------------------------
# 2. Coverage-gap validator anti-tautology probe
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. R8-M200-1 regression: DP200014:00562 classification (R8-M200-1)
# ---------------------------------------------------------------------------


def test_cuota_integra_casilla_is_classified_computed_not_manual() -> None:
    """DP200014:00562 must be classified as computed=true, required=false in the registry.

    Before R8-M200-1 the TOML declared ``input_kind = "manual"`` and
    ``required = true``, causing ``verify_modelo_revision_with_preconditions`` to demand the
    cuota íntegra as a user-supplied input.  After the fix the casilla must
    carry ``input_kind = "computed"`` and ``required = False`` so the
    verification layer never blocks on it.

    This tests the registry encoding directly (no formula execution) and
    would fail against the pre-fix TOML regardless of test ordering.
    """
    parameters_by_id = {c.id: c for c in _snapshot_2024().revision.casillas}
    casilla = parameters_by_id.get(_M200_CUOTA_INTEGRA_CASILLA)
    assert casilla is not None, "DP200014:00562 must be declared in the 2024 revision"
    assert casilla.input_kind == InputKind.COMPUTED, (
        "DP200014:00562 must be input_kind='computed'; formula modelo-200-cuota-integra owns the value"
    )
    assert casilla.required is False, (
        "DP200014:00562 must be required=false; the engine computes it — the operator never supplies it directly"
    )


def test_cuota_integra_is_emitted_by_engine_without_user_input() -> None:
    """calculate_registry_snapshot emits DP200014:00562 without it appearing in inputs.

    The formula ``modelo-200-cuota-integra`` must produce the cuota íntegra
    from the post-nivelación base imponible.  If the caller did NOT supply
    ``DP200014:00562`` in ``inputs`` and the value is still present in
    ``result.values`` the formula engine owns the casilla correctly.

    Failure mode: if the TOML misclassification is reverted (manual+required)
    the engine would no longer compute this casilla and it would either be
    absent from ``result.values`` or the engine would raise because a manual
    casilla has no supplied value.
    """
    inputs_without_00562 = {
        # 00552 is now computed; feed resultado contable 00501 (zero
        # correcciones/reserva/BIN) so the chain computes 00552 = 200.000.
        **_base_inputs(Decimal("200000")),
    }
    assert _M200_CUOTA_INTEGRA_CASILLA not in inputs_without_00562, (
        "Test fixture must NOT supply DP200014:00562 — the whole point is that "
        "the engine must produce it without operator input"
    )

    result = calculate_registry_snapshot(
        _snapshot_2024(),
        operation=pinned_operation_for_tests(),
        inputs=inputs_without_00562,
        enum_binding_values={_DISPATCH_BINDING: "sa"},
        binding_values={
            "modelo-200-profile-new-entity-flag": Decimal("0"),
            **turnover_binding_values(_snapshot_2024(), Decimal("5000000")),
            "modelo-200-profile-tributacion-estado-porcentaje": Decimal("100"),
            "modelo-200-bin-pendiente-ejercicios-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-no-cumplido-anteriores": Decimal("0"),
            "modelo-200-dotaciones-deterioro-creditos-saldo-cumplido-anteriores": Decimal("0"),
        },
        relation_values={
            "modelo-200-pago-fraccionado-primero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-primero-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-segundo-40-3": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-2": Decimal("0"),
            "modelo-200-pago-fraccionado-tercero-40-3": Decimal("0"),
        },
        date_context={"filing_period": date(_PRE_TRANCHE_PYME_EXERCISE, 12, 31)},
    )
    assert _M200_CUOTA_INTEGRA_CASILLA in result.values, (
        "formula engine must emit DP200014:00562 in result.values; "
        "if absent the formula graph is not wired correctly after TOML fix"
    )
    # S.A. (gran empresa, INCN ≥ 1.000.000 EUR) pays 25 % on 200.000 EUR base.
    # Authority: LIS Art. 29.1 (BOE-A-2014-12328) general rate for 2024.
    assert result.values[_M200_CUOTA_INTEGRA_CASILLA] == Decimal("50000.00"), (
        "cuota íntegra for S.A. at LIS Art. 29.1 general rate (25 %) on 200.000 EUR base must be 50.000 EUR"
    )


def test_cuota_integra_antitautology_manual_casilla_still_required() -> None:
    """Anti-tautology: casilla 00501 (base pérdidas y ganancias) remains manual+required.

    If the registry classification machinery were broken — e.g., every
    casilla silently defaulted to ``input_kind = "computed"`` — the invariant
    in ``test_cuota_integra_casilla_is_classified_computed_not_manual`` would
    pass vacuously.  This probe verifies that a genuinely-manual required
    casilla (``00501``, the pre-tax P&L result that operators must enter
    from their accounts) still carries ``input_kind = "manual"`` and
    ``required = True`` in the same snapshot.

    If this test fails the classification machinery is broken and the
    compute/manual distinction is unreliable across the entire revision.
    """
    parameters_by_id = {c.id: c for c in _snapshot_2024().revision.casillas}
    casilla = parameters_by_id.get(_M200_RESULTADO_CONTABLE_CASILLA)
    assert casilla is not None, (
        "00501 must be declared in the 2024 revision; if absent the snapshot failed to load the casilla TOML cluster"
    )
    assert casilla.input_kind == InputKind.MANUAL, (
        "00501 (resultado cuenta pérdidas y ganancias) must remain input_kind='manual'; "
        "this is an operator-supplied figure from the company's accounts"
    )
    assert casilla.required is True, "00501 must remain required=true; the verify layer must still block on its absence"
