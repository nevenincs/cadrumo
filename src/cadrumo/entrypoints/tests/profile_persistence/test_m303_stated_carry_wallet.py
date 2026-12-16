"""A carry the filer states on a Modelo 303 records the period's IVA wallet decision, so the declaration calculates.

The wallet owns casilla 110, the compensation carried from the previous
period. Where the application holds no earlier return and no opening balance
was declared, the form still offers the filer to state that carry; stating it
records the period's taxpayer override through the wallet's one override
recorder, so the calculation applies it, and verification and export replay it
like the wallet's own override entry. Stating a new figure replaces it; a fresh
statement never leaves an earlier one standing. Withdrawn, the statement stops
deciding the carry and the declaration is refused again, changing nothing.

Real behaviour throughout: an isolated encrypted profile, the bundled
authority, the production admission, edit executor, wallet gate and stores.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....application.cli_exception_preconditions import nested_terminal_precondition_verdict
from ....application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from ....application.modelo.edit_models import (
    ModeloBindingEditIntentV1,
    ModeloEditBindingAddressV1,
    ModeloEditBindingIntentKind,
)
from ....application.modelo.iva_wallet_decision_authority import (
    load_persisted_iva_compensation_decision_for_work_unit,
)
from ....application.modelo.iva_wallet_gate import (
    decision_rests_on_stated_carry,
    require_persisted_iva_compensation_decision_matches_revision,
)
from ....application.modelo.iva_wallet_values import revision_iva_compensation_amount
from ....application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from ....application.operations.error_detail import build_operation_error_detail
from ....application.user_profile.projections import profile_path_values_for_bucket
from ....core.errors.error_codes import get_registered_error_code
from ....core.errors.hierarchy import CadrumoError
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.iva_compensation.reconciliation import IvaCompensationReconciliationDecision
from ....domain.modelos.calculation_revision_operator_layer import ValueAttestation
from ....domain.user_profile.tests.general_regime_facts import RENTA_UNMARRIED_TAXPAYER_FACTS
from ....domain.user_profile.values import UserProfileFact
from ...adapter_composition import profile_adapter_composition
from ..modelo_operator_work_storage import SEEDED_AT, SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_CARRY = "modelo-303-compensacion-pendiente-anteriores"
_FACTS = (UserProfileFact(path="tax_residence.ccaa", value="madrid"), *RENTA_UNMARRIED_TAXPAYER_FACTS)
_WALLET_REFUSAL = "REFUSED_MODELO_IVA_WALLET_RECONCILIATION_BLOCKED"
#: The third quarter carries the second quarter's closing balance.
_PERIOD = "3T"
_PRECEDING = "2T"


def _horizon() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def _intent(kind: ModeloEditBindingIntentKind, value: str | None = None) -> ModeloBindingEditIntentV1:
    return ModeloBindingEditIntentV1(
        address=ModeloEditBindingAddressV1(binding_id=_CARRY),
        kind=kind,
        **({} if value is None else {"value": Decimal(value)}),
    )


def _decision(work: SeededOperatorWork) -> IvaCompensationReconciliationDecision | None:
    unit = work.work_unit
    with bundled_indexed_authority().operation() as operation:
        return load_persisted_iva_compensation_decision_for_work_unit(
            unit,
            repository=work.ports.iva_compensation_decision_repository,
            profile_values=profile_path_values_for_bucket(unit.bucket_id, operation=operation),
            authority=operation,
        )


def _replayed(work: SeededOperatorWork) -> IvaCompensationReconciliationDecision | None:
    """The decision the verification and export gate replays against the head revision."""
    return require_persisted_iva_compensation_decision_matches_revision(
        work.work_unit,
        work.require_head(),
        repository=work.ports.iva_compensation_decision_repository,
        observation_repository=work.ports.observation_repository,
        history_repository=work.ports.iva_compensation_history_repository,
        operation=work.operation,
    )


def _unseeded(tmp_path: Path):
    return seeded_operator_work(
        tmp_path,
        modelo="303",
        filing_year=_horizon(),
        period_code=_PERIOD,
        extra_facts=_FACTS,
        seed_iva_opening_balance=False,
    )


def _calculate(work: SeededOperatorWork, stated: str | None) -> CadrumoError | None:
    """The workspace's first calculation, with the opening filing evidence and, when given, the stated carry."""
    unit = work.work_unit
    attestations = (
        {}
        if stated is None
        else {
            _CARRY: ValueAttestation(
                source_modelo="303",
                source_filing_year=unit.filing_year,
                source_period=_PRECEDING,
            )
        }
    )
    try:
        calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            work.work_unit_id,
            ports=work.ports,
            filing_instance_evidence=work.m303_filing_evidence(),
            record_operator_layer=True,
            binding_values={} if stated is None else {_CARRY: Decimal(stated)},
            value_attestations=attestations,
            clock=SEEDED_AT,
        )
    except CadrumoError as refused:
        return refused
    return None


