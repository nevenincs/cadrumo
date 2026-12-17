"""Tests for the registry-backed deadline engine."""

from __future__ import annotations

import calendar
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.filing_year import FOUR_DIGIT_YEAR_FIRST
from ....core.modelo import Modelo
from ....core.period import Period
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.deadline_coordinate import DeadlineSemanticCoordinate, deadline_semantic_coordinate
from ...calculations.registry.governed_fact_boundary import load_governed_model_json
from ...calculations.registry.schedules import applicable_filing_schedules, evaluate_profile_conditions
from ...calculations.registry.tests.authored_editions import (
    deadline_source_with_sha256,
    filing_year_envelope,
    source_exercise,
)
from ...calculations.registry.tests.legal_text import legal_text_match, spanish_date
from ...calculations.registry.tests.published_authority import (
    PublishedGovernedFactSource,
    published_supported_filing_years,
)
from ...contribuyente.renta_codes import FiscalResidency
from ..effective_close import DEFAULT_DUE_SOON_DAYS
from ..engine import (
    DEADLINE_WINDOW_INDEX,
    DeadlineEngine,
    DeadlineWindowYearIndex,
    applies_to,
    explain,
    indexed_deadline_window_year,
    next_deadline,
)
from ..errors import DeadlineValidationError, NoDeadlineWindowsError, ScheduleComputationError
from ..models import (
    IrpfEstimationRegime,
    IVARegime,
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloDeadline,
    ModeloEnrollment,
    ModeloIVAProfile,
    ObligationStatus,
    Schedule,
    TaxpayerProfile,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

_SUPPORTED_YEARS = PublishedGovernedFactSource().supported_filing_years().years
_YEAR = filing_year_envelope().horizon
"""The newest supported exercise, whose schedule the profile-driven cases compute."""
# The AEAT Calendario del contribuyente whose pinned PDF prints the Modelo 130 first
# quarter as April 1-20 with direct debit through April 15; the exercise is the one
# the Modelo 130 windows cite it for.
_M130_Q1_CALENDAR_EXERCISE = source_exercise(
    deadline_source_with_sha256("130", "8bc91454ece63a0139f1c0948637239a8c7b2b20fe17dd534b266cb46c0e631b")
)
# The AEAT Calendario del contribuyente whose pinned PDF (with the next edition's
# January entries for its fourth quarter) grounds the Modelo 130 carry chain below.
_M130_CARRY_CHAIN_CALENDAR_EXERCISE = source_exercise(
    deadline_source_with_sha256("130", "dfdcae8889ab5fecffa368e235d933676c8a479915e09b107734f8339eed0f50")
)


def _renta_campaign(legal_ref: str, cutoff_month: int, cutoff_day: int) -> tuple[int, str, date, date, date]:
    """Read one IRPF campaign's plazo general from its Orden and the ejercicio it declares.

    The Orden prints the window as "entre los dias <d> de <mes> y <d> de <mes> de <año>";
    the campaign declares the ejercicio before the year it runs in. The domiciliación
    cutoff (the Orden's art. 13.3, not in the bundled corpus) is given as a day of that year.
    """
    match = legal_text_match(legal_ref, r"entre los dias (\d{1,2}) de (\w+) y (\d{1,2}) de (\w+) de (\d{4})")
    opens_day, opens_month, closes_day, closes_month, year = match.groups()
    closes_on = spanish_date(closes_day, closes_month, year)
    return (
        closes_on.year - 1,
        legal_ref,
        spanish_date(opens_day, opens_month, year),
        closes_on,
        date(closes_on.year, cutoff_month, cutoff_day),
    )


# Each IRPF campaign's plazo general, read from its Orden's own article: Orden
# HAC/277/2026 art. 7 and Orden HAC/265/2024 art. 8.
_RENTA_CAMPAIGN_ROWS = (
    _renta_campaign("orden-hac-277-2026:art-7", 6, 25),
    _renta_campaign("orden-hac-265-2024:art-8", 6, 26),
)
_RENTA_CAMPAIGN_IDS = ("orden-hac-277-art-7", "orden-hac-265-art-8")
_RENTA_CAMPAIGNS = tuple(
    pytest.param(*row, id=campaign_id)
    for row, campaign_id in zip(_RENTA_CAMPAIGN_ROWS, _RENTA_CAMPAIGN_IDS, strict=True)
)


def _period(year: int, code: str) -> Period:
    return Period.from_year_and_code(year, code)


def _profile(**overrides: object) -> TaxpayerProfile:
    base: dict[str, object] = {
        "tax_id": "X0001500M",
        "iva_regime": IVARegime("GENERAL"),
        "iva": ModeloIVAProfile(
            tax_territory=M303TaxTerritory.from_registry("common_regime"),
            regime_composition=M303RegimeComposition.from_registry("general"),
            redeme_enrolled=False,
            cash_accounting_regime_enrolled=False,
            voluntary_sii_enrolled=False,
            hydrocarbon_deposit_advance_payment_deduction_entitled=False,
            # The enrolments and the Modelo 349 threshold are three-state;
            # a case that turns on one of them overrides it.
            roi_enrolled=False,
            oss_enrolled=False,
            sii_enrolled=False,
            group_member_enrolled=False,
            group_dominant_entity_enrolled=False,
            intracommunity_operations_exceed_50000_eur=False,
        ),
        "art109_activity_income_withholding_ge_70pct": False,
        # The residency category selects the tax and the large-company
        # condition selects the cadence, so both are stated: an unanswered
        # one would leave every window under test out for a reason that has
        # nothing to do with the schedule being asserted.
        "fiscal_residency": FiscalResidency.from_registry("resident_irpf"),
        "enrollment": ModeloEnrollment(large_company=False),
    }
    base.update(overrides)
    return TaxpayerProfile.model_validate(base)


def _engine(operation: PinnedAuthorityOperation) -> DeadlineEngine:
    return DeadlineEngine(authority=operation)


def _assert_exact_once(
    actual: list[DeadlineSemanticCoordinate],
    expected: list[DeadlineSemanticCoordinate],
) -> None:
    actual_counts = Counter(actual)
    assert actual_counts == Counter(expected)
    assert all(multiplicity == 1 for multiplicity in actual_counts.values())


class TestCompute:
    def test_registry_deadline_windows_drive_schedule(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))

        # Verify that M130 and M303 quarterly windows are present and sorted by
        # close date. The full obligation set is larger — modelos with
        # unconditional filing schedules (M347, M390, etc.) also appear; those
        # missing profile conditions are a registry data quality gap tracked
        # separately. The intent here is to assert that registry-sourced window
        # data drives dates and periods correctly for the core autónomo obligations.
        irpf_iva = [
            (obligation.modelo, obligation.period)
            for obligation in schedule.obligations
            if obligation.modelo in {"130", "303"}
        ]
        assert irpf_iva == [
            ("130", _period(_YEAR, "1T")),
            ("303", _period(_YEAR, "1T")),
            ("130", _period(_YEAR, "2T")),
            ("303", _period(_YEAR, "2T")),
            ("130", _period(_YEAR, "3T")),
            ("303", _period(_YEAR, "3T")),
            ("130", _period(_YEAR, "4T")),
            ("303", _period(_YEAR, "4T")),
        ]

    def test_profile_condition_can_remove_registry_deadline(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(
            _profile(art109_activity_income_withholding_ge_70pct=True),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )

        modelos = [obligation.modelo for obligation in schedule.obligations]
        assert "130" not in modelos, "M130 must be absent when the Art. 109 activity-income fact is true"
        assert modelos.count(Modelo("303")) == 4, "M303 must appear for all four quarters"

    def test_registry_any_condition_can_add_withholding_deadline_for_employee_payer(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(_profile(has_employees=True), _YEAR, today=date(_YEAR, 1, 1))

        modelos = [obligation.modelo for obligation in schedule.obligations]
        assert modelos.count(Modelo("111")) == 4, "M111 must appear for all four quarters when has_employees=True"
        assert modelos.count(Modelo("130")) == 4
        assert modelos.count(Modelo("303")) == 4

    def test_registry_any_condition_can_add_withholding_deadline_for_professional_payer(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(
            _profile(pays_professionals_with_retencion=True),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )

        assert [obligation.modelo for obligation in schedule.obligations if obligation.modelo == "111"] == [
            "111",
            "111",
            "111",
            "111",
        ]

    def test_profile_based_schedule_selects_monthly_withholding_deadlines_for_large_company(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(
            _profile(
                has_employees=True,
                enrollment=ModeloEnrollment(large_company=True),
            ),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )
        withholding_periods = [obligation.period for obligation in schedule.obligations if obligation.modelo == "111"]

        assert withholding_periods == [
            _period(_YEAR, "01"),
            _period(_YEAR, "02"),
            _period(_YEAR, "03"),
            _period(_YEAR, "04"),
            _period(_YEAR, "05"),
            _period(_YEAR, "06"),
            _period(_YEAR, "07"),
            _period(_YEAR, "08"),
            _period(_YEAR, "09"),
            _period(_YEAR, "10"),
            _period(_YEAR, "11"),
            _period(_YEAR, "12"),
        ]

    def test_intracommunity_profile_selects_quarterly_modelo_349_when_threshold_is_not_exceeded(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(
            _profile(does_intracomunitario=True),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )
        periods = [obligation.period for obligation in schedule.obligations if obligation.modelo == "349"]

        assert periods == [_period(_YEAR, quarter) for quarter in ("1T", "2T", "3T", "4T")]

    def test_intracommunity_threshold_selects_monthly_modelo_349(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(
            _profile(
                does_intracomunitario=True,
                iva=ModeloIVAProfile(
                    tax_territory=M303TaxTerritory.from_registry("common_regime"),
                    regime_composition=M303RegimeComposition.from_registry("general"),
                    intracommunity_operations_exceed_50000_eur=True,
                    redeme_enrolled=False,
                    cash_accounting_regime_enrolled=False,
                    voluntary_sii_enrolled=False,
                    hydrocarbon_deposit_advance_payment_deduction_entitled=False,
                ),
            ),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )
        periods = [obligation.period for obligation in schedule.obligations if obligation.modelo == "349"]

        assert periods == [
            _period(_YEAR, "01"),
            _period(_YEAR, "02"),
            _period(_YEAR, "03"),
            _period(_YEAR, "04"),
            _period(_YEAR, "05"),
            _period(_YEAR, "06"),
            _period(_YEAR, "07"),
            _period(_YEAR, "08"),
            _period(_YEAR, "09"),
            _period(_YEAR, "10"),
            _period(_YEAR, "11"),
            _period(_YEAR, "12"),
        ]

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_modelo_303_emits_exact_quarterly_or_monthly_cadence_from_profile(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        quarterly = _engine(operation).compute(_profile(), filing_year, today=date(filing_year, 1, 1))
        monthly = _engine(operation).compute(
            _profile(
                iva=ModeloIVAProfile(
                    tax_territory=M303TaxTerritory.from_registry("common_regime"),
                    regime_composition=M303RegimeComposition.from_registry("general"),
                    redeme_enrolled=True,
                    cash_accounting_regime_enrolled=False,
                    voluntary_sii_enrolled=False,
                    hydrocarbon_deposit_advance_payment_deduction_entitled=False,
                ),
            ),
            filing_year,
            today=date(filing_year, 1, 1),
        )

        assert [item.period.registry_token for item in quarterly.obligations if item.modelo == "303"] == [
            "1T",
            "2T",
            "3T",
            "4T",
        ]
        assert [item.period.registry_token for item in monthly.obligations if item.modelo == "303"] == [
            f"{month:02d}" for month in range(1, 13)
        ]

    def test_precalculation_schedule_does_not_emit_qualified_m210_variants(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR - 1, today=date(_YEAR - 1, 1, 1))

        assert all(item.modelo != "210" for item in schedule.obligations)

    def test_periodic_coordinate_gate_rejects_dropped_and_duplicate_rows(self) -> None:
        expected = [
            deadline_semantic_coordinate("303", _period(_YEAR, "1T"), None, None),
            deadline_semantic_coordinate("303", _period(_YEAR, "2T"), None, None),
        ]

        with pytest.raises(AssertionError):
            _assert_exact_once(expected[1:], expected)
        with pytest.raises(AssertionError):
            _assert_exact_once([*expected, expected[0]], expected)

    @pytest.mark.parametrize("monthly_iva", [False, True])
    def test_compute_preserves_each_applicable_authored_precalculation_coordinate_once(
        self,
        operation: PinnedAuthorityOperation,
        monthly_iva: bool,
    ) -> None:
        profile = _profile(
            iva=ModeloIVAProfile(
                tax_territory=M303TaxTerritory.from_registry("common_regime"),
                regime_composition=M303RegimeComposition.from_registry("general"),
                redeme_enrolled=monthly_iva,
                cash_accounting_regime_enrolled=False,
                voluntary_sii_enrolled=False,
                hydrocarbon_deposit_advance_payment_deduction_entitled=False,
            ),
        )
        supported_years = published_supported_filing_years()
        assert supported_years is not None

        for filing_year in supported_years.years:
            expected = []
            for modelo, revision, window in _engine(operation).deadline_windows(filing_year):
                # Qualified windows (currently M210 resultado/tipo-renta variants)
                # resolve only after calculation and are intentionally absent from
                # the pre-calculation schedule. Every unqualified authored window,
                # periodic or annual, belongs in this fleet comparison.
                if window.resultado_scope is not None or window.tipo_renta_scope is not None:
                    continue
                coordinate = deadline_semantic_coordinate(modelo, window.period, None, None)

                schedule_applies = not revision.filing_schedules or bool(
                    applicable_filing_schedules(
                        revision,
                        profile,
                        period=window.period.registry_token,
                    ),
                )
                conditions_apply = (
                    evaluate_profile_conditions(
                        window.applicability_conditions,
                        profile,
                        mode=window.applicability_condition_mode,
                    )
                    is not None
                )
                if schedule_applies and conditions_apply:
                    expected.append(coordinate)

            schedule = _engine(operation).compute(profile, filing_year, today=date(filing_year, 1, 1))
            actual = [
                deadline_semantic_coordinate(item.modelo, item.period, None, None) for item in schedule.obligations
            ]

            _assert_exact_once(actual, expected)

    def test_registry_condition_can_add_rental_withholding_deadline(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(pays_rent_with_retencion=True), _YEAR, today=date(_YEAR, 1, 1))

        assert [obligation.modelo for obligation in schedule.obligations if obligation.modelo == "115"] == [
            "115",
            "115",
            "115",
            "115",
        ]

    def test_registry_condition_can_add_capital_income_withholding_deadline(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(
            _profile(pays_capital_income_with_retencion=True),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )

        assert [obligation.modelo for obligation in schedule.obligations if obligation.modelo == "123"] == [
            "123",
            "123",
            "123",
            "123",
        ]

    def test_registry_condition_can_add_objective_estimation_deadline(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        schedule = _engine(operation).compute(
            _profile(irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva")),
            _YEAR,
            today=date(_YEAR, 1, 1),
        )

        assert [obligation.modelo for obligation in schedule.obligations if obligation.modelo == "131"] == [
            "131",
            "131",
            "131",
            "131",
        ]

    def test_modelo_130_first_quarter_window_comes_from_registry_data(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        year = _M130_Q1_CALENDAR_EXERCISE
        schedule = _engine(operation).compute(_profile(), year, today=date(year, 1, 1))
        q1 = next(o for o in schedule.obligations if o.modelo == "130" and o.period == _period(year, "1T"))

        assert q1.opens_on == date(year, 4, 1)
        assert q1.closes_on == date(year, 4, 20)
        assert q1.payment_cutoff_on == date(year, 4, 15)
        assert "rd-439-2007:art-110" in q1.boe_references

    def test_modelo_130_calendar_windows_cover_same_year_carry_chain(self, operation: PinnedAuthorityOperation) -> None:
        """M130 deadlines are present so local filing can seed later quarters.

        External authority: AEAT Calendario del contribuyente 2025 lists
        Modelos 130/131 quarterly presentation windows as April 1-21,
        July 1-21, and October 1-20, with direct debit cutoffs April 15,
        July 16, and October 15. The 2026 calendar lists the 2025 fourth
        quarter window as January 1-30, with direct debit through January 27.
        """
        year = _M130_CARRY_CHAIN_CALENDAR_EXERCISE
        schedule = _engine(operation).compute(_profile(), year, today=date(year + 1, 6, 29))
        rows = {
            obligation.period.registry_token: (
                obligation.opens_on,
                obligation.closes_on,
                obligation.payment_cutoff_on,
                obligation.status,
            )
            for obligation in schedule.obligations
            if obligation.modelo == "130"
        }

        assert rows == {
            "1T": (date(year, 4, 1), date(year, 4, 21), date(year, 4, 15), ObligationStatus.OVERDUE),
            "2T": (date(year, 7, 1), date(year, 7, 21), date(year, 7, 16), ObligationStatus.OVERDUE),
            "3T": (date(year, 10, 1), date(year, 10, 20), date(year, 10, 15), ObligationStatus.OVERDUE),
            "4T": (date(year + 1, 1, 1), date(year + 1, 1, 30), date(year + 1, 1, 27), ObligationStatus.OVERDUE),
        }

    def test_obligations_sorted_by_close_date(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))
        closes = [o.closes_on for o in schedule.obligations]
        assert closes == sorted(closes)


class TestPreRegistrationObligationGate:
    """The deadline engine must not invent pre-registration obligations.

    A registrant running the backlog must not be shown overdue IVA quarters
    of an earlier exercise — obligations from before
    they had any economic activity. With ``activity_start_date`` set,
    the engine suppresses every window that closes before the alta;
    with it unset, behaviour is unchanged.
    """

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_registrant_after_the_exercise_has_no_iva_obligations_for_it(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        """A profile registered the following year owes no quarterly return for the exercise.

        Computing the schedule for a taxpayer whose censo alta is March 1
        of the following year must drop every Modelo 303 window — all four
        quarters close before the alta date."""

        alta = date(filing_year + 1, 3, 1)
        profile = _profile(activity_start_date=alta)
        schedule = _engine(operation).compute(profile, filing_year, today=date(filing_year + 1, 5, 21))

        assert all(o.modelo != "303" for o in schedule.obligations), (
            f"a {alta} registrant was shown a {filing_year} IVA quarter that closed before their censo alta"
        )
        assert all(o.closes_on >= alta for o in schedule.obligations), (
            "an obligation window closing before the alta survived the gate"
        )

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_unset_activity_start_date_keeps_the_full_schedule(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        """A profile with no alta date keeps the full schedule.

        The gate is opt-in: when ``activity_start_date`` is ``None`` no
        window is suppressed, so the schedule still carries the
        four quarterly Modelo 303 obligations."""

        profile = _profile()
        assert profile.activity_start_date is None
        schedule = _engine(operation).compute(profile, filing_year, today=date(filing_year + 1, 5, 21))

        iva_quarters = sorted((o.period for o in schedule.obligations if o.modelo == "303"), key=lambda p: p.code)
        assert iva_quarters == [_period(filing_year, code) for code in ("1T", "2T", "3T", "4T")]

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_alta_inside_the_exercise_keeps_only_post_alta_quarters(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        """A mid-year alta keeps only the windows closing on or after it.

        A taxpayer who registered on September 1 owes the Q3 return (window
        closes in October, after the alta) and Q4, but not Q1 / Q2 —
        those windows closed before they had any activity."""

        profile = _profile(activity_start_date=date(filing_year, 9, 1))
        schedule = _engine(operation).compute(profile, filing_year, today=date(filing_year + 1, 5, 21))

        iva_quarters = sorted((o.period for o in schedule.obligations if o.modelo == "303"), key=lambda p: p.code)
        assert iva_quarters == [_period(filing_year, "3T"), _period(filing_year, "4T")]


class TestStatusTransitions:
    def _find_q1(self, schedule: Schedule) -> ModeloDeadline:
        return next(o for o in schedule.obligations if o.period == _period(_YEAR, "1T"))

    def test_q1_status_transitions(self, operation: PinnedAuthorityOperation) -> None:
        close = self._find_q1(_engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))).adjusted_closes_on
        cases = (
            (close + timedelta(days=1), ObligationStatus.OVERDUE),
            (close, ObligationStatus.DUE_TODAY),
            (close - timedelta(days=DEFAULT_DUE_SOON_DAYS), ObligationStatus.DUE_SOON),
            (date(_YEAR, 1, 1), ObligationStatus.UPCOMING),
        )

        for today, expected_status in cases:
            schedule = _engine(operation).compute(_profile(), _YEAR, today=today)
            assert self._find_q1(schedule).status == expected_status, today


class TestNextDeadline:
    def test_returns_earliest_non_overdue(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))
        result = next_deadline(schedule, today=date(_YEAR, 1, 1))
        assert result is not None
        # next_deadline returns the obligation with the earliest closing date
        # that is not yet overdue on the reference day.
        earliest_close = min(o.closes_on for o in schedule.obligations)
        assert result.closes_on == earliest_close

    def test_returns_none_when_all_overdue(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))
        result = next_deadline(schedule, today=date(2999, 1, 1))
        assert result is None


class TestRegistryApplicability:
    def test_applies_to_uses_registry_conditions(self, operation: PinnedAuthorityOperation) -> None:
        assert applies_to(_profile(), "130", operation=operation) is True
        assert (
            applies_to(_profile(art109_activity_income_withholding_ge_70pct=True), "130", operation=operation) is False
        )
        assert applies_to(_profile(), "111", operation=operation) is False
        assert applies_to(_profile(has_employees=True), "111", operation=operation) is True
        assert applies_to(_profile(pays_professionals_with_retencion=True), "111", operation=operation) is True
        assert applies_to(_profile(), "115", operation=operation) is False
        assert applies_to(_profile(pays_rent_with_retencion=True), "115", operation=operation) is True
        assert applies_to(_profile(), "123", operation=operation) is False
        assert applies_to(_profile(pays_capital_income_with_retencion=True), "123", operation=operation) is True
        assert applies_to(_profile(), "131", operation=operation) is False
        assert (
            applies_to(
                _profile(irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva")),
                "131",
                operation=operation,
            )
            is True
        )

    def test_explain_uses_registry_condition_text(self, operation: PinnedAuthorityOperation) -> None:
        text = explain(_profile(), "130", operation=operation)
        assert "estimacion directa" in text

    def test_unknown_modelo_raises(self, operation: PinnedAuthorityOperation) -> None:
        # The benign no-windows fault is the narrow NoDeadlineWindowsError
        # subtype so callers can degrade gracefully around it. The refusal
        # carries its registered key and the modelo as a machine fact; the
        # absence assertion on str(exc) is in test_engine_refusal_contract.
        with pytest.raises(NoDeadlineWindowsError) as excinfo:
            explain(_profile(), "999", operation=operation)

        assert excinfo.value.context is not None
        assert excinfo.value.context["modelo"] == "999"


class TestAnnualFilingWindows:
    """The IRPF Renta and IVA/informative annual filing windows must be
    registered so they resolve through the deadline engine.

    Grounding for the IRPF dates:

    * Orden HAC/277/2026, art. 7 — IRPF ejercicio 2025: plazo general
      8 de abril a 30 de junio de 2026; domiciliacion hasta el 25 de
      junio de 2026.
    * Orden HAC/265/2024, art. 8 — IRPF ejercicio 2023: plazo general
      3 de abril a 1 de julio de 2024; domiciliacion hasta el 26 de
      junio de 2024.
    """

    @pytest.mark.parametrize(
        ("filing_year", "legal_ref", "opens_on", "closes_on", "payment_cutoff_on"), _RENTA_CAMPAIGNS
    )
    def test_modelo_100_window_resolves_for_each_grounded_renta_campaign(
        self,
        operation: PinnedAuthorityOperation,
        filing_year: int,
        legal_ref: str,
        opens_on: date,
        closes_on: date,
        payment_cutoff_on: date,
    ) -> None:
        windows = [
            window for code, _revision, window in _engine(operation).deadline_windows(filing_year) if code == "100"
        ]
        assert len(windows) == 1
        window = windows[0]
        assert window.id == f"modelo-100-{filing_year}-0a"
        assert window.period_kind == "annual"
        assert window.opens_on == opens_on
        assert window.closes_on == closes_on
        assert window.payment_cutoff_on == payment_cutoff_on
        assert legal_ref in window.legal_refs

    @pytest.mark.parametrize(
        ("filing_year", "_legal_ref", "opens_on", "closes_on", "payment_cutoff_on"), _RENTA_CAMPAIGNS
    )
    def test_modelo_100_tax_year_schedule_carries_its_following_campaign_window(
        self,
        operation: PinnedAuthorityOperation,
        filing_year: int,
        _legal_ref: str,
        opens_on: date,
        closes_on: date,
        payment_cutoff_on: date,
    ) -> None:
        schedule = _engine(operation).compute(_profile(), filing_year, today=opens_on)

        obligation = next(
            item for item in schedule.obligations if item.modelo == "100" and item.period == _period(filing_year, "0A")
        )

        assert (obligation.opens_on, obligation.closes_on, obligation.payment_cutoff_on) == (
            opens_on,
            closes_on,
            payment_cutoff_on,
        )

    def test_modelo_100_explain_no_longer_errors(self, operation: PinnedAuthorityOperation) -> None:
        engine = _engine(operation)
        for filing_year, *_ in _RENTA_CAMPAIGN_ROWS:
            assert engine.explain(_profile(), "100", year=filing_year)

    def test_modelo_303_quarterly_windows_resolve(self, operation: PinnedAuthorityOperation) -> None:
        for year in _SUPPORTED_YEARS:
            quarterly_periods = sorted(
                (
                    window.period
                    for code, _revision, window in _engine(operation).deadline_windows(year)
                    if code == "303" and window.period_kind == "quarterly"
                ),
                key=lambda p: p.code,
            )
            assert quarterly_periods == [
                _period(year, "1T"),
                _period(year, "2T"),
                _period(year, "3T"),
                _period(year, "4T"),
            ]
            # SII-enrolled monthly windows also appear; assert they are present as a
            # regression guard.
            monthly_periods = sorted(
                (
                    window.period
                    for code, _revision, window in _engine(operation).deadline_windows(year)
                    if code == "303" and window.period_kind == "monthly"
                ),
                key=lambda p: p.code,
            )
            assert len(monthly_periods) > 0, f"M303 monthly windows absent for {year}"

    @pytest.mark.parametrize("year", _SUPPORTED_YEARS)
    def test_modelo_303_january_window_closes_on_the_last_day_of_february(
        self, operation: PinnedAuthorityOperation, year: int
    ) -> None:
        january = next(
            window
            for code, _revision, window in _engine(operation).deadline_windows(year)
            if code == "303" and window.period == _period(year, "01")
        )
        february_end = date(year, 2, calendar.monthrange(year, 2)[1])
        # A close on a Saturday or Sunday moves to the Monday after it.
        weekend_shift = 7 - february_end.weekday() if february_end.weekday() >= 5 else 0
        shifted_close = february_end + timedelta(days=weekend_shift)
        anexo_day = date(year, 2, 24 if calendar.isleap(year) else 23)

        assert january.closes_on == shifted_close
        assert january.payment_cutoff_on is not None
        assert anexo_day <= january.payment_cutoff_on <= january.closes_on

    def test_modelo_347_annual_window_resolves(self, operation: PinnedAuthorityOperation) -> None:
        for year in _SUPPORTED_YEARS:
            windows = [window for code, _revision, window in _engine(operation).deadline_windows(year) if code == "347"]
            assert [window.period for window in windows] == [_period(year, "0A")]
            # The last day of February of the following year, or the Monday after it when
            # that day is a Saturday or Sunday.
            february_end = date(year + 1, 2, calendar.monthrange(year + 1, 2)[1])
            weekend_shift = 7 - february_end.weekday() if february_end.weekday() >= 5 else 0
            assert windows[0].closes_on in {february_end, february_end + timedelta(days=weekend_shift)}

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_modelo_180_january_window_resolves_under_its_tax_year(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        opens_on = date(filing_year + 1, 1, 1)
        closes_on = date(filing_year + 1, 1, 31)
        schedule = _engine(operation).compute(_profile(), filing_year, today=opens_on)

        obligation = next(
            item for item in schedule.obligations if item.modelo == "180" and item.period == _period(filing_year, "0A")
        )

        assert obligation.opens_on == opens_on
        assert obligation.closes_on == closes_on


class TestEnginePurity:
    def test_compute_does_not_mutate_profile(self, operation: PinnedAuthorityOperation) -> None:
        profile = _profile()
        original = profile.model_dump()
        _engine(operation).compute(profile, _YEAR, today=date(_YEAR, 1, 1))
        assert profile.model_dump() == original

    def test_compute_is_deterministic_modulo_generated_at(self, operation: PinnedAuthorityOperation) -> None:
        engine = _engine(operation)
        profile = _profile()
        a = engine.compute(profile, _YEAR, today=date(_YEAR, 1, 1))
        b = engine.compute(profile, _YEAR, today=date(_YEAR, 1, 1))
        assert a.obligations == b.obligations
        assert a.profile == b.profile
        assert a.year == b.year


class TestComputeFailures:
    def test_a_year_far_below_the_support_envelope_is_scheduled_from_the_nearest_edition(
        self, operation: PinnedAuthorityOperation
    ) -> None:
        # The support envelope never binds a schedule: a year without its own
        # edition is dated from the nearest edition's window rule, however far
        # below the floor it lies.
        schedule = _engine(operation).compute(
            _profile(), FOUR_DIGIT_YEAR_FIRST, today=date(FOUR_DIGIT_YEAR_FIRST, 1, 1)
        )
        assert schedule.year == FOUR_DIGIT_YEAR_FIRST
        assert schedule.obligations
        assert {obligation.period.filing_year for obligation in schedule.obligations} == {FOUR_DIGIT_YEAR_FIRST}

    def test_negative_due_soon_days_rejected(self) -> None:
        with (
            pytest.raises(DeadlineValidationError, match=r"due_soon_days must be >= 0"),
            bundled_indexed_authority().operation() as operation,
        ):
            DeadlineEngine(due_soon_days=-1, authority=operation)


class TestScheduleRoundTrip:
    def test_full_round_trip(self, operation: PinnedAuthorityOperation) -> None:
        schedule = _engine(operation).compute(_profile(), _YEAR, today=date(_YEAR, 1, 1))
        restored = load_governed_model_json(Schedule, schedule.model_dump_json(), authority=operation)
        assert restored == schedule


# Modelo 115 owes its quarterly windows only to a taxpayer who pays urban rent
# subject to retención, a fact a window condition reads, so it separates an
# answered "yes" from an unanswered question.
_RENT_WITHHOLDING_MODELO = "115"
_RECARGO_LEGAL_REF = "ley-58-2003:art-27.2"


def _statutory_recargo_pct(pattern: str) -> Decimal:
    """Read one Art. 27.2 LGT surcharge percentage from the provision's own text."""
    return Decimal(legal_text_match(_RECARGO_LEGAL_REF, pattern).group(1))


class TestTargetObligation:
    """One exact filing target keeps its obligation after its window closes.

    Ley 58/2003 art. 27.1 defines the recargo as an accessory charge on a
    return presented "fuera de plazo"; it presupposes the late return rather
    than extinguishing the duty to present it.
    """

    @staticmethod
    def _rent_quarter(operation: PinnedAuthorityOperation, filing_year: int, *, today: date) -> ModeloDeadline:
        """Return the declared rent-withholding payer's first-quarter target obligation on ``today``."""
        target = DeadlineEngine(authority=operation).target_obligation(
            _profile(pays_rent_with_retencion=True),
            modelo=_RENT_WITHHOLDING_MODELO,
            period=_period(filing_year, "1T"),
            today=today,
        )
        assert target is not None
        return target

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_an_open_target_carries_no_recargo(self, operation: PinnedAuthorityOperation, filing_year: int) -> None:
        upcoming = self._rent_quarter(operation, filing_year, today=date(filing_year, 1, 1))
        assert upcoming.period == _period(filing_year, "1T")
        assert upcoming.status is not ObligationStatus.OVERDUE
        assert upcoming.recovery is None

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_a_closed_window_keeps_the_obligation_with_the_first_recargo_band(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        close = self._rent_quarter(operation, filing_year, today=date(filing_year, 1, 1)).adjusted_closes_on
        late = self._rent_quarter(operation, filing_year, today=close + timedelta(days=1))
        assert (late.adjusted_closes_on, late.status) == (close, ObligationStatus.OVERDUE)
        assert late.recovery is not None
        assert late.recovery.still_filable is True
        band = late.recovery.recargo_band
        assert band.surcharge_pct == _statutory_recargo_pct(r"porcentaje igual al (\d+) por ciento")
        assert band.interest_applies is False

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_a_target_over_twelve_months_late_serves_the_final_band_like_the_schedule(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        close = self._rent_quarter(operation, filing_year, today=date(filing_year, 1, 1)).adjusted_closes_on
        long_after = date(close.year + 2, close.month, 1)
        stale = self._rent_quarter(operation, filing_year, today=long_after)
        assert stale.recovery is not None
        band = stale.recovery.recargo_band
        assert band.surcharge_pct == _statutory_recargo_pct(r"el recargo sera del (\d+) por ciento")
        assert band.interest_applies is True

        schedule = DeadlineEngine(authority=operation).compute(
            _profile(pays_rent_with_retencion=True), filing_year, today=long_after
        )
        matching = [
            obligation
            for obligation in schedule.obligations
            if obligation.modelo == _RENT_WITHHOLDING_MODELO and obligation.period == stale.period
        ]
        assert matching == [stale]

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_an_unanswered_window_fact_does_not_rule_the_target_out(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        engine = DeadlineEngine(authority=operation)
        profile = _profile()
        assert profile.pays_rent_with_retencion is None
        period = _period(filing_year, "1T")
        today = date(filing_year + 2, 1, 1)

        schedule = engine.compute(profile, filing_year, today=today)
        assert all(obligation.modelo != _RENT_WITHHOLDING_MODELO for obligation in schedule.obligations)

        target = engine.target_obligation(profile, modelo=_RENT_WITHHOLDING_MODELO, period=period, today=today)
        assert target is not None
        assert target.period == period
        assert target.status is ObligationStatus.OVERDUE

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_a_declared_no_rules_the_target_out(self, operation: PinnedAuthorityOperation, filing_year: int) -> None:
        engine = DeadlineEngine(authority=operation)
        target = engine.target_obligation(
            _profile(pays_rent_with_retencion=False),
            modelo=_RENT_WITHHOLDING_MODELO,
            period=_period(filing_year, "1T"),
            today=date(filing_year + 2, 1, 1),
        )
        assert target is None

    @pytest.mark.parametrize("filing_year", _SUPPORTED_YEARS)
    def test_an_unselected_filing_schedule_rules_the_target_out(
        self, operation: PinnedAuthorityOperation, filing_year: int
    ) -> None:
        """A cadence the profile has not chosen selects no period; answering it is a readiness requirement."""
        engine = DeadlineEngine(authority=operation)
        target = engine.target_obligation(
            _profile(pays_rent_with_retencion=True, enrollment=ModeloEnrollment(large_company=None)),
            modelo=_RENT_WITHHOLDING_MODELO,
            period=_period(filing_year, "1T"),
            today=date(filing_year + 2, 1, 1),
        )
        assert target is None

    def test_duplicate_canonical_windows_are_refused(
        self, operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A consumer must not hide an upstream duplicate by choosing its first row."""
        filing_year = _SUPPORTED_YEARS[-1]
        index = indexed_deadline_window_year(operation, filing_year)
        row = next(
            item
            for item in index.dated
            if item[0] == _RENT_WITHHOLDING_MODELO and item[2].period == _period(filing_year, "1T")
        )
        monkeypatch.setitem(
            DEADLINE_WINDOW_INDEX,
            (operation.pin(), filing_year),
            DeadlineWindowYearIndex(dated=(*index.dated, row), projected=index.projected),
        )

        with pytest.raises(ScheduleComputationError) as raised:
            DeadlineEngine(authority=operation).target_obligation(
                _profile(pays_rent_with_retencion=True),
                modelo=_RENT_WITHHOLDING_MODELO,
                period=_period(filing_year, "1T"),
                today=date(filing_year, 1, 1),
            )

        assert str(raised.value) == "errors.error.error_deadlines_schedule_computation"
        assert raised.value.context is not None
        assert raised.value.context["registry_stage"] == "target_obligation"
        assert raised.value.context["match_count"] == 2
