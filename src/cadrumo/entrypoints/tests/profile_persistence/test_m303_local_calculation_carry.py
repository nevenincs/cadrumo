"""A calculated, unfiled prior Modelo 303 feeds the next quarter at calculation grade.

The carried amount is the prior revision's ``iva.compensacion-disponible-fin-periodo``.
A negative prior result carries in full only where the law leaves compensation as its
one disposition: LIVA art. 115.Uno allows no refund before the last period of the year
for a taxpayer outside REDEME (RIVA art. 30). Where a refund is allowed, or REDEME is
unstated, the carry refuses with the reason. The carry is never wallet or filed
evidence, so it reaches calculation grade only.

The quarterly figures follow one synthetic year: 21 % output cuotas of 1260, 840, 210
and 1260 against 535.50 input cuota each quarter, which leaves 724.50, 304.50, -325.50
and, after the 3T credit, 399.00.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.calculation_observations import (
    CalculationObservationRepository,
    IvaWalletDecisionRepository,
)
from cadrumo.adapters.persistence.profile.iva_compensation_history import IvaCompensationHistoryRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.application.calculations.iva_compensation_history import seed_iva_compensation_period
from cadrumo.application.calculations.observations_repository import CalculationObservationPorts
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.modelo.action_errors import ModeloProfileReadinessError
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.iva_wallet_gate import require_persisted_iva_compensation_decision_matches_revision
from cadrumo.application.modelo.iva_wallet_refusal import ModeloIvaWalletReconciliationBlockedError
from cadrumo.application.modelo.iva_wallet_seed import (
    ModeloIvaWalletOverrideSealedError,
    record_iva_compensation_override_for_bucket,
)
from cadrumo.application.modelo.iva_wallet_seed_ports import ModeloIvaWalletSeedPorts
from cadrumo.application.modelo.tests.work_form_fixture import built_form
from cadrumo.application.modelo.verification_gate_findings import iva_wallet_error_verification_finding
from cadrumo.application.modelo.work_form_issue_lines import form_issue_lines
from cadrumo.application.modelo.work_form_wording import period_words
from cadrumo.application.operations.error_detail import build_operation_error_detail
from cadrumo.application.operations.next_step import (
    OperationCalculateWorkStepV1,
    OperationCompleteProfileSetupStepV1,
    OperationCreateWorkStepV1,
    OperationOpenIvaWalletStepV1,
    OperationOpenProfileFieldStepV1,
    OperationOpenWorkStepV1,
)
from cadrumo.application.user_profile.tests.persona_profile_facts import persona_facts_beneath
from cadrumo.core.external_constants import PROVENANCE_SOURCE_MANUAL_CLI, OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.published_authority import published_supported_filing_years
from cadrumo.domain.modelos.calculation_repository import upsert_calculation_revision
from cadrumo.domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.user_profile.tests.profile_creation_authority import profile_creation_context_for_test
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test
from cadrumo.entrypoints.tests.profile_persistence.iva_wallet_engine_support import (
    BUCKET_ID,
    M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA,
    M303_DISPONIBLE_CASILLA,
    M303_RESULTADO_CASILLA,
    create_modelo_303_work_unit,
    period,
    secure_backend,
    snapshot_303,
    work_unit_repositories,
)
from cadrumo.entrypoints.tests.profile_persistence.m303_annual_ledger_support import seed_m303_period_cuotas

from ....adapters.persistence.storage.tests.profile_capsule_runtime import seed_test_profile_record
from ....domain.deadlines.models import IVARegime
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_SUPPORT = published_supported_filing_years()
assert _SUPPORT is not None, "the published authority declares no supported filing years"
SUPPORTED_YEARS = tuple(_SUPPORT.years)

_SOPORTADO = Decimal("535.50")
_REPERCUTIDO = {"1T": Decimal("1260.00"), "2T": Decimal("840.00"), "3T": Decimal("210.00"), "4T": Decimal("1260.00")}
_QUARTER_END = {"1T": (3, 31), "2T": (6, 30), "3T": (9, 30), "4T": (12, 31)}
_TAXPAYER_NIF = "X0001500M"


def _store_profile(filing_year: int, *, without: tuple[str, ...] = (), activity_start: date | None = None) -> None:
    stamped = datetime(filing_year, 1, 2, 9, 0, tzinfo=UTC)
    seed_test_profile_record(
        create_user_profile_record(
            # A profile leaving out an owed answer cannot be declared complete.
            setup_state=ProfileSetupState.INCOMPLETE if without else ProfileSetupState.COMPLETE,
            profile_id=BUCKET_ID,
            facts=persona_facts_beneath(
                (
                    UserProfileFact(path="identity.tax_id", value=_TAXPAYER_NIF),
                    UserProfileFact(path="identity.name", value="Test"),
                    UserProfileFact(path="identity.surnames", value="Operator"),
                    UserProfileFact(
                        path="censo.activity_start_date",
                        value=(activity_start or date(filing_year, 1, 1)).isoformat(),
                    ),
                    UserProfileFact(path="activities.description", value="economic activity"),
                    UserProfileFact(path="iva.regime", value=IVARegime("GENERAL")),
                    UserProfileFact(path="provenance.source", value=PROVENANCE_SOURCE_MANUAL_CLI),
                ),
                without=without,
            ),
            created_at=stamped,
            updated_at=stamped,
            context=profile_creation_context_for_test(),
        ),
    )


class _Quarters:
    """Calculate one taxpayer's quarters in order against one set of repositories."""

    def __init__(self, *, operation: PinnedAuthorityOperation) -> None:
        self._operation = operation
        self._repositories = work_unit_repositories()
        self._work_units: dict[tuple[int, str], WorkUnit] = {}
        self._recalculations = 0

    def work_unit(self, filing_year: int, quarter: str) -> WorkUnit:
        return self._work_units[filing_year, quarter]

    def calculate(
        self,
        filing_year: int,
        quarter: str,
        *,
        repercutido: Decimal,
        soportado: Decimal,
        operation: PinnedAuthorityOperation,
    ) -> CalculationRevision:
        """Calculate ``quarter``, recording its cuotas where the ledger does not hold them yet."""
        work_repo, calc_repo, event_repo = self._repositories
        month, day = _QUARTER_END[quarter]
        quarter_end = date(filing_year, month, day)
        clock = datetime(filing_year, month, day, 18, 0, tzinfo=UTC)
        work_unit = self._work_units.get((filing_year, quarter))
        if work_unit is None:
            work_unit = create_modelo_303_work_unit(
                snapshot_303(filing_year=filing_year, period=quarter),
                work_unit_repository=work_repo,
                clock=clock,
                operation=self._operation,
            )
            self._work_units[filing_year, quarter] = work_unit
        else:
            self._recalculations += 1
            clock += timedelta(minutes=self._recalculations)
        with calculation_ports_for_test(
            bucket_id=work_unit.bucket_id,
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
        ) as ports:
            seed_m303_period_cuotas(
                work_unit.work_unit_id, repercutido=repercutido, soportado=soportado, operation=operation
            )
            return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
                work_unit.work_unit_id,
                actor="operator",
                casilla_inputs={},
                binding_values={"modelo-303-profile-state-attribution-ratio": Decimal("100")},
                iva_compensation_decision=None,
                filing_period_date=quarter_end,
                ports=ports,
                clock=clock,
                filing_instance_evidence=general_m303_filing_evidence(
                    work_unit.period, reference="test:m303-local-calculation-carry", operation=self._operation
                ),
            ).revision


