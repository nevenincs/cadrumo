"""AEAT Manual practico IVA oracle proof for prorrata-general regularizacion.

Ground truth: bundled AEAT Manual practico IVA 2025, Capitulo 5, prorrata
general worked example, `corpus/manuals/iva/2025/source.pdf#Pag.137-138`,
declared in `corpus/manual_oracles/modelo-303-2025-prorrata-general-regularizacion.json`.

The test seeds the manual's raw inputs, not values _produced by the formula under
test: prior-year operations 32.000/12.000 produce the manual's provisional 73%;
current-year operations 25.000/20.000 produce the manual's definitive 56%; first
three quarters carry 400/420/460 EUR supported IVA, each deducted at 73%, and the
fourth quarter carries 160 EUR deducted directly at the definitive 56%. The
expected values asserted below are the manual's own stated figures: 934,40;
716,80; 217,60; 89,60; -128,00; and the bundled casilla figure.

Only the definitive percentage is read from the payload's
`expected_by_casilla_id`, because that map is reserved for casillas the registry
engine computes and a verification expectation reconciles. The annual volumes
are the scenario's GIVENS (input_kind=manual) and the casilla-44 regularizacion
is produced by the domain regularisation over the earlier quarters rather than
by a registry formula, so all three ride here as named constants quoting the manual
directly - the same shape the other seven manual figures in this module already
use.

See Also:
    :func:`~domain.iva.prorrata.compute_regularizacion_prorrata_particionada`
        Domain regularisation whose casilla-44 amount is pinned to the manual oracle.
    :func:`~domain.iva.compute_prorrata_general`
        Domain percentage compute used to reproduce the manual's prior-year
        provisional percentage from raw operation volumes.
    :func:`~domain.calculations.registry.calculate_registry_snapshot`
        Registry execution path used to derive the current-year definitive
        percentage from Modelo 303 annual volume casillas.
    :class:`~domain.iva.RegularizacionProrrataDireccion`
        Direction type asserted so the oracle distinguishes ingreso from
        deduccion complementaria.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.core.aggregation import BindingSourceKind
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.money.rounding import round_to_cents
from cadrumo.domain.calculations.registry.authority import ValidatedRegistryAuthority
from cadrumo.domain.calculations.registry.binding_targets import casillas_by_binding
from cadrumo.domain.calculations.registry.bindings import resolve_available_bound_inputs_by_casilla_id
from cadrumo.domain.calculations.registry.formula_runtime import calculate_registry_snapshot
from cadrumo.domain.calculations.registry.prorrata_regularizacion_bindings import (
    ProrrataRegularizacionOutput,
    ProrrataRegularizacionProvider,
)
from cadrumo.domain.iva.prorrata import (
    ProrrataInputs,
    ProrrataKind,
    RegularizacionProrrataDireccion,
    RegularizacionProrrataParticion,
    compute_prorrata_general,
    compute_regularizacion_prorrata_particionada,
)

from ..compiler.authority import compiled_bundled_authority
from ..parity.external_grounding import ManualWorkedExamplePayload
from .manual_oracle_support import (
    oracle_declared_figures,
    read_manual_worked_example,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("governed_fact_scope")]

_ORACLE_PAYLOAD_NAME = "modelo-303-2025-prorrata-general-regularizacion.json"
_PORCENTAJE_ID: CasillaId = validated_casilla_id("iva.prorrata-porcentaje", surface="test casilla id")
_VOLUMEN_TOTAL_ID: CasillaId = validated_casilla_id("iva.prorrata-volumen-total", surface="test casilla id")
_VOLUMEN_CON_DERECHO_ID: CasillaId = validated_casilla_id(
    "iva.prorrata-volumen-con-derecho",
    surface="test casilla id",
)
_CASILLA_44_ID: CasillaId = validated_casilla_id("44", surface="test casilla id")

_PRIOR_YEAR_CON_DERECHO = Decimal("32000.00")
_PRIOR_YEAR_SIN_DERECHO = Decimal("12000.00")
_FIRST_THREE_QUARTERS_INPUT_IVA = (Decimal("400.00"), Decimal("420.00"), Decimal("460.00"))
_FOURTH_QUARTER_INPUT_IVA = Decimal("160.00")

#: The manual's current-year 'n' operations: locales 25.000 EUR con derecho and
#: viviendas 20.000 EUR exentas sin derecho, so the annual total volume is
#: 45.000 EUR. Scenario givens: the payload's declared figures must quote them.
_MANUAL_CURRENT_YEAR_CON_DERECHO = Decimal("25000.00")
_MANUAL_CURRENT_YEAR_TOTAL = Decimal("45000.00")

_MANUAL_PROVISIONAL_PERCENTAGE = Decimal("73")
#: "Exceso de deduccion: 217,60" carried into Modelo 303 casilla 44 as a lower
#: deduction, hence the negative sign on the filing box.
_MANUAL_CASILLA_44_REGULARIZACION = Decimal("-217.60")
_MANUAL_FIRST_THREE_QUARTERS_DEDUCTION = Decimal("934.40")
_MANUAL_FIRST_THREE_QUARTERS_CORRECT_DEDUCTION = Decimal("716.80")
_MANUAL_EXCESS_DEDUCTION = Decimal("217.60")
_MANUAL_FOURTH_QUARTER_CURRENT_DEDUCTION = Decimal("89.60")
_MANUAL_FOURTH_QUARTER_NET_DEDUCTION = Decimal("-128.00")
_MANUAL_ANNUAL_DEDUCTION = Decimal("806.40")


def _oracle_expected(payload: ManualWorkedExamplePayload, casilla_id: CasillaId) -> Decimal:
    raw = payload.expected_by_casilla_id[casilla_id]
    return Decimal(raw)


def _m303_zero_bindings() -> dict[str, Decimal]:
    return {
        "modelo-303-iva-repercutido-general-cuota": Decimal("0.00"),
        "modelo-303-iva-repercutido-reducido-cuota": Decimal("0.00"),
        "modelo-303-iva-repercutido-super-reducido-cuota": Decimal("0.00"),
        "modelo-303-iva-soportado-interiores-cuota": Decimal("0.00"),
        "modelo-303-iva-soportado-importaciones-cuota": Decimal("0.00"),
        "modelo-303-iva-autorepercutido-intracomunitaria-cuota": Decimal("0.00"),
        "modelo-303-iva-autorepercutido-intracomunitaria-devengado-base": Decimal("0"),
        "modelo-303-iva-autorepercutido-intracomunitaria-devengado-cuota": Decimal("0.00"),
        "modelo-303-iva-autorepercutido-intracomunitaria-deducible-cuota": Decimal("0.00"),
        "modelo-303-iva-autorepercutido-interior-devengado-cuota": Decimal("0.00"),
        "modelo-303-iva-autorepercutido-interior-deducible-cuota": Decimal("0.00"),
        "modelo-303-casilla-59-entregas-intracomunitarias-base": Decimal("0"),
        "modelo-303-casilla-60-exportaciones-base": Decimal("0"),
        "modelo-303-casilla-122-inversion-sujeto-pasivo-base": Decimal("0"),
        "modelo-303-iva-repercutido-general-base": Decimal("0"),
        "modelo-303-iva-repercutido-reducido-base": Decimal("0"),
        "modelo-303-iva-repercutido-reducido-transitorio-base": Decimal("0"),
        "modelo-303-iva-repercutido-reducido-transitorio-cuota": Decimal("0.00"),
        "modelo-303-iva-repercutido-super-reducido-base": Decimal("0"),
        "modelo-303-iva-repercutido-super-reducido-transitorio-base": Decimal("0"),
        "modelo-303-iva-repercutido-super-reducido-transitorio-cuota": Decimal("0.00"),
        "modelo-303-iva-soportado-interiores-base": Decimal("0"),
        "modelo-303-recargo-equivalencia-general-cuota": Decimal("0"),
        "modelo-303-recargo-equivalencia-reducido-cuota": Decimal("0"),
        "modelo-303-recargo-equivalencia-super-reducido-cuota": Decimal("0"),
        "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
        "modelo-303-autoconsumo-promotor-base": Decimal("0"),
        "modelo-303-profile-state-attribution-ratio": Decimal("100"),
        # Criterio-de-caja informational bindings (LIVA arts. 163 decies ff.)
        # for casillas 62/63/74/75; zero — no cash-accounting rows in the
        # AEAT manual oracle scenario.
        "modelo-303-criterio-caja-entregas-art75-base": Decimal("0"),
        "modelo-303-criterio-caja-entregas-art75-cuota": Decimal("0"),
        "modelo-303-criterio-caja-adquisiciones-base": Decimal("0"),
        "modelo-303-criterio-caja-adquisiciones-cuota": Decimal("0"),
    }


def _m303_prorrata_percentage_from_manual_annual_volumes(payload: ManualWorkedExamplePayload) -> Decimal:
    """Compute the M303 prorrata percentage from the manual's declared current-year volumes.

    ``oracle_declared_figures`` only carries the two CASILLA-keyed givens the
    manual prints. The prior-year volumes and the quarterly IVA soportado
    reach a domain function directly rather than a casilla, so
    ``by_casilla_id`` has nowhere to put them and they stay local below.

    The total, 45.000, is never printed as a figure on its own: it exists only
    inside the definitive-prorrata arithmetic as ``Alquiler locales (25.000) +
    Alquiler viviendas (20.000)``. Its locator therefore cites both the two
    line items it is made of and the formula line that uses it, rather than
    pointing at a total the page does not display.
    """
    snapshot = compiled_bundled_authority().snapshot("303", filing_year=payload.filing_year, period="4T")
    binding_values = _m303_zero_bindings()
    manual_volume_inputs = oracle_declared_figures(_ORACLE_PAYLOAD_NAME)
    assert manual_volume_inputs == {
        _VOLUMEN_CON_DERECHO_ID: _MANUAL_CURRENT_YEAR_CON_DERECHO,
        _VOLUMEN_TOTAL_ID: _MANUAL_CURRENT_YEAR_TOTAL,
    }
    inputs = {
        **resolve_available_bound_inputs_by_casilla_id(snapshot.revision, binding_values),
        **manual_volume_inputs,
    }
    result = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=inputs,
        binding_values=binding_values,
        date_context={"filing_period": date(payload.filing_year, 12, 31)},
    )
    return result.values[_PORCENTAJE_ID]


def test_m303_prorrata_regularizacion_reproduces_aeat_manual_oracle(
    governed_fact_scope: ValidatedRegistryAuthority,
) -> None:
    """The real registry/domain chain reproduces the bundled AEAT manual figures.

    See Also:
        :func:`~domain.iva.prorrata.compute_regularizacion_prorrata_particionada`
            Domain regularisation under test for the signed Modelo 303 casilla
            44 value.
        :class:`~domain.iva.RegularizacionProrrataParticionadaResult`
            Result carrier whose provisional, definitive, importe, and direction
            fields are compared against the manual figures.
    """
    payload = read_manual_worked_example(_ORACLE_PAYLOAD_NAME)

    definitive_percentage = _m303_prorrata_percentage_from_manual_annual_volumes(payload)
    assert definitive_percentage == _oracle_expected(payload, _PORCENTAJE_ID)

    provisional = compute_prorrata_general(
        ProrrataInputs(
            operaciones_con_derecho_deduccion=_PRIOR_YEAR_CON_DERECHO,
            operaciones_sin_derecho_deduccion=_PRIOR_YEAR_SIN_DERECHO,
        ),
        year=payload.filing_year - 1,
        kind=ProrrataKind.from_registry("provisional"),
        period="Q4",
        authority=governed_fact_scope,
    )
    assert provisional.percentage == _MANUAL_PROVISIONAL_PERCENTAGE

    practised_per_quarter = tuple(
        round_to_cents(cuota * provisional.percentage / Decimal("100")) for cuota in _FIRST_THREE_QUARTERS_INPUT_IVA
    )
    result = compute_regularizacion_prorrata_particionada(
        particiones=(
            RegularizacionProrrataParticion(
                cuotas_soportadas_deducibles=sum(_FIRST_THREE_QUARTERS_INPUT_IVA, Decimal("0")),
                prorrata_definitiva_pct=definitive_percentage,
            ),
        ),
        deducciones_provisionales_practicadas=sum(practised_per_quarter, Decimal("0")),
    )
    assert result.direccion is RegularizacionProrrataDireccion.INGRESO
    assert result.deduccion_provisional == _MANUAL_FIRST_THREE_QUARTERS_DEDUCTION
    assert result.deduccion_definitiva == _MANUAL_FIRST_THREE_QUARTERS_CORRECT_DEDUCTION
    assert -result.importe == _MANUAL_EXCESS_DEDUCTION
    snapshot = compiled_bundled_authority().snapshot("303", filing_year=payload.filing_year, period="4T")
    prorrata_binding = next(
        binding
        for binding in snapshot.revision.bindings
        if binding.source is BindingSourceKind.PRORRATA_REGULARIZACION
        and isinstance(binding.provider, ProrrataRegularizacionProvider)
        and binding.provider.regularizacion_output is ProrrataRegularizacionOutput.MODELO_303_CASILLA_44
    )
    assert casillas_by_binding(snapshot.revision)[prorrata_binding.id] == (_CASILLA_44_ID,)
    assert result.importe == _MANUAL_CASILLA_44_REGULARIZACION

    fourth_quarter_deductible = round_to_cents(_FOURTH_QUARTER_INPUT_IVA * definitive_percentage / Decimal("100"))
    regularizacion_value = result.importe
    definitive_deduction = result.deduccion_definitiva
    assert fourth_quarter_deductible == _MANUAL_FOURTH_QUARTER_CURRENT_DEDUCTION
    assert regularizacion_value + fourth_quarter_deductible == (_MANUAL_FOURTH_QUARTER_NET_DEDUCTION)
    assert definitive_deduction + fourth_quarter_deductible == _MANUAL_ANNUAL_DEDUCTION
