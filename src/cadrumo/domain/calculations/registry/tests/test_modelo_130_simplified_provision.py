"""Modelo 130 box 02 carries the simplified-modality provision of RIRPF art. 30.2.ª.

The instructions for box 02: under the simplified modality "se incluirán en esta casilla los
importes de las amortizaciones, de las provisiones deducibles y de los gastos de difícil
justificación correspondientes al período comprendido entre el primer día del año y el último
día del trimestre, determinados conforme a las especialidades establecidas en el artículo 30 del
Reglamento". Article 30.2.ª sets that provision at 5 per cent of the net income "excluido este
concepto", at most 2.000 euros a year; LIRPF disposición adicional quincuagésima sexta raises the
percentage to 7 per cent for the período impositivo 2023. LIRPF DA 67 raises the general
rate to 10 per cent and the annual cap to 3.000 euros for the 2026 fourth-quarter payment.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from .....core.authority_grade import RegistryAuthorityGrade
from .....core.casilla_id import validated_casilla_id_map
from .....core.period import Period
from .....core.revision_review import RevisionReviewStatus
from .....domain.period import calculation_filing_date
from ..authority import PinnedAuthorityOperation
from ..errors import NoRevisionForPeriodError, RegistryValidationError
from ..formula_runtime import RegistryCalculationResult, calculate_registry_snapshot
from ..formula_runtime_ops import RegistryUnresolvedOutcomeReason
from ..legal import verify_legal_reference
from ..schema_catalogues import RegistryCatalogues
from ..snapshot import check_snapshot_filing_review_tier
from .authored_editions import filing_year_envelope, revision_serving_period
from .published_authority import published_legal_reference

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("operation")]

# LIRPF disposición adicional quincuagésima sexta raises the percentage to 7 for the one
# período impositivo its legal declaration is in force for.
_RAISED_RATE_YEAR = published_legal_reference("ley-35-2006:da-56").effective_from.year
_ORDINARY_RATE_YEAR = _RAISED_RATE_YEAR + 1
_MODALITY = "modelo-130-estimacion-directa-modalidad"
_TERRITORIAL_EARNINGS = "modelo-130-rentas-territoriales-art-68-4"
_PRIOR_EXPENSES = "gastos-deducibles-previos"
_PROVISION = "provisiones-gastos-dificil-justificacion"
_SIMPLIFIED = "directa_simplificada"
_NORMAL = "directa_normal"
_ACTIVITY_TOTALS = (
    "neto-positivo-ceuta",
    "neto-positivo-melilla-la-palma",
    "neto-positivo-ordinario",
    "neto-con-signo-territorial",
)


def _calculation(
    operation: PinnedAuthorityOperation,
    *,
    year: int,
    period: str,
    income: str,
    expenses: str,
    modality: str | None = _SIMPLIFIED,
    withholding: str = "0",
    prior_payments: str = "0",
    declare_unresolved: bool = False,
    territorial_earnings: str | None = None,
    territorial_totals: tuple[str, ...] = (),
    ordinary_positive: str | None = None,
    irregular_income: str = "0",
) -> RegistryCalculationResult:
    """Calculate one quarter through the published registry, the way the work calculation does."""
    enum_bindings = {} if modality is None else {_MODALITY: modality}
    if territorial_earnings is not None:
        enum_bindings[_TERRITORIAL_EARNINGS] = territorial_earnings
    return calculate_registry_snapshot(
        operation.reading_snapshot("130", filing_year=year, period=period),
        operation=pinned_operation_for_tests(),
        inputs=validated_casilla_id_map(
            {
                "01": Decimal(income),
                _PRIOR_EXPENSES: Decimal(expenses),
                "06": Decimal(withholding),
                "rendimiento-neto-reducible-art-32-1": Decimal(irregular_income),
            },
            surface="art. 30.2 provision test inputs",
        ),
        date_context={
            "filing_period": calculation_filing_date(Period.from_year_and_code(year, period), authority=operation)
        },
        binding_values={
            "irpf.previous_year_economic_activity_net_income": Decimal("100000"),
            "modelo-130-resultados-negativos-anteriores": Decimal("0"),
            "modelo-130-pagos-fraccionados-anteriores": Decimal(prior_payments),
            **{
                f"modelo-130-{field}": Decimal(value)
                for field, value in zip(_ACTIVITY_TOTALS, territorial_totals, strict=False)
            },
            **({} if ordinary_positive is None else {"modelo-130-neto-positivo-ordinario": Decimal(ordinary_positive)}),
        },
        enum_binding_values=enum_bindings,
        unresolved_binding_ids=(_MODALITY,) if declare_unresolved else (),
    )


# The cumulative quarters of a simplified-modality autonomo at the ordinary 5 per cent:
#   1T  4.000 -   500 = 3.500 x 5 % = 175  -> box 02   675, box 03 3.325, 20 % = 665,   - 0   - 600   = 65
#   2T  7.500 - 1.200 = 6.300 x 5 % = 315  -> box 02 1.515, box 03 5.985, 20 % = 1.197, - 65  - 1.125 = 7
#   3T  9.500 - 1.500 = 8.000 x 5 % = 400  -> box 02 1.900, box 03 7.600, 20 % = 1.520, - 72  - 1.265 = 183
#   4T 12.000 - 2.400 = 9.600 x 5 % = 480  -> box 02 2.880, box 03 9.120, 20 % = 1.824, - 255 - 1.440 = 129
_SIMPLIFIED_QUARTERS = (
    ("1T", "4000", "500", "600", "0", "175.00", "675.00", "3325.00", "65.00"),
    ("2T", "7500", "1200", "1125", "65", "315.00", "1515.00", "5985.00", "7.00"),
    ("3T", "9500", "1500", "1265", "72", "400.00", "1900.00", "7600.00", "183.00"),
    ("4T", "12000", "2400", "1440", "255", "480.00", "2880.00", "9120.00", "129.00"),
)


@pytest.mark.parametrize(
    ("period", "income", "expenses", "withholding", "prior", "provision", "box_02", "box_03", "box_07"),
    _SIMPLIFIED_QUARTERS,
)
def test_each_simplified_quarter_adds_the_provision_to_box_02(
    *,
    operation: PinnedAuthorityOperation,
    period: str,
    income: str,
    expenses: str,
    withholding: str,
    prior: str,
    provision: str,
    box_02: str,
    box_03: str,
    box_07: str,
) -> None:
    boxes = _calculation(
        operation,
        year=_ORDINARY_RATE_YEAR,
        period=period,
        income=income,
        expenses=expenses,
        withholding=withholding,
        prior_payments=prior,
    ).values

    assert boxes[_PROVISION] == Decimal(provision), boxes
    assert boxes["02"] == Decimal(box_02), boxes
    assert boxes["03"] == Decimal(box_03), boxes
    assert boxes["07"] == Decimal(box_07), boxes


def test_the_annual_cap_binds_the_cumulative_provision(*, operation: PinnedAuthorityOperation) -> None:
    """50.000 - 10.000 = 40.000 x 5 % = 2.000 exactly; 60.000 - 10.000 = 50.000 x 5 % = 2.500, held to 2.000."""
    at_cap = _calculation(operation, year=_ORDINARY_RATE_YEAR, period="3T", income="50000", expenses="10000").values
    above_cap = _calculation(operation, year=_ORDINARY_RATE_YEAR, period="4T", income="60000", expenses="10000").values

    assert at_cap[_PROVISION] == Decimal("2000.00"), at_cap
    assert above_cap[_PROVISION] == Decimal("2000.00"), above_cap
    assert above_cap["02"] == Decimal("12000.00"), above_cap
    assert above_cap["03"] == Decimal("48000.00"), above_cap


def test_a_negative_prior_net_income_has_no_provision(*, operation: PinnedAuthorityOperation) -> None:
    """1.000 - 3.000 = -2.000: there is no positive net income to take 5 per cent of."""
    boxes = _calculation(operation, year=_ORDINARY_RATE_YEAR, period="1T", income="1000", expenses="3000").values

    assert boxes[_PROVISION] == Decimal("0.00"), boxes
    assert boxes["02"] == Decimal("3000.00"), boxes
    assert boxes["03"] == Decimal("-2000.00"), boxes
    assert boxes["04"] == Decimal("0.00"), boxes


@pytest.mark.parametrize(
    ("year", "period"),
    tuple((year, period) for year in filing_year_envelope().years for period in ("1T", "4T")),
)
def test_the_general_percentage_matches_the_filing_period(
    *, operation: PinnedAuthorityOperation, year: int, period: str
) -> None:
    late_rule_quarter = year == operation.legal_reference("ley-35-2006:da-67").effective_from.year and period == "4T"
    if year == _RAISED_RATE_YEAR:
        expected = Decimal("245.00")
    elif late_rule_quarter:
        expected = Decimal("350.00")
    else:
        expected = Decimal("175.00")

    boxes = _calculation(
        operation,
        year=year,
        period=period,
        income="4000",
        expenses="500",
        territorial_earnings="no" if late_rule_quarter else None,
        ordinary_positive="3500" if late_rule_quarter else None,
    ).values

    assert boxes[_PROVISION] == expected, boxes
    assert boxes["02"] == Decimal("500.00") + expected, boxes


@pytest.mark.parametrize(
    ("year_offset", "period", "income", "provision", "box_02"),
    (
        (0, "3T", "30000", "1000.00", "11000.00"),
        (0, "3T", "60000", "2000.00", "12000.00"),
        (0, "4T", "30000", "2000.00", "12000.00"),
        (0, "4T", "60000", "3000.00", "13000.00"),
        (1, "4T", "30000", "1000.00", "11000.00"),
        (1, "4T", "60000", "2000.00", "12000.00"),
    ),
)
def test_da_67_changes_the_general_rate_and_cap_only_for_the_fourth_quarter_payment(
    *,
    operation: PinnedAuthorityOperation,
    year_offset: int,
    period: str,
    income: str,
    provision: str,
    box_02: str,
) -> None:
    year = operation.legal_reference("ley-35-2006:da-67").effective_from.year + year_offset
    boxes = _calculation(
        operation,
        year=year,
        period=period,
        income=income,
        expenses="10000",
        territorial_earnings="no" if year_offset == 0 and period == "4T" else None,
        ordinary_positive=str(Decimal(income) - Decimal("10000")) if year_offset == 0 and period == "4T" else None,
    ).values

    assert boxes[_PROVISION] == Decimal(provision), boxes
    assert boxes["02"] == Decimal(box_02), boxes


@pytest.mark.parametrize("territorial_earnings", (None, "si", "no"))
def test_da_67_leaves_the_payment_open_without_a_supported_territorial_split(
    *, operation: PinnedAuthorityOperation, territorial_earnings: str | None
) -> None:
    year = operation.legal_reference("ley-35-2006:da-67").effective_from.year
    result = _calculation(
        operation, year=year, period="4T", income="30000", expenses="10000", territorial_earnings=territorial_earnings
    )

    assert {_PROVISION, "02", "03", "04", "19"}.isdisjoint(result.values)
    if territorial_earnings == "si":
        assert any(
            row.casilla_id == _PROVISION
            and row.reason is RegistryUnresolvedOutcomeReason.M130_TERRITORIAL_PROVISION_EVIDENCE_UNAVAILABLE
            for row in result.unresolved_outcomes
        )


@pytest.mark.parametrize(
    ("income", "expenses", "positive", "expected"),
    (
        ("30000", "10000", "25000", ("2500", "12500", "17500", "3500")),
        ("10000", "15000", "4000", ("400", "15400", "-5400", "0")),
        ("10000", "15000", "0", ("0", "15000", "-5000", "0")),
    ),
)
def test_ordinary_q4_provision_uses_profitable_activities_even_with_ordinary_losses(
    *, operation: PinnedAuthorityOperation, income: str, expenses: str, positive: str, expected: tuple[str, ...]
) -> None:
    result = _calculation(
        operation,
        year=operation.legal_reference("ley-35-2006:da-67").effective_from.year,
        period="4T",
        income=income,
        expenses=expenses,
        territorial_earnings="no",
        ordinary_positive=positive,
    )
    assert tuple(result.values[box] for box in (_PROVISION, "02", "03", "04")) == tuple(map(Decimal, expected))


@pytest.mark.parametrize(
    ("income", "expenses", "territorial_totals", "irregular_income", "expected"),
    (
        ("22000", "10000", ("12000", "0", "0", "12000"), "0", ("1800", "11800", "10200", "816")),
        ("60000", "10000", ("50000", "0", "0", "50000"), "0", ("3000", "13000", "47000", "3760")),
        ("22000", "10000", ("0", "12000", "0", "12000"), "0", ("1200", "11200", "10800", "864")),
        ("30000", "10000", ("0", "10000", "10000", "10000"), "0", ("2000.00", "12000", "18000", "2520")),
        ("35000", "10000", ("20000", "5000", "0", "25000"), "0", ("3000", "13000", "22000", "1760")),
        ("30000", "10000", ("10000", "0", "10000", "10000"), "0", ("2500", "12500", "17500", "2480")),
        ("35000", "10000", ("10000", "0", "15000", "10000"), "0", ("3000", "13000", "22000", "3380")),
        ("40000", "10000", ("20000", "0", "10000", "20000"), "0", ("3000", "13000", "27000", None)),
        ("16000", "10000", ("12000", "0", "0", "12000"), "0", ("1800", "11800", "4200", None)),
        ("16000", "10000", ("12000", "0", "0", "6000"), "0", ("1800", "11800", "4200", "336")),
        ("10000", "12000", ("5000", "0", "0", "5000"), "0", ("750", "12750", "-2750", "0")),
        ("30000", "10000", ("10000", "0", "10000", "10000"), "1000", ("2500", "12500", "17200", None)),
    ),
    ids=(
        "ceuta",
        "ceuta-cap",
        "qualifying-la-palma-or-melilla",
        "qualifying-la-palma-and-ordinary",
        "ceuta-and-melilla-share-cap-and-payment-rate",
        "mixed-under-cap",
        "mixed-exactly-at-cap",
        "mixed-cap-allocation-unknown",
        "ordinary-loss-positive-box-03",
        "losses-at-the-same-payment-rate",
        "mixed-negative-box-03",
        "mixed-reduction-allocation-unknown",
    ),
)
def test_da_67_resolves_only_the_supported_territorial_figures(
    *,
    operation: PinnedAuthorityOperation,
    income: str,
    expenses: str,
    territorial_totals: tuple[str, ...],
    irregular_income: str,
    expected: tuple[str | None, ...],
) -> None:
    result = _calculation(
        operation,
        year=operation.legal_reference("ley-35-2006:da-67").effective_from.year,
        period="4T",
        income=income,
        expenses=expenses,
        territorial_earnings="detalle",
        territorial_totals=territorial_totals,
        irregular_income=irregular_income,
    )

    assert tuple(result.values.get(box) for box in (_PROVISION, "02", "03", "04")) == tuple(
        Decimal(amount) if amount is not None else None for amount in expected
    )
    provision = next(row for row in result.entries if row.target_casilla_id == _PROVISION)
    assert {"ley-35-2006:da-64", "ley-35-2006:da-67"} <= set(provision.legal_refs)
    assert {"boe-lirpf-da-64-2026", "boe-lirpf-da-67-2026", "aeat-estimacion-directa-simplificada-2026"} <= set(
        provision.source_refs
    )
    if expected[-1] is None:
        (unresolved,) = result.unresolved_outcomes
        assert unresolved.casilla_id == "04"
        assert unresolved.reason is RegistryUnresolvedOutcomeReason.M130_TERRITORIAL_PAYMENT_ALLOCATION_UNRESOLVED
        assert "19" not in result.values


@pytest.mark.parametrize(
    ("statement", "totals", "expected"),
    (
        ("no", (), "4000"),
        ("detalle", ("0", "20000", "0", "20000"), "1600"),
        ("detalle", ("0", "10000", "10000", "10000"), "2800"),
        ("detalle", ("0", "22000", "0", "22000"), None),
        ("no", ("10000", "0", "10000", "10000"), None),
        (None, (), None),
    ),
)
def test_normal_q4_uses_the_applicable_payment_rate_without_a_simplified_provision(
    *, operation: PinnedAuthorityOperation, statement: str | None, totals: tuple[str, ...], expected: str | None
) -> None:
    result = _calculation(
        operation,
        year=operation.legal_reference("ley-35-2006:da-67").effective_from.year,
        period="4T",
        income="30000",
        expenses="10000",
        modality=_NORMAL,
        territorial_earnings=statement,
        territorial_totals=totals,
    )
    assert result.values[_PROVISION] == 0
    assert result.values["02"] == 10000
    assert result.values.get("04") == (None if expected is None else Decimal(expected))
    assert ("19" in result.values) is (expected is not None)


@pytest.mark.parametrize("year_offset,period", ((-1, "4T"), (0, "1T"), (0, "2T"), (0, "3T"), (1, "4T"), (2, "4T")))
def test_other_period_authority_excludes_the_q4_edition_and_its_evidence(
    *, operation: PinnedAuthorityOperation, year_offset: int, period: str
) -> None:
    year = operation.legal_reference("ley-35-2006:da-67").effective_from.year + year_offset
    exceptional_year = operation.legal_reference("ley-35-2006:da-67").effective_from.year
    ordinary_revision = revision_serving_period("130", exceptional_year, "3T")
    exceptional_revision = revision_serving_period("130", exceptional_year, "4T")
    snapshot = operation.reading_snapshot("130", filing_year=year, period=period)
    assert snapshot.revision.id == ordinary_revision.id
    assert {"ley-35-2006:da-64", "ley-35-2006:da-67", "ley-35-2006:da-57-2026"}.isdisjoint(snapshot.legal)
    assert {"boe-lirpf-da-64-2026", "boe-lirpf-da-67-2026", "boe-lirpf-da-57-2026"}.isdisjoint(snapshot.sources)
    assert _TERRITORIAL_EARNINGS not in {binding.id for binding in snapshot.revision.bindings}
    assert snapshot.effective_authority_grade is RegistryAuthorityGrade.FILING
    with pytest.raises(NoRevisionForPeriodError):
        operation.snapshot("130", filing_year=year, period=period, revision_id=exceptional_revision.id)


def test_q4_authority_calculates_but_refuses_filing_in_the_actual_filing_window(
    *, operation: PinnedAuthorityOperation
) -> None:
    year = operation.legal_reference("ley-35-2006:da-67").effective_from.year
    on = date(year + 1, 1, 20)
    with pytest.raises(NoRevisionForPeriodError):
        operation.reading_snapshot("130", filing_year=year, period="4T", on=date(year, 9, 30))
    snapshot = operation.reading_snapshot("130", filing_year=year, period="4T", on=on)
    assert snapshot.revision.id == revision_serving_period("130", year, "4T").id
    assert snapshot.effective_authority_grade is RegistryAuthorityGrade.CALCULATION
    assert snapshot.revision.review_status is RevisionReviewStatus.PENDING_REVIEW
    for ref_id in ("ley-35-2006:da-64", "ley-35-2006:da-67", "ley-35-2006:da-57-2026"):
        assert snapshot.legal[ref_id].review_status is RevisionReviewStatus.AUTOMATION_REVIEWED
        with pytest.raises(RegistryValidationError, match="requires operator review"):
            verify_legal_reference(snapshot.legal[ref_id], filing_date=on, authority=operation)
    with pytest.raises(RegistryValidationError, match="cannot satisfy the requested 'filing' snapshot authority"):
        operation.snapshot("130", filing_year=year, period="4T", on=on)
    with pytest.raises(RegistryValidationError, match="cannot satisfy the requested 'filing' snapshot authority"):
        operation.snapshot("130", filing_year=year, period="4T", on=on, revision_id=snapshot.revision.id)
    reviewed_by_automation = snapshot.revision.model_copy(
        update={
            "authority_grade": RegistryAuthorityGrade.FILING,
            "review_status": RevisionReviewStatus.AUTOMATION_REVIEWED,
            "reviewed_by": "synthetic-agent-review",
            "reviewed_at": date(year, 12, 31),
        }
    )
    hypothetical_legal_signoff = {
        key: reference.model_copy(
            update={
                "review_status": RevisionReviewStatus.OPERATOR_REVIEWED,
                "reviewed_by": "synthetic-operator",
                "reviewed_at": on,
            }
        )
        for key, reference in snapshot.legal.items()
    }
    catalogues = RegistryCatalogues(legal=hypothetical_legal_signoff, sources=snapshot.sources)
    with pytest.raises(RegistryValidationError, match="requires operator revision review"):
        check_snapshot_filing_review_tier(
            snapshot.modelo,
            reviewed_by_automation,
            catalogues,
            set(snapshot.legal),
            filing_date=on,
            authority=operation,
        )
    reviewed_by_operator = reviewed_by_automation.model_copy(
        update={"review_status": RevisionReviewStatus.OPERATOR_REVIEWED, "reviewed_by": "synthetic-operator"}
    )
    assert (
        check_snapshot_filing_review_tier(
            snapshot.modelo, reviewed_by_operator, catalogues, set(snapshot.legal), filing_date=on, authority=operation
        )
        is RevisionReviewStatus.OPERATOR_REVIEWED
    )


def test_q4_historical_calculation_starts_at_statutory_commencement(*, operation: PinnedAuthorityOperation) -> None:
    effective = operation.legal_reference("ley-35-2006:da-67").effective_from
    before = effective - timedelta(days=1)
    current = operation.reading_snapshot("130", filing_year=effective.year, period="4T")
    with pytest.raises(RegistryValidationError, match="entered into force"):
        operation.reading_snapshot("130", filing_year=effective.year, period="4T", on=before)
    for grade in (RegistryAuthorityGrade.APPLICABILITY, RegistryAuthorityGrade.CALCULATION):
        with pytest.raises(RegistryValidationError, match="entered into force"):
            operation.snapshot(
                "130", filing_year=effective.year, period="4T", on=before, revision_id=current.revision.id, grade=grade
            )
    assert operation.reading_snapshot("130", filing_year=effective.year, period="4T", on=effective) == current


@pytest.mark.parametrize("totals", ((), ("10000", "0", "9000", "10000"), ("9000", "0", "10000", "10000")))
def test_incomplete_or_inconsistent_territorial_earnings_leave_the_provision_unresolved(
    *, operation: PinnedAuthorityOperation, totals: tuple[str, ...]
) -> None:
    result = _calculation(
        operation,
        year=operation.legal_reference("ley-35-2006:da-67").effective_from.year,
        period="4T",
        income="30000",
        expenses="10000",
        territorial_earnings="detalle",
        territorial_totals=totals,
    )

    assert {_PROVISION, "02", "03", "04", "19"}.isdisjoint(result.values)


def test_the_raised_rate_cap_is_still_two_thousand_euros(*, operation: PinnedAuthorityOperation) -> None:
    """40.000 - 10.000 = 30.000 x 7 % = 2.100, held to 2.000."""
    boxes = _calculation(operation, year=_RAISED_RATE_YEAR, period="4T", income="40000", expenses="10000").values

    assert boxes[_PROVISION] == Decimal("2000.00"), boxes


def test_the_normal_modality_has_no_provision(*, operation: PinnedAuthorityOperation) -> None:
    """The normal modality deducts its expenses as they are: box 02 = 500, box 03 = 3.500, 20 % = 700."""
    boxes = _calculation(
        operation, year=_ORDINARY_RATE_YEAR, period="1T", income="4000", expenses="500", modality=_NORMAL
    ).values

    assert boxes[_PROVISION] == Decimal("0.00"), boxes
    assert boxes["02"] == Decimal("500.00"), boxes
    assert boxes["03"] == Decimal("3500.00"), boxes
    assert boxes["04"] == Decimal("700.00"), boxes


@pytest.mark.parametrize("declare_unresolved", (False, True))
def test_an_undeclared_modality_leaves_box_02_unresolved(
    *, operation: PinnedAuthorityOperation, declare_unresolved: bool
) -> None:
    """Without the modality the provision is unknown, so box 02 and everything after it stay unresolved.

    A profile that never recorded its modality supplies no value at all; that is the same unknown
    as a resolver that ran and reported the binding unresolved, never a malformed formula operand.
    """
    boxes = _calculation(
        operation,
        year=_ORDINARY_RATE_YEAR,
        period="1T",
        income="4000",
        expenses="500",
        modality=None,
        declare_unresolved=declare_unresolved,
    ).values

    assert _PROVISION not in boxes, boxes
    assert "02" not in boxes, boxes
    assert "03" not in boxes, boxes
    assert "07" not in boxes, boxes