@pytest.mark.parametrize("filing_year", SUPPORTED_YEARS)
def test_a_calculated_prior_quarter_feeds_the_next_at_calculation_grade(
    tmp_path: Path, filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        revisions = {
            quarter: quarters.calculate(
                filing_year, quarter, repercutido=_REPERCUTIDO[quarter], soportado=_SOPORTADO, operation=operation
            )
            for quarter in ("1T", "2T", "3T", "4T")
        }
        decision_4t = IvaWalletDecisionRepository(operation=operation).load_decision(
            _TAXPAYER_NIF, period(filing_year, "4T")
        )

    expected_result = {"1T": "724.50", "2T": "304.50", "3T": "-325.50", "4T": "399.00"}
    expected_carry_in = {"1T": "0", "2T": "0", "3T": "0", "4T": "325.50"}
    for quarter, revision in revisions.items():
        assert revision.casilla_values[M303_RESULTADO_CASILLA] == Decimal(expected_result[quarter]), quarter
        assert revision.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal(
            expected_carry_in[quarter]
        ), quarter
    assert revisions["3T"].casilla_values[M303_DISPONIBLE_CASILLA] == Decimal("325.50")

    assert decision_4t is not None
    assert decision_4t.selected_authority == "local_calculation"
    assert decision_4t.blocked is False
    assert decision_4t.selected_amount == Decimal("325.50")
    assert any(
        source.source_locator == f"calculation-revision:303:{filing_year}:3T:{revisions['3T'].calculation_revision_id}"
        for source in decision_4t.authority_sources
    )


def test_an_unstated_redeme_inscription_refuses_before_any_carry_is_read(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    # Whether a credit may be carried rests on the REDEME inscription (LIVA
    # art. 115.Dos), so the Modelo 303 readiness gate asks for it before the
    # first quarter is calculated: no carry is ever read on an unstated answer.
    # The profile it leaves out cannot be declared complete, so the one refusal
    # also ends with the setup's own door.
    filing_year = SUPPORTED_YEARS[0]
    with secure_backend(tmp_path):
        _store_profile(filing_year, without=("iva.redeme_enrolled",))
        quarters = _Quarters(operation=operation)
        with pytest.raises(ModeloProfileReadinessError) as refused:
            quarters.calculate(
                filing_year, "1T", repercutido=Decimal("210.00"), soportado=_SOPORTADO, operation=operation
            )

    assert refused.value.translated_message == "application.modelo.errors.profile_readiness_setup_incomplete_missing"
    step = refused.value.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationOpenProfileFieldStepV1)
    assert step.path == "iva.redeme_enrolled"
    detail = build_operation_error_detail(refused.value)
    assert detail is not None
    *fields, last = (detail.next_step, *detail.further_steps)
    assert [door.path for door in fields if isinstance(door, OperationOpenProfileFieldStepV1)] == [
        "iva.redeme_enrolled"
    ]
    assert len(fields) == 1
    assert isinstance(last, OperationCompleteProfileSetupStepV1)


def test_a_negative_last_quarter_refuses_because_a_refund_is_allowed(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    # The last period of the year may be refunded (LIVA art. 115.Uno), so the
    # taxpayer's choice, not the calculation, decides what reaches January.
    filing_year = next(year for year in SUPPORTED_YEARS if year + 1 in SUPPORTED_YEARS)
    with secure_backend(tmp_path):
        # Activity starts in October, so the fourth quarter is the first.
        _store_profile(filing_year, activity_start=date(filing_year, 10, 1))
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "4T", repercutido=Decimal("210.00"), soportado=_SOPORTADO, operation=operation)
        with pytest.raises(ModeloIvaWalletReconciliationBlockedError, match="local_calculation_refund_undecided"):
            quarters.calculate(
                filing_year + 1, "1T", repercutido=Decimal("840.00"), soportado=_SOPORTADO, operation=operation
            )


def test_a_positive_prior_quarter_carries_nothing(tmp_path: Path, *, operation: PinnedAuthorityOperation) -> None:
    filing_year = SUPPORTED_YEARS[-1]
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "1T", repercutido=_REPERCUTIDO["1T"], soportado=_SOPORTADO, operation=operation)
        revision_2t = quarters.calculate(
            filing_year, "2T", repercutido=_REPERCUTIDO["2T"], soportado=_SOPORTADO, operation=operation
        )
        decision = IvaWalletDecisionRepository(operation=operation).load_decision(
            _TAXPAYER_NIF, period(filing_year, "2T")
        )

    assert revision_2t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")
    assert decision is not None
    assert decision.selected_authority == "local_calculation"
    assert decision.selected_amount == Decimal("0")