def test_without_a_statement_or_opening_balance_the_calculation_is_refused(tmp_path: Path) -> None:
    with profile_adapter_composition(), _unseeded(tmp_path) as work:
        refused = _calculate(work, None)
        head = work.head()
        decision = _decision(work)

    assert refused is not None
    assert get_registered_error_code(refused).code == _WALLET_REFUSAL
    assert head is None
    assert decision is None or decision.blocked


@pytest.mark.parametrize("stated", ["0", "125.40"])
def test_a_stated_carry_records_the_wallet_decision_and_the_declaration_calculates(tmp_path: Path, stated: str) -> None:
    with profile_adapter_composition(), _unseeded(tmp_path) as work:
        refused = _calculate(work, stated)
        assert refused is None, refused
        head = work.require_head()
        decision = _decision(work)
        replayed = _replayed(work)

    assert head.operator_layer is not None
    assert _CARRY in head.operator_layer.value_attestations
    assert revision_iva_compensation_amount(head) == Decimal(stated)
    assert decision is not None
    assert not decision.blocked
    assert decision.selected_authority == "taxpayer_override"
    assert decision.selected_amount == Decimal(stated)
    assert decision_rests_on_stated_carry(decision)
    assert replayed == decision


def test_stating_a_new_figure_through_the_edit_replaces_the_recorded_decision(tmp_path: Path) -> None:
    with profile_adapter_composition(), _unseeded(tmp_path) as work:
        assert _calculate(work, "40") is None
        restated = work.apply(binding=(_intent(ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE, "75.25"),))
        assert restated.refusal is None, restated.refusal
        head = work.require_head()
        decision = _decision(work)
        replayed = _replayed(work)

    assert revision_iva_compensation_amount(head) == Decimal("75.25")
    assert decision is not None
    assert decision.selected_amount == Decimal("75.25")
    assert replayed == decision


def test_a_withdrawn_statement_no_longer_decides_the_carry_and_nothing_changes(tmp_path: Path) -> None:
    with profile_adapter_composition(), _unseeded(tmp_path) as work:
        assert _calculate(work, "0") is None
        head_before = work.require_head()
        withdrawn = work.apply(binding=(_intent(ModeloEditBindingIntentKind.REMOVE_OVERRIDE),))
        head_after = work.require_head()

    assert withdrawn.refusal is not None
    assert get_registered_error_code(withdrawn.refusal).code == _WALLET_REFUSAL
    assert head_after == head_before
    # The refusal reaches every consumer worded, with the opening balance as its way out.
    detail = build_operation_error_detail(withdrawn.refusal)
    assert detail is not None
    assert detail.refusal_words is not None
    assert detail.refusal_words.strip() != ""
    verdict = nested_terminal_precondition_verdict(withdrawn.refusal)
    assert verdict is not None
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.iva_wallet.seed"


def _first_quarter_after(tmp_path: Path):
    """A second-quarter return whose first quarter is not in the application and has no opening balance."""
    return seeded_operator_work(
        tmp_path,
        modelo="303",
        filing_year=_horizon(),
        period_code="2T",
        extra_facts=_FACTS,
        seed_iva_opening_balance=False,
    )


def test_a_first_calculation_stated_through_the_edit_with_its_filing_answers_calculates(tmp_path: Path) -> None:
    with profile_adapter_composition(), _first_quarter_after(tmp_path) as work:
        assert work.head() is None
        applied = work.apply(
            binding=(_intent(ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE, "0"),),
            filing_answers=ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(joint_return_elected=False),
        )
        assert applied.refusal is None, applied.refusal
        head = work.require_head()
        decision = _decision(work)
        replayed = _replayed(work)

    assert head.filing_instance_evidence is not None
    assert head.filing_instance_evidence.m303.period == work.work_unit.period
    assert revision_iva_compensation_amount(head) == Decimal("0")
    assert decision is not None
    assert decision.selected_authority == "taxpayer_override"
    assert decision_rests_on_stated_carry(decision)
    assert replayed == decision


def test_a_first_calculation_through_the_edit_without_filing_answers_asks_them(tmp_path: Path) -> None:
    with profile_adapter_composition(), _first_quarter_after(tmp_path) as work:
        applied = work.apply(binding=(_intent(ModeloEditBindingIntentKind.ATTEST_PRIOR_VALUE, "0"),))
        head = work.head()
        decision = _decision(work)

    assert applied.refusal is not None
    assert get_registered_error_code(applied.refusal).code == "REFUSED_MODELO_M303_FILING_EVIDENCE"
    assert head is None
    assert decision is None or decision.blocked
    detail = build_operation_error_detail(applied.refusal)
    assert detail is not None
    assert detail.refusal_words is not None
    assert detail.refusal_words.strip() != ""
