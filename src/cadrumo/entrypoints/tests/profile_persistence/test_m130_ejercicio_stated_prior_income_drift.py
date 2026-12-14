"""Verification names a Modelo 130 quarter whose prior-year income, taken from another quarter, has since changed there.

Casilla 13 of every Modelo 130 quarter reads the net activity income of the
previous ejercicio's Modelo 100 (AEAT Modelo 130 instructions, casilla 13:
"casillas 0224, 1479, 1553 y/o 1577"). A quarter that does not state that figure
itself takes the one stated on another quarter of the ejercicio when it is
calculated. When the filer later states another figure on that quarter, the
quarter that took the earlier one carries a figure the filer has corrected:
verification blocks on it, as on any stated figure a source now contradicts,
and its door calculates the quarter again, which takes the current figure.

Real behaviour throughout: an isolated encrypted profile, the bundled authority,
the production edit and calculate executors and the verification authority, for
every year of the published support envelope.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation

from ....adapters.persistence.storage.operator_scope import build_operator_scope_ports
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from ....application.modelo.verification_preconditions import VerificationFindingPreconditionProjection
from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from ....core.i18n.render import lookup_translation
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.deadlines.models import IVARegime, TaxpayerProfile
from ....domain.modelos.verification_report import ModeloVerificationFindingKind, ModeloVerificationFindingSeverity
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work
from .verification_repository_support import (
    build_test_certificate_secret_backend_factory,
    build_test_verification_repository_bundle,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PRIOR_INCOME = "irpf.previous_year_economic_activity_net_income"
_DRIFT_KEY = "application.modelo.findings.cross_period_dependency_statement_drift"
_FIRST_STATED = Decimal("15000")
_CORRECTED = Decimal("9000")
_FIRST_QUARTER = "1T"
_SECOND_QUARTER = "2T"
#: The second quarter's earlier-quarter carries (boxes 05 and 15), which read a first quarter not held here.
_EARLIER_QUARTERS_NOTHING = {
    "modelo-130-pagos-fraccionados-anteriores": Decimal("0"),
    "modelo-130-resultados-negativos-anteriores": Decimal("0"),
}


def _years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None
    return tuple(support.years)


def _state(work: SeededOperatorWork, stated: dict[str, Decimal]) -> None:
    applied = work.apply(
        binding=tuple(
            ModeloBindingEditIntentV1(
                address=ModeloEditBindingAddressV1(binding_id=binding_id),
                kind=ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE,
                value=str(value),
            )
            for binding_id, value in stated.items()
        )
    )
    assert applied.refusal is None, applied.refusal


def _drift(work: SeededOperatorWork) -> list[VerificationFindingPreconditionProjection]:
    """Verify the work unit's current calculation; the findings naming a figure that has since changed."""
    result = verify_modelo_revision_with_preconditions(
        work.require_head().calculation_revision_id,
        certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
        verification_repositories=build_test_verification_repository_bundle(),
        actor="operator-test",
        workflow_profile=TaxpayerProfile(tax_id="X0001500M", iva_regime=IVARegime("GENERAL")),
        operator_scope_ports=build_operator_scope_ports(),
        operation=work.operation,
    )
    return [
        projection for projection in result.finding_preconditions if projection.finding.message_locale_key == _DRIFT_KEY
    ]


def _first_quarter_taking_the_second_quarters_figure(second: SeededOperatorWork) -> SeededOperatorWork:
    """The second quarter states the previous ejercicio's income; the first quarter takes it when calculated."""
    _state(second, {**_EARLIER_QUARTERS_NOTHING, _PRIOR_INCOME: _FIRST_STATED})
    first = second.sibling(_FIRST_QUARTER)
    layer = first.recalculate().operator_layer
    assert layer is not None
    assert Decimal(layer.binding_overrides[_PRIOR_INCOME]) == _FIRST_STATED
    assert layer.value_attestations[_PRIOR_INCOME].taken_from_work_unit_id == second.work_unit_id
    return first


@pytest.mark.parametrize("year", _years())
def test_a_quarter_whose_source_quarter_still_states_the_figure_names_no_drift(tmp_path: Path, year: int) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code=_SECOND_QUARTER) as second,
    ):
        first = _first_quarter_taking_the_second_quarters_figure(second)
        assert _drift(first) == []


@pytest.mark.parametrize("year", _years())
def test_a_figure_corrected_on_the_source_quarter_blocks_until_the_quarter_is_calculated_again(
    tmp_path: Path, year: int, *, operation: PinnedAuthorityOperation
) -> None:
    with (
        profile_adapter_composition(),
        seeded_operator_work(tmp_path, modelo="130", filing_year=year, period_code=_SECOND_QUARTER) as second,
    ):
        first = _first_quarter_taking_the_second_quarters_figure(second)
        _state(second, {_PRIOR_INCOME: _CORRECTED})
        # The first quarter still carries the figure it took.
        layer = first.require_head().operator_layer
        assert layer is not None
        assert Decimal(layer.binding_overrides[_PRIOR_INCOME]) == _FIRST_STATED

        (projection,) = _drift(first)
        finding = projection.finding
        assert finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN
        assert finding.severity is ModeloVerificationFindingSeverity.BLOCKING
        facts = finding.message_facts
        assert facts["binding_id"] == _PRIOR_INCOME
        assert (facts["source_modelo"], facts["source_filing_year"], facts["source_period"]) == ("100", year - 1, "0A")
        assert (facts["target_modelo"], facts["target_filing_year"], facts["target_period"]) == (
            "130",
            year,
            _FIRST_QUARTER,
        )
        assert Decimal(str(facts["value"])) == _FIRST_STATED
        assert Decimal(str(facts["current_value"])) == _CORRECTED
        assert facts["stated_on_period"] == _SECOND_QUARTER

        failure = projection.precondition_failure
        assert failure is not None
        assert failure.scenario_id == "modelo.work.verify.cross_period_dependency.stated_figure_stale"
        action = failure.verdict.action
        assert action is not None
        assert action.action_id == "operator.modelo.work.calculate"
        bound = {binding.argument_name: binding.value for binding in failure.verdict.argument_bindings}
        assert bound == {"work_unit_id": first.work_unit_id}

        # Calculating the quarter again takes the current figure, and the drift is gone.
        layer = first.recalculate().operator_layer
        assert layer is not None
        assert Decimal(layer.binding_overrides[_PRIOR_INCOME]) == _CORRECTED
        assert _drift(first) == []


def test_the_drift_finding_is_worded_in_every_supported_language() -> None:
    texts = [lookup_translation(_DRIFT_KEY, locale=locale) for locale in SUPPORTED_OUTPUT_LANGUAGES]
    assert all(text for text in texts)
    for text in texts:
        assert text is not None
        assert "%{current_value}" in text
        assert "%{stated_on_period}" in text