def test_checking_a_quarter_carried_from_a_calculation_refuses_with_the_iva_balance_door(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    # Checking, filing and exporting need the wallet, the filed return or the
    # amount it declared; the taxpayer's own calculation of 3T is none of them.
    filing_year = SUPPORTED_YEARS[-1]
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        for quarter in ("1T", "2T", "3T"):
            quarters.calculate(
                filing_year, quarter, repercutido=_REPERCUTIDO[quarter], soportado=_SOPORTADO, operation=operation
            )
        revision_4t = quarters.calculate(
            filing_year, "4T", repercutido=_REPERCUTIDO["4T"], soportado=_SOPORTADO, operation=operation
        )
        with pytest.raises(ModeloIvaWalletReconciliationBlockedError, match="local_calculation_only") as refused:
            require_persisted_iva_compensation_decision_matches_revision(
                quarters.work_unit(filing_year, "4T"),
                revision_4t,
                repository=IvaWalletDecisionRepository(operation=operation),
                observation_repository=CalculationObservationRepository(),
                history_repository=IvaCompensationHistoryRepository(),
                operation=operation,
                subject_leaf_key="modelo.work.verify",
            )
        kept = IvaWalletDecisionRepository(operation=operation).load_decision(_TAXPAYER_NIF, period(filing_year, "4T"))

    step = refused.value.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationOpenIvaWalletStepV1)
    assert step.work_unit_id == quarters.work_unit(filing_year, "4T").work_unit_id
    assert kept is not None
    assert kept.selected_authority == "local_calculation"
    assert kept.selected_amount == Decimal("325.50")


def test_recalculating_the_prior_quarter_refreshes_the_carry(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    filing_year = SUPPORTED_YEARS[-1]
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        for quarter in ("1T", "2T"):
            quarters.calculate(
                filing_year, quarter, repercutido=_REPERCUTIDO[quarter], soportado=_SOPORTADO, operation=operation
            )
        # 3T first holds only its purchase, so it leaves the whole 535.50 input cuota.
        quarters.calculate(filing_year, "3T", repercutido=Decimal("0"), soportado=_SOPORTADO, operation=operation)
        first_4t = quarters.calculate(
            filing_year, "4T", repercutido=_REPERCUTIDO["4T"], soportado=_SOPORTADO, operation=operation
        )
        # The 3T sale is then recorded and 3T recalculated, leaving 325.50.
        quarters.calculate(filing_year, "3T", repercutido=_REPERCUTIDO["3T"], soportado=_SOPORTADO, operation=operation)
        second_4t = quarters.calculate(
            filing_year, "4T", repercutido=_REPERCUTIDO["4T"], soportado=_SOPORTADO, operation=operation
        )
        decision = IvaWalletDecisionRepository(operation=operation).load_decision(
            _TAXPAYER_NIF, period(filing_year, "4T")
        )

    assert first_4t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("535.50")
    assert second_4t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("325.50")
    assert second_4t.casilla_values[M303_RESULTADO_CASILLA] == Decimal("399.00")
    assert decision is not None
    assert decision.selected_amount == Decimal("325.50")


def _sealed(
    revision: CalculationRevision, state: CalculationRevisionState, at: datetime, operation: PinnedAuthorityOperation
) -> None:
    """Store ``revision`` as checked, or checked and filed, the way the lifecycle stamps it."""
    stamps: dict[str, object] = {"state": state, "verified_at": at, "verified_by": "operator"}
    if state is CalculationRevisionState.PRESENTADO:
        stamps |= {"filed_at": at, "filed_by": "operator"}
    repository = CalculationRevisionCatalogueRepository()
    repository.save(
        upsert_calculation_revision(
            repository.load(operation=operation), revision.model_copy(update=stamps), authority=operation
        ),
        operation=operation,
    )


def _wallet_ports() -> ModeloIvaWalletSeedPorts:
    work_repo, calc_repo, event_repo = work_unit_repositories()
    with bundled_indexed_authority().operation() as operation:
        return ModeloIvaWalletSeedPorts(
            work_unit_repository=work_repo,
            calculation_repository=calc_repo,
            bucket_event_repository=event_repo,
            calculation_observation_ports=CalculationObservationPorts(
                observation_repository=CalculationObservationRepository(),
                iva_wallet_decision_repository=IvaWalletDecisionRepository(operation=operation),
            ),
            iva_compensation_history_repository=IvaCompensationHistoryRepository(),
        )


def _check_carry(work_unit: WorkUnit, revision: CalculationRevision, operation: PinnedAuthorityOperation):
    return require_persisted_iva_compensation_decision_matches_revision(
        work_unit,
        revision,
        repository=IvaWalletDecisionRepository(operation=operation),
        observation_repository=CalculationObservationRepository(),
        history_repository=IvaCompensationHistoryRepository(),
        operation=operation,
        subject_leaf_key="modelo.work.verify",
        work_unit_repository=work_unit_repositories()[0],
    )


# 2T leaves 157.50 to pay: 21 % of 3250.00 sold against the 535.50 input cuota.
_SECOND_QUARTER_REPERCUTIDO = Decimal("693.00")


@pytest.mark.parametrize("filing_year", SUPPORTED_YEARS)
def test_checking_a_quarter_after_a_calculated_zero_names_the_cause_and_both_ways_on(
    tmp_path: Path, filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    # 1T is calculated here and pays nothing, and is not filed: the carry into
    # 2T rests on the taxpayer's calculation alone, and the excess LIVA art.
    # 99.Cinco carries is the one an autoliquidación declared. The finding says
    # so in words; its first door opens 1T to register it as presented, and its
    # action states the declared amount for 2T.
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "1T", repercutido=_SOPORTADO, soportado=_SOPORTADO, operation=operation)
        revision_2t = quarters.calculate(
            filing_year, "2T", repercutido=_SECOND_QUARTER_REPERCUTIDO, soportado=_SOPORTADO, operation=operation
        )
        with pytest.raises(ModeloIvaWalletReconciliationBlockedError) as refused:
            _check_carry(quarters.work_unit(filing_year, "2T"), revision_2t, operation)
        finding = iva_wallet_error_verification_finding(
            refused.value, work_unit=quarters.work_unit(filing_year, "2T"), operation=operation
        )
        first_quarter = quarters.work_unit(filing_year, "1T")
        form = built_form(operation, "303", filing_year, "2T", findings=(finding,), language=OutputLanguage.ES)
        (line,) = (line for line in form_issue_lines(form, OutputLanguage.ES) if line.work is not None)

    assert revision_2t.casilla_values[M303_RESULTADO_CASILLA] == Decimal("157.50")
    step = refused.value.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationOpenWorkStepV1)
    assert step.work_unit_id == first_quarter.work_unit_id
    assert finding.message_facts["source_work_unit_id"] == first_quarter.work_unit_id
    assert line.work is not None
    assert line.work.work_unit_id == first_quarter.work_unit_id
    assert line.work.words == step.words
    assert line.message == tr("application.iva_wallet.decision_reason.local_calculation_only", locale="es")
    assert finding.message_locale_key == "application.iva_wallet.decision_reason.local_calculation_only"
    assert finding.message_facts["scenario_id"] == "modelo.work.verify.iva_wallet.local_calculation_only"
    verdict = refused.value.precondition_failure.verdict
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.iva_wallet.override"
    bound = {binding.argument_name: binding.value for binding in verdict.argument_bindings}
    assert bound["filing_year"] == filing_year
    assert bound["period"] == "2T"
    assert Decimal(str(bound["amount"])) == Decimal("0")
    assert set(verdict.missing_argument_names) == {"evidence_locator", "reason"}


@pytest.mark.parametrize("filing_year", SUPPORTED_YEARS)
def test_the_declared_amount_settles_a_carry_a_checked_unfiled_return_read(
    tmp_path: Path, filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    # A later 303 only checked, never filed, has no filed basis the override
    # could change, so stating the amount 1T declared is not refused; filing
    # or exporting that later return re-reads its carry.
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "1T", repercutido=_SOPORTADO, soportado=_SOPORTADO, operation=operation)
        quarters.calculate(
            filing_year, "2T", repercutido=_SECOND_QUARTER_REPERCUTIDO, soportado=_SOPORTADO, operation=operation
        )
        revision_3t = quarters.calculate(
            filing_year, "3T", repercutido=_REPERCUTIDO["3T"], soportado=_SOPORTADO, operation=operation
        )
        _sealed(
            revision_3t,
            CalculationRevisionState.VERIFICADO_COMPLETO,
            datetime(filing_year, 10, 1, tzinfo=UTC),
            operation=operation,
        )
        decision = record_iva_compensation_override_for_bucket(
            bucket_id=BUCKET_ID,
            period=period(filing_year, "2T"),
            amount=Decimal("0"),
            reason="1T declared nothing to carry",
            evidence_locator="1T justificante",
            ports=_wallet_ports(),
            operation=operation,
        )
        revision_2t = quarters.calculate(
            filing_year, "2T", repercutido=_SECOND_QUARTER_REPERCUTIDO, soportado=_SOPORTADO, operation=operation
        )
        checked = _check_carry(quarters.work_unit(filing_year, "2T"), revision_2t, operation)

    assert decision.selected_authority == "taxpayer_override"
    assert checked is not None
    assert checked.selected_authority == "taxpayer_override"
    assert checked.selected_amount == Decimal("0")
    assert revision_2t.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")


@pytest.mark.parametrize("filing_year", SUPPORTED_YEARS)
def test_the_declared_amount_is_refused_once_a_later_return_is_filed(
    tmp_path: Path, filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    with secure_backend(tmp_path):
        _store_profile(filing_year)
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "1T", repercutido=_SOPORTADO, soportado=_SOPORTADO, operation=operation)
        quarters.calculate(
            filing_year, "2T", repercutido=_SECOND_QUARTER_REPERCUTIDO, soportado=_SOPORTADO, operation=operation
        )
        revision_3t = quarters.calculate(
            filing_year, "3T", repercutido=_REPERCUTIDO["3T"], soportado=_SOPORTADO, operation=operation
        )
        _sealed(
            revision_3t,
            CalculationRevisionState.PRESENTADO,
            datetime(filing_year, 10, 1, tzinfo=UTC),
            operation=operation,
        )
        with pytest.raises(ModeloIvaWalletOverrideSealedError) as refused:
            record_iva_compensation_override_for_bucket(
                bucket_id=BUCKET_ID,
                period=period(filing_year, "2T"),
                amount=Decimal("0"),
                reason="1T declared nothing to carry",
                evidence_locator="1T justificante",
                ports=_wallet_ports(),
                operation=operation,
            )
        kept = IvaWalletDecisionRepository(operation=operation).load_decision(_TAXPAYER_NIF, period(filing_year, "2T"))

    assert refused.value.context is not None
    assert refused.value.context["blocking_period"] == "3T"
    assert kept is not None
    assert kept.selected_authority == "local_calculation"


# A balance recorded for one quarter and used three quarters later: 180.00 stated for 1T.
_RECORDED_BALANCE = Decimal("180.00")


def _record_balance(filing_year: int, quarter: str, amount: Decimal, operation: PinnedAuthorityOperation) -> None:
    seed_iva_compensation_period(
        taxpayer_nif=_TAXPAYER_NIF,
        period=period(filing_year, quarter),
        amount=amount,
        seeded_at=datetime(filing_year, 4, 2, 9, 0, tzinfo=UTC),
        repository=IvaCompensationHistoryRepository(),
        operation=operation,
    )


def _bound(refused: ModeloIvaWalletReconciliationBlockedError) -> dict[str, object]:
    verdict = refused.precondition_failure.verdict
    return {item.argument_name: item.value for item in verdict.argument_bindings if item.value is not None}


def _refusal(quarters: _Quarters, filing_year: int, quarter: str, operation: PinnedAuthorityOperation):
    with pytest.raises(ModeloIvaWalletReconciliationBlockedError) as refused:
        quarters.calculate(
            filing_year, quarter, repercutido=_REPERCUTIDO[quarter], soportado=_SOPORTADO, operation=operation
        )
    return refused.value


def _words(refused: ModeloIvaWalletReconciliationBlockedError) -> str:
    detail = build_operation_error_detail(refused)
    assert detail is not None
    assert detail.refusal_words is not None
    return detail.refusal_words


@pytest.mark.parametrize("filing_year", [year for year in SUPPORTED_YEARS if year + 1 in SUPPORTED_YEARS])
def test_a_recorded_balance_names_the_first_uncalculated_quarter_until_it_reaches_the_period(
    tmp_path: Path, filing_year: int, *, operation: PinnedAuthorityOperation
) -> None:
    # 180.00 is recorded for 1T and the next year's 1T is asked for. The balance
    # moves one quarter with each calculation, so the refusal names the first
    # quarter still to calculate, across the year end, and what it takes there.
    with secure_backend(tmp_path):
        _store_profile(filing_year, activity_start=date(filing_year - 1, 1, 1))
        _record_balance(filing_year, "1T", _RECORDED_BALANCE, operation)
        quarters = _Quarters(operation=operation)

        no_declaration = _refusal(quarters, filing_year + 1, "1T", operation)
        no_declaration_words = _words(no_declaration)
        own_refusal = _refusal(quarters, filing_year, "2T", operation)
        uncalculated = _refusal(quarters, filing_year + 1, "1T", operation)
        second_quarter = quarters.work_unit(filing_year, "2T")
        stored = IvaWalletDecisionRepository(operation=operation).list_decisions()

        record_iva_compensation_override_for_bucket(
            bucket_id=BUCKET_ID,
            period=period(filing_year, "2T"),
            amount=_RECORDED_BALANCE,
            reason="1T left 180.00 to offset",
            evidence_locator="1T justificante",
            ports=_wallet_ports(),
            operation=operation,
        )
        stated = _refusal(quarters, filing_year + 1, "1T", operation)
        for quarter in ("2T", "3T"):
            quarters.calculate(
                filing_year, quarter, repercutido=_REPERCUTIDO[quarter], soportado=_SOPORTADO, operation=operation
            )
        only_the_last_left = _refusal(quarters, filing_year + 1, "1T", operation)
        quarters.calculate(filing_year, "4T", repercutido=_REPERCUTIDO["4T"], soportado=_SOPORTADO, operation=operation)
        reached = quarters.calculate(
            filing_year + 1, "1T", repercutido=_REPERCUTIDO["1T"], soportado=_SOPORTADO, operation=operation
        )

    # No figure and no decision is recorded by any refusal.
    assert stored == ()

    # 2T has no declaration yet: it is created first, and its carry stated.
    assert no_declaration.precondition_failure.scenario_id.endswith(".iva_wallet.earlier_period_carry_unstated")
    step = no_declaration.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationCreateWorkStepV1)
    assert (step.filing_year, step.period_code) == (filing_year, "2T")
    for named in (period(filing_year, "1T"), period(filing_year, "2T"), period(filing_year, "4T")):
        assert period_words(named) in no_declaration_words
    assert "%{" not in no_declaration_words

    # Its own calculation is still held for the express override, as before.
    assert own_refusal.precondition_failure.scenario_id.endswith(".iva_wallet.local_recurrence_requires_override")

    # With a declaration, that declaration is the door; the override names 2T and the recorded amount.
    door = uncalculated.operation_next_step(OutputLanguage.ES)
    assert isinstance(door, OperationOpenWorkStepV1)
    assert door.work_unit_id == second_quarter.work_unit_id
    verdict = uncalculated.precondition_failure.verdict
    assert verdict.action is not None
    assert verdict.action.action_id == "operator.modelo.iva_wallet.override"
    assert _bound(uncalculated) == {"filing_year": filing_year, "period": "2T", "amount": _RECORDED_BALANCE}
    assert set(verdict.missing_argument_names) == {"evidence_locator", "reason"}

    # Once stated, 2T only waits to be calculated.
    assert stated.precondition_failure.scenario_id.endswith(".iva_wallet.earlier_period_uncalculated")
    calculate = stated.operation_next_step(OutputLanguage.ES)
    assert isinstance(calculate, OperationCalculateWorkStepV1)
    assert calculate.work_unit_id == second_quarter.work_unit_id
    assert _bound(stated) == {"work_unit_id": second_quarter.work_unit_id}

    # 2T pays 304.50 and uses the 180.00; 3T leaves 325.50, so 4T is the one left.
    last = only_the_last_left.operation_next_step(OutputLanguage.ES)
    assert isinstance(last, OperationCreateWorkStepV1)
    assert (last.filing_year, last.period_code) == (filing_year, "4T")

    # 4T uses the 325.50 against 724.50, so nothing is left to carry.
    assert reached.casilla_values[M303_COMPENSACION_PENDIENTE_ANTERIORES_CASILLA] == Decimal("0")


def test_a_recorded_zero_only_asks_for_the_first_uncalculated_quarter_to_be_calculated(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    filing_year = SUPPORTED_YEARS[-1]
    with secure_backend(tmp_path):
        _store_profile(filing_year, activity_start=date(filing_year - 1, 1, 1))
        _record_balance(filing_year, "1T", Decimal("0"), operation)
        refused = _refusal(_Quarters(operation=operation), filing_year, "4T", operation)

    assert refused.precondition_failure.scenario_id.endswith(".iva_wallet.earlier_period_uncalculated")
    step = refused.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationCreateWorkStepV1)
    assert (step.filing_year, step.period_code) == (filing_year, "2T")
    assert refused.precondition_failure.verdict.missing_argument_names == ("work_unit_id",)


def test_an_undecided_year_end_credit_leaves_the_amount_to_the_filer(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    # 4T is calculated with a credit a refund could take (LIVA art. 115.Uno), so
    # what reaches the next 1T is what the filer declares, never the calculation.
    filing_year = next(year for year in SUPPORTED_YEARS if year + 1 in SUPPORTED_YEARS)
    with secure_backend(tmp_path):
        _store_profile(filing_year, activity_start=date(filing_year, 10, 1))
        quarters = _Quarters(operation=operation)
        quarters.calculate(filing_year, "4T", repercutido=Decimal("210.00"), soportado=_SOPORTADO, operation=operation)
        refused = _refusal(quarters, filing_year + 1, "3T", operation)

    assert refused.precondition_failure.scenario_id.endswith(".iva_wallet.earlier_period_carry_unstated")
    assert _bound(refused) == {"filing_year": filing_year + 1, "period": "1T"}
    assert set(refused.precondition_failure.verdict.missing_argument_names) == {"amount", "evidence_locator", "reason"}


def test_uncalculated_quarters_with_nothing_recorded_keep_the_opening_balance_door(
    tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> None:
    filing_year = SUPPORTED_YEARS[-1]
    with secure_backend(tmp_path):
        _store_profile(filing_year, activity_start=date(filing_year - 1, 1, 1))
        quarters = _Quarters(operation=operation)
        _refusal(quarters, filing_year, "2T", operation)
        refused = _refusal(quarters, filing_year, "4T", operation)

    assert refused.precondition_failure.scenario_id.endswith(".iva_wallet.no_usable_authority")
    assert _bound(refused) == {"filing_year": filing_year, "period": "3T"}
