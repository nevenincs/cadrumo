"""Verification predicate substance tests."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import pytest

from cadrumo.application.modelo.tests.verification_substance_fixtures import (
    CASILLA_01,
    CASILLA_02,
    CASILLA_07,
    CASILLA_10,
    CASILLA_11,
    CASILLA_14,
    CASILLA_15,
    M200_BIN_APPLIED_CASILLA,
    M200_BIN_CLOSING_CASILLA,
    M200_BIN_GENERATED_CASILLA,
    M200_BIN_OPEN_CASILLA,
    verification_substance_casilla_values,
    workflow_profile,
)
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.errors.error_codes import get_registered_error_code
from ....core.modelo import Modelo
from ....domain.calculations.registry import schema_verification
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.schema_verification import (
    ParsedVerificationPredicate,
    VerificationPredicateDefinition,
    VerificationPredicateOperator,
    parse_verification_predicate_expression,
)
from ....domain.calculations.registry.tests.published_authority import published_revision_definitions
from ....domain.modelos.errors import ModeloError
from ....domain.modelos.verification_report import ModeloVerificationFindingKind
from ..action_errors import ModeloVerificationPredicateMalformedError
from ..verification_predicates import (
    VerificationPredicateRefusal,
    VerificationPredicateRoute,
    evaluate_advisory_predicate_fires,
    evaluate_predicate_expression,
    evaluate_verification_predicates,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

# ---------------------------------------------------------------------------
# contract: unit tests for evaluate_predicate_expression
# ---------------------------------------------------------------------------


def test_nonzero_collection_predicates(authority_operation: PinnedAuthorityOperation) -> None:
    """all_nonzero and any_nonzero evaluate present, zero, and absent casillas explicitly."""
    cases = (
        (
            "all-present-nonzero",
            'all_nonzero(["01", "02"])',
            verification_substance_casilla_values((CASILLA_01, "1000"), (CASILLA_02, "500")),
            True,
        ),
        (
            "all-one-zero",
            'all_nonzero(["01", "02"])',
            verification_substance_casilla_values((CASILLA_01, "1000"), (CASILLA_02, "0")),
            False,
        ),
        (
            "all-one-absent",
            'all_nonzero(["01", "02"])',
            verification_substance_casilla_values((CASILLA_01, "1000")),
            False,
        ),
        (
            "any-one-nonzero",
            'any_nonzero(["01", "02"])',
            verification_substance_casilla_values((CASILLA_01, "0"), (CASILLA_02, "500")),
            True,
        ),
        (
            "any-all-zero",
            'any_nonzero(["01", "02"])',
            verification_substance_casilla_values((CASILLA_01, "0"), (CASILLA_02, "0")),
            False,
        ),
        ("any-all-absent", 'any_nonzero(["01", "02"])', {}, False),
    )

    for case_id, expression, values, expected in cases:
        assert (
            evaluate_predicate_expression(expression, values, workflow_profile(), authority=authority_operation)
            is expected
        ), case_id


def test_predicate_expression_rejects_noncanonical_casilla_id_token(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Predicate casilla references fail instead of reading malformed ids as absent zeroes."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}

    with pytest.raises(ModeloError) as raised:
        evaluate_predicate_expression(
            'all_nonzero(["01", "bad key"])', values, workflow_profile(), authority=authority_operation
        )

    # The refusal carries the offending token as a machine fact; the text is
    # catalogue-rendered, so there is no sentence to match on.
    assert raised.value.context is not None
    assert raised.value.context["casilla_id_canonical"] is False


def test_cap_le_when_positive_passes_when_limited_within_ceiling(authority_operation: PinnedAuthorityOperation) -> None:
    """cap_le_when_positive: passes when ceiling > 0 AND limited ≤ ceiling."""
    values: dict[CasillaId, Decimal] = {CASILLA_11: Decimal("300"), CASILLA_10: Decimal("500")}
    assert (
        evaluate_predicate_expression(
            'cap_le_when_positive(["11", "10"])', values, workflow_profile(), authority=authority_operation
        )
        is True
    )


def test_cap_le_when_positive_fails_when_limited_exceeds_ceiling(authority_operation: PinnedAuthorityOperation) -> None:
    """cap_le_when_positive: fails when ceiling > 0 AND limited > ceiling.

    Predicate case: M131 C11 (resultados negativos anteriores) MUST NOT
    exceed C10 (cuota positiva del trimestre) per AEAT instructions
    "en ningún caso podrá figurar en la casilla 11 un importe superior
    a la cantidad positiva consignada en la casilla 10".
    """
    values: dict[CasillaId, Decimal] = {CASILLA_11: Decimal("750"), CASILLA_10: Decimal("500")}
    assert (
        evaluate_predicate_expression(
            'cap_le_when_positive(["11", "10"])', values, workflow_profile(), authority=authority_operation
        )
        is False
    )


def test_cap_le_when_positive_emits_blocking_rule_finding_for_violated_predicate() -> None:
    """A violated cap_le_when_positive predicate produces a BLOCKING_RULE finding.

    Constructs the exact M130 C15-cap predicate used in the
    registry (modelo-130-c15-cap-by-c14) and runs it through
    evaluate_verification_predicates with a casilla_values map
    where C15 (limited) exceeds C14 (ceiling). The predicate must
    fire with a BLOCKING_RULE finding citing the predicate_id and
    the legal_refs from the registry declaration.
    """
    predicate = VerificationPredicateDefinition(
        id="cap-le-when-positive:c15-cap-by-c14",
        predicate_id="modelo-130-c15-cap-by-c14",
        legal_refs=("rd-439-2007:art-110",),
        expression='cap_le_when_positive(["15", "14"])',
        finding_kind="BLOCKING_RULE",
    )
    # C14 = 1000 (positive ceiling), C15 = 1500 (exceeds cap)
    casilla_values = {CASILLA_14: Decimal("1000"), CASILLA_15: Decimal("1500")}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated"
    assert dict(findings[0].message_facts) == {"predicate_id": "modelo-130-c15-cap-by-c14"}


def test_cap_le_when_positive_emits_no_finding_when_within_cap() -> None:
    """A satisfied cap predicate produces no finding."""
    predicate = VerificationPredicateDefinition(
        id="cap-le-when-positive:c15-cap-by-c14",
        predicate_id="modelo-130-c15-cap-by-c14",
        legal_refs=("rd-439-2007:art-110",),
        expression='cap_le_when_positive(["15", "14"])',
        finding_kind="BLOCKING_RULE",
    )
    # C14 = 1000, C15 = 600 — within cap
    casilla_values = {CASILLA_14: Decimal("1000"), CASILLA_15: Decimal("600")}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), casilla_values, workflow_profile(), operation=operation
        )
    assert findings == []


@pytest.mark.parametrize(
    ("casilla_values", "expected"),
    (
        pytest.param({CASILLA_11: Decimal("0"), CASILLA_10: Decimal("-50")}, True, id="zero-limited-negative-ceiling"),
        pytest.param({CASILLA_11: Decimal("0")}, True, id="zero-limited-missing-ceiling"),
        pytest.param({CASILLA_11: Decimal("750"), CASILLA_10: Decimal("0")}, False, id="positive-limited-zero-ceiling"),
        pytest.param(
            {CASILLA_11: Decimal("750"), CASILLA_10: Decimal("-50")}, False, id="positive-limited-negative-ceiling"
        ),
        pytest.param({CASILLA_11: Decimal("750")}, False, id="positive-limited-missing-ceiling"),
        pytest.param({CASILLA_11: Decimal("500"), CASILLA_10: Decimal("500")}, True, id="exact-ceiling-boundary"),
    ),
)
def test_cap_le_when_positive_admits_no_positive_amount_without_a_positive_ceiling(
    casilla_values: dict[CasillaId, Decimal], expected: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    """cap_le_when_positive: a positive limited amount needs a present, positive ceiling.

    The M131 instructions allow casilla 11 "si en la casilla 10 anterior se
    hubiera obtenido una cantidad positiva" only, so a zero or negative C10
    admits no positive C11, and a C10 that is not known cannot admit one.
    """
    assert (
        evaluate_predicate_expression(
            'cap_le_when_positive(["11", "10"])', casilla_values, workflow_profile(), authority=authority_operation
        )
        is expected
    )


_M200_POSITIVE_APPLICATION_STOCK = 'positive_application_le_present_stock(["DP200014:00547", "00670"])'


@pytest.mark.parametrize(
    ("casilla_values", "expected"),
    (
        pytest.param({}, True, id="omitted-application-and-stock"),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("0")},
            True,
            id="zero-application-with-missing-stock",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("1")},
            False,
            id="positive-application-with-missing-stock",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("1"), M200_BIN_OPEN_CASILLA: Decimal("0")},
            False,
            id="positive-application-with-explicit-zero-stock",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("1"), M200_BIN_OPEN_CASILLA: Decimal("-1")},
            False,
            id="positive-application-with-negative-stock",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("50"), M200_BIN_OPEN_CASILLA: Decimal("100")},
            True,
            id="partial-application",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("100"), M200_BIN_OPEN_CASILLA: Decimal("100")},
            True,
            id="exact-stock-boundary",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("101"), M200_BIN_OPEN_CASILLA: Decimal("100")},
            False,
            id="application-exceeds-stock",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("-1")},
            True,
            id="negative-application-is-not-sign-validated-here",
        ),
        pytest.param(
            {M200_BIN_APPLIED_CASILLA: Decimal("0"), M200_BIN_OPEN_CASILLA: Decimal("-1")},
            True,
            id="zero-application-does-not-validate-stock-sign",
        ),
    ),
)
def test_positive_application_le_present_stock_contract(
    casilla_values: dict[CasillaId, Decimal], expected: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    """Only a positive application requires a present stock no smaller than itself."""
    assert (
        evaluate_predicate_expression(
            _M200_POSITIVE_APPLICATION_STOCK, casilla_values, workflow_profile(), authority=authority_operation
        )
        is expected
    )


def test_positive_application_le_present_stock_emits_block_when_stock_is_absent() -> None:
    """The blocking rule refuses a positive application without a stock operand."""
    predicate = VerificationPredicateDefinition(
        id="positive-application-le-present-stock:compensacion-bin-no-excede-stock-disponible",
        predicate_id="modelo-200-compensacion-bin-no-excede-stock-disponible",
        legal_refs=("ley-27-2014:art-26",),
        expression=_M200_POSITIVE_APPLICATION_STOCK,
        finding_kind="BLOCKING_RULE",
    )
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,),
            {M200_BIN_APPLIED_CASILLA: Decimal("1")},
            workflow_profile(),
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated"
    assert dict(findings[0].message_facts) == {
        "predicate_id": "modelo-200-compensacion-bin-no-excede-stock-disponible",
    }


_APPLICATION_MAXIMUM = 'application_equals_present_maximum(["15", "14"])'


@pytest.mark.parametrize(
    ("casilla_values", "expected"),
    (
        pytest.param({}, False, id="omitted-application-and-maximum"),
        pytest.param({CASILLA_15: Decimal("0")}, False, id="zero-application-missing-maximum"),
        pytest.param({CASILLA_15: Decimal("5")}, False, id="positive-application-missing-maximum"),
        pytest.param({CASILLA_14: Decimal("0")}, True, id="omitted-application-zero-maximum"),
        pytest.param({CASILLA_15: Decimal("0"), CASILLA_14: Decimal("0")}, True, id="zero-application-zero-maximum"),
        pytest.param(
            {CASILLA_15: Decimal("5"), CASILLA_14: Decimal("0")}, False, id="positive-application-zero-maximum"
        ),
        pytest.param({CASILLA_14: Decimal("100")}, False, id="omitted-application-positive-maximum"),
        pytest.param({CASILLA_15: Decimal("99.99"), CASILLA_14: Decimal("100")}, False, id="under-application"),
        pytest.param({CASILLA_15: Decimal("100"), CASILLA_14: Decimal("100.00")}, True, id="exact-maximum"),
        pytest.param({CASILLA_15: Decimal("100.01"), CASILLA_14: Decimal("100")}, False, id="over-application"),
    ),
)
def test_application_equals_present_maximum_contract(
    casilla_values: dict[CasillaId, Decimal], expected: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    """Only an application equal to a present maximum holds; an unknown maximum never does."""
    assert (
        evaluate_predicate_expression(
            _APPLICATION_MAXIMUM, casilla_values, workflow_profile(), authority=authority_operation
        )
        is expected
    )


def _application_maximum_predicate() -> VerificationPredicateDefinition:
    return VerificationPredicateDefinition(
        id="application-equals-present-maximum:test-cuantia-maxima",
        predicate_id="test-cuantia-maxima",
        legal_refs=("ley-35-2006:art-50",),
        expression=_APPLICATION_MAXIMUM,
        finding_kind="BLOCKING_RULE",
    )


def test_application_equals_present_maximum_names_entered_and_required_amounts() -> None:
    """A known maximum the application misses is refused on the application box with both amounts."""
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (_application_maximum_predicate(),),
            {CASILLA_15: Decimal("40"), CASILLA_14: Decimal("100")},
            workflow_profile(),
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].casilla_id == CASILLA_15
    assert findings[0].message_locale_key == "application.modelo.findings.application_not_required_maximum"
    assert dict(findings[0].message_facts) == {
        "predicate_id": "test-cuantia-maxima",
        "box": CASILLA_15,
        "casilla_value": Decimal("40"),
        "computed_value": Decimal("100"),
    }


def test_application_equals_present_maximum_blocks_an_unknown_maximum_as_unresolved() -> None:
    """An absent maximum blocks with its own unresolved finding rather than passing."""
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (_application_maximum_predicate(),),
            {CASILLA_15: Decimal("0")},
            workflow_profile(),
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].casilla_id == CASILLA_15
    assert findings[0].message_locale_key == "application.modelo.findings.required_maximum_unresolved"
    assert dict(findings[0].message_facts) == {"predicate_id": "test-cuantia-maxima", "box": CASILLA_15}


_APPLICATION_ORDER = 'application_order_immaterial(["14", "10", "11"])'


@pytest.mark.parametrize(
    ("casilla_values", "expected"),
    (
        pytest.param({}, True, id="no-stock"),
        pytest.param({CASILLA_10: Decimal("700")}, True, id="one-stock-unknown-capacity"),
        pytest.param({CASILLA_10: Decimal("700"), CASILLA_14: Decimal("100")}, True, id="one-stock-short-capacity"),
        pytest.param(
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("0"), CASILLA_14: Decimal("1")}, True, id="zero-stock"
        ),
        pytest.param({CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100")}, False, id="two-stocks-unknown"),
        pytest.param(
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100"), CASILLA_14: Decimal("0")},
            True,
            id="two-stocks-no-capacity",
        ),
        pytest.param(
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100"), CASILLA_14: Decimal("2799.99")},
            False,
            id="two-stocks-capacity-short-by-a-cent",
        ),
        pytest.param(
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100"), CASILLA_14: Decimal("2800")},
            True,
            id="two-stocks-capacity-covers",
        ),
    ),
)
def test_application_order_immaterial_contract(
    casilla_values: dict[CasillaId, Decimal], expected: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    """The order of the stocks matters only when two are positive and a positive capacity falls short."""
    assert (
        evaluate_predicate_expression(
            _APPLICATION_ORDER, casilla_values, workflow_profile(), authority=authority_operation
        )
        is expected
    )


def _application_order_predicate() -> VerificationPredicateDefinition:
    return VerificationPredicateDefinition(
        id="application-order-immaterial:test-orden",
        predicate_id="test-orden",
        legal_refs=("ley-35-2006:art-49",),
        expression=_APPLICATION_ORDER,
        finding_kind="BLOCKING_RULE",
    )


def test_application_order_names_the_capacity_and_the_pending_total_it_falls_short_of() -> None:
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (_application_order_predicate(),),
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100"), CASILLA_14: Decimal("1000")},
            workflow_profile(),
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].message_locale_key == "application.modelo.findings.application_order_unsettled"
    assert dict(findings[0].message_facts) == {
        "predicate_id": "test-orden",
        "capacity": Decimal("1000"),
        "pending_total": Decimal("2800"),
    }


def test_application_order_with_an_unknown_capacity_blocks_as_unresolved() -> None:
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (_application_order_predicate(),),
            {CASILLA_10: Decimal("700"), CASILLA_11: Decimal("2100")},
            workflow_profile(),
            operation=operation,
        )

    assert len(findings) == 1
    assert findings[0].message_locale_key == "application.modelo.findings.application_order_capacity_unresolved"
    assert dict(findings[0].message_facts) == {"predicate_id": "test-orden", "pending_total": Decimal("2800")}


def test_at_most_one_positive_blocks_only_multiple_positive_casillas(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """at_most_one_positive treats absent, zero, and negative values as non-positive."""

    expression = 'at_most_one_positive(["01", "02", "07"])'
    allowed = verification_substance_casilla_values((CASILLA_01, "1200"), (CASILLA_02, "0"), (CASILLA_07, "-50"))
    violating = verification_substance_casilla_values((CASILLA_01, "1200"), (CASILLA_02, "1"), (CASILLA_07, "0"))

    assert evaluate_predicate_expression(expression, allowed, workflow_profile(), authority=authority_operation) is True
    assert (
        evaluate_predicate_expression(expression, violating, workflow_profile(), authority=authority_operation) is False
    )


def test_at_most_one_positive_emits_blocking_rule_finding() -> None:
    """A violated at_most_one_positive predicate produces a BLOCKING_RULE finding."""

    predicate = VerificationPredicateDefinition(
        id="at-most-one-positive:test-at-most-one-positive",
        predicate_id="test-at-most-one-positive",
        legal_refs=("ley-27-2014:art-40-3",),
        expression='at_most_one_positive(["01", "02"])',
        finding_kind="BLOCKING_RULE",
    )
    values = verification_substance_casilla_values((CASILLA_01, "1200"), (CASILLA_02, "800"))

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates((predicate,), values, workflow_profile(), operation=operation)

    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated"
    assert dict(findings[0].message_facts) == {"predicate_id": "test-at-most-one-positive"}


# ---------------------------------------------------------------------------
# contract: roll_forward_balances carry-forward continuity predicate (IS-2)
#
# The Modelo 200 BIN closing-stock roll-forward:
#   00671 (closing total pendiente) == 00670 (opening, bound)
#                                       − DP200014:00547 (applied)
#                                       + max(0, −DP200014:00552) (BIN generated)
# Expected values are derived from that AEAT roll-forward rule, NOT from the
# predicate formula under test.
# ---------------------------------------------------------------------------

_BIN_ROLL_FORWARD = 'roll_forward_balances(["00671", "00670", "DP200014:00547", "DP200014:00552"])'


def test_roll_forward_balances_core_cases(authority_operation: PinnedAuthorityOperation) -> None:
    """The BIN roll-forward predicate distinguishes continuous filings from dropped stock."""
    cases = (
        (
            "reconciles",
            verification_substance_casilla_values(
                (M200_BIN_OPEN_CASILLA, "10000"),
                (M200_BIN_APPLIED_CASILLA, "3000"),
                (M200_BIN_GENERATED_CASILLA, "5000"),
                (M200_BIN_CLOSING_CASILLA, "7000"),
            ),
            True,
            False,
        ),
        (
            "dropped-closing",
            verification_substance_casilla_values(
                (M200_BIN_OPEN_CASILLA, "10000"),
                (M200_BIN_APPLIED_CASILLA, "3000"),
                (M200_BIN_GENERATED_CASILLA, "5000"),
                (M200_BIN_CLOSING_CASILLA, "0"),
            ),
            False,
            True,
        ),
        (
            "legitimate-zero-closing",
            verification_substance_casilla_values(
                (M200_BIN_OPEN_CASILLA, "3000"),
                (M200_BIN_APPLIED_CASILLA, "3000"),
                (M200_BIN_GENERATED_CASILLA, "8000"),
                (M200_BIN_CLOSING_CASILLA, "0"),
            ),
            True,
            False,
        ),
        (
            "generated-loss-added",
            verification_substance_casilla_values(
                (M200_BIN_OPEN_CASILLA, "5000"),
                (M200_BIN_APPLIED_CASILLA, "2000"),
                (M200_BIN_GENERATED_CASILLA, "-4000"),
                (M200_BIN_CLOSING_CASILLA, "7000"),
            ),
            True,
            False,
        ),
    )

    for case_id, values, predicate_holds, advisory_fires in cases:
        assert (
            evaluate_predicate_expression(_BIN_ROLL_FORWARD, values, workflow_profile(), authority=authority_operation)
            is predicate_holds
        ), case_id
        assert (
            evaluate_advisory_predicate_fires(_BIN_ROLL_FORWARD, values, authority=authority_operation)
            is advisory_fires
        ), case_id


def test_roll_forward_balances_tolerates_one_cent_but_not_euros(authority_operation: PinnedAuthorityOperation) -> None:
    """Sub-cent drift reconciles; a euro-scale discontinuity fires."""
    base: dict[CasillaId, Decimal] = {
        M200_BIN_OPEN_CASILLA: Decimal("10000"),
        M200_BIN_APPLIED_CASILLA: Decimal("3000"),
        M200_BIN_GENERATED_CASILLA: Decimal("5000"),
    }
    within = {**base, M200_BIN_CLOSING_CASILLA: Decimal("7000.01")}
    assert evaluate_advisory_predicate_fires(_BIN_ROLL_FORWARD, within, authority=authority_operation) is False
    beyond = {**base, M200_BIN_CLOSING_CASILLA: Decimal("7001")}
    assert evaluate_advisory_predicate_fires(_BIN_ROLL_FORWARD, beyond, authority=authority_operation) is True


def _assert_predicate_refused(
    evaluate: Callable[[], object],
    *,
    refusal: VerificationPredicateRefusal,
    operator: VerificationPredicateOperator | None,
    route: VerificationPredicateRoute,
) -> None:
    """Assert that every one of three evaluations refuses with the same machine context."""
    for _ in range(3):
        with pytest.raises(ModeloVerificationPredicateMalformedError) as raised:
            evaluate()
        assert get_registered_error_code(raised.value).code == "REFUSED_MODELO_VERIFICATION_PREDICATE_MALFORMED"
        assert raised.value.context == {
            "predicate_expression_recognised": False,
            "predicate_operator": None if operator is None else operator.value,
            "predicate_refusal": refusal.value,
            "predicate_route": route.value,
        }


def test_roll_forward_balances_bad_arity_refuses_on_both_routes(authority_operation: PinnedAuthorityOperation) -> None:
    """A malformed arity is a malformed registry predicate: it neither holds nor stays silent."""
    expr = 'roll_forward_balances(["00671", "00670", "DP200014:00547"])'
    values: dict[CasillaId, Decimal] = {
        M200_BIN_CLOSING_CASILLA: Decimal("0"),
        M200_BIN_OPEN_CASILLA: Decimal("9999"),
    }
    profile = workflow_profile()
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression(expr, values, profile, authority=authority_operation),
        refusal=VerificationPredicateRefusal.ARITY,
        operator=VerificationPredicateOperator.ROLL_FORWARD_BALANCES,
        route=VerificationPredicateRoute.BLOCKING,
    )
    _assert_predicate_refused(
        lambda: evaluate_advisory_predicate_fires(expr, values, authority=authority_operation),
        refusal=VerificationPredicateRefusal.ARITY,
        operator=VerificationPredicateOperator.ROLL_FORWARD_BALANCES,
        route=VerificationPredicateRoute.ADVISORY,
    )


def test_roll_forward_balances_emits_advisory_finding_on_discontinuity() -> None:
    """The ADVISORY M200 BIN predicate fires a WARNING finding on a dropped carryforward."""
    predicate = VerificationPredicateDefinition(
        id="roll-forward-balances:bin-stock-cierre-reconcilia-roll-forward",
        predicate_id="modelo-200-bin-stock-cierre-reconcilia-roll-forward",
        legal_refs=("ley-27-2014:art-26",),
        expression=_BIN_ROLL_FORWARD,
        finding_kind="ADVISORY",
    )
    # roll-forward = 10000 − 3000 + 0 = 7000; operator dropped closing to 0
    values: dict[CasillaId, Decimal] = {
        M200_BIN_OPEN_CASILLA: Decimal("10000"),
        M200_BIN_APPLIED_CASILLA: Decimal("3000"),
        M200_BIN_GENERATED_CASILLA: Decimal("5000"),
        M200_BIN_CLOSING_CASILLA: Decimal("0"),
    }
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates((predicate,), values, workflow_profile(), operation=operation)
    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert "ley-27-2014:art-26" in findings[0].legal_refs


def test_roll_forward_balances_emits_no_finding_when_continuous() -> None:
    """The ADVISORY M200 BIN predicate stays silent for a reconciling closing."""
    predicate = VerificationPredicateDefinition(
        id="roll-forward-balances:bin-stock-cierre-reconcilia-roll-forward",
        predicate_id="modelo-200-bin-stock-cierre-reconcilia-roll-forward",
        legal_refs=("ley-27-2014:art-26",),
        expression=_BIN_ROLL_FORWARD,
        finding_kind="ADVISORY",
    )
    values: dict[CasillaId, Decimal] = {
        M200_BIN_OPEN_CASILLA: Decimal("10000"),
        M200_BIN_APPLIED_CASILLA: Decimal("3000"),
        M200_BIN_GENERATED_CASILLA: Decimal("5000"),
        M200_BIN_CLOSING_CASILLA: Decimal("7000"),
    }
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), values, workflow_profile(), operation=operation) == []


def test_unknown_expression_refuses_on_both_routes(authority_operation: PinnedAuthorityOperation) -> None:
    """An expression outside the operator vocabulary is refused, never read as holding or silent."""
    values: dict[CasillaId, Decimal] = {}
    profile = workflow_profile()
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression('threshold(["01"], 100)', values, profile, authority=authority_operation),
        refusal=VerificationPredicateRefusal.UNPARSEABLE,
        operator=None,
        route=VerificationPredicateRoute.BLOCKING,
    )
    _assert_predicate_refused(
        lambda: evaluate_advisory_predicate_fires('threshold(["01"], 100)', values, authority=authority_operation),
        refusal=VerificationPredicateRefusal.UNPARSEABLE,
        operator=None,
        route=VerificationPredicateRoute.ADVISORY,
    )


def test_known_operator_with_broken_syntax_refuses_naming_its_operator(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A vocabulary operator whose arguments do not match its grammar is unparseable."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression(
            'all_nonzero("01", "02")', values, workflow_profile(), authority=authority_operation
        ),
        refusal=VerificationPredicateRefusal.UNPARSEABLE,
        operator=VerificationPredicateOperator.ALL_NONZERO,
        route=VerificationPredicateRoute.BLOCKING,
    )


def test_repeated_evaluation_keeps_unknown_and_hostile_token_refusals(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Every evaluation repeats the unknown-expression refusal and the hostile-token refusal."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}
    profile = workflow_profile()
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression('threshold(["01"], 100)', values, profile, authority=authority_operation),
        refusal=VerificationPredicateRefusal.UNPARSEABLE,
        operator=None,
        route=VerificationPredicateRoute.BLOCKING,
    )
    for evaluate in (
        lambda: evaluate_predicate_expression(
            'all_nonzero(["01", "bad key"])', values, profile, authority=authority_operation
        ),
        lambda: evaluate_advisory_predicate_fires(
            'implies_nonzero(["01", "bad key"])', values, authority=authority_operation
        ),
    ):
        for _ in range(3):
            with pytest.raises(ModeloError) as raised:
                evaluate()
            assert raised.value.context == {"casilla_id_token": "bad key", "casilla_id_canonical": False}


def test_an_operator_on_the_wrong_route_refuses(authority_operation: PinnedAuthorityOperation) -> None:
    """A blocking predicate must name a blocking operator, and an advisory one an advisory operator."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression(
            'advisory_when_positive(["01"])', values, workflow_profile(), authority=authority_operation
        ),
        refusal=VerificationPredicateRefusal.OPERATOR_FAMILY,
        operator=VerificationPredicateOperator.ADVISORY_WHEN_POSITIVE,
        route=VerificationPredicateRoute.BLOCKING,
    )
    _assert_predicate_refused(
        lambda: evaluate_advisory_predicate_fires('all_nonzero(["01"])', values, authority=authority_operation),
        refusal=VerificationPredicateRefusal.OPERATOR_FAMILY,
        operator=VerificationPredicateOperator.ALL_NONZERO,
        route=VerificationPredicateRoute.ADVISORY,
    )


@pytest.mark.parametrize(
    ("expression", "operator", "route"),
    (
        pytest.param(
            'deduccion_requires_adquisicion_before(["0547", "0708", "0690", "not-a-date"])',
            VerificationPredicateOperator.DEDUCCION_REQUIRES_ADQUISICION_BEFORE,
            VerificationPredicateRoute.ADVISORY,
            id="cutoff",
        ),
        pytest.param(
            'profile_flag_enabled("not_a_known_profile_flag")',
            VerificationPredicateOperator.PROFILE_FLAG_ENABLED,
            VerificationPredicateRoute.ADVISORY,
            id="profile-flag-field",
        ),
        pytest.param(
            'casilla_equals_implies_nonzero(["01", "", "07"])',
            VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO,
            VerificationPredicateRoute.ADVISORY,
            id="empty-literal-advisory",
        ),
        pytest.param(
            'casilla_equals_implies_zero(["01", "", "07"])',
            VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO,
            VerificationPredicateRoute.BLOCKING,
            id="empty-literal-blocking",
        ),
    ),
)
def test_an_unreadable_registry_literal_refuses(
    expression: str,
    operator: VerificationPredicateOperator,
    route: VerificationPredicateRoute,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A registry-authored cutoff, flag field or comparison literal that cannot be read is refused."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}
    profile = workflow_profile()
    if route is VerificationPredicateRoute.BLOCKING:
        _assert_predicate_refused(
            lambda: evaluate_predicate_expression(expression, values, profile, authority=authority_operation),
            refusal=VerificationPredicateRefusal.LITERAL,
            operator=operator,
            route=route,
        )
    else:
        _assert_predicate_refused(
            lambda: evaluate_advisory_predicate_fires(expression, values, {}, profile, authority=authority_operation),
            refusal=VerificationPredicateRefusal.LITERAL,
            operator=operator,
            route=route,
        )


def test_each_verification_route_refuses_its_own_malformed_predicate() -> None:
    """Registry-order evaluation refuses a malformed ADVISORY and a malformed BLOCKING_RULE predicate alike."""
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000")}
    profile = workflow_profile()
    advisory = VerificationPredicateDefinition(
        id="all-nonzero:advisory-on-a-blocking-operator",
        predicate_id="modelo-100-advisory-on-a-blocking-operator",
        legal_refs=("ley-35-2006:art-96",),
        expression='all_nonzero(["01"])',
        finding_kind="ADVISORY",
    )
    blocking = VerificationPredicateDefinition(
        id="advisory-when-positive:blocking-on-an-advisory-operator",
        predicate_id="modelo-100-blocking-on-an-advisory-operator",
        legal_refs=("ley-35-2006:art-96",),
        expression='advisory_when_positive(["01"])',
        finding_kind="BLOCKING_RULE",
    )
    with bundled_indexed_authority().operation() as operation:
        _assert_predicate_refused(
            lambda: evaluate_verification_predicates((advisory,), values, profile, operation=operation),
            refusal=VerificationPredicateRefusal.OPERATOR_FAMILY,
            operator=VerificationPredicateOperator.ALL_NONZERO,
            route=VerificationPredicateRoute.ADVISORY,
        )
    with bundled_indexed_authority().operation() as operation:
        _assert_predicate_refused(
            lambda: evaluate_verification_predicates((blocking,), values, profile, operation=operation),
            refusal=VerificationPredicateRefusal.OPERATOR_FAMILY,
            operator=VerificationPredicateOperator.ADVISORY_WHEN_POSITIVE,
            route=VerificationPredicateRoute.BLOCKING,
        )


def test_repeated_evaluation_reuses_the_parse_and_keeps_its_verdicts(
    monkeypatch: pytest.MonkeyPatch, authority_operation: PinnedAuthorityOperation
) -> None:
    """A second evaluation of the same expression runs no grammar and reaches the same verdicts."""
    expression = 'implies_nonzero(["01", "07"])'
    violated = verification_substance_casilla_values((CASILLA_01, "100"))
    satisfied = verification_substance_casilla_values((CASILLA_01, "100"), (CASILLA_07, "5"))
    profile = workflow_profile()
    first_verdicts = (
        evaluate_predicate_expression(expression, violated, profile, authority=authority_operation),
        evaluate_predicate_expression(expression, satisfied, profile, authority=authority_operation),
    )
    grammar_calls: list[str] = []
    real_operator_name = schema_verification.verification_predicate_operator_name

    def counting_operator_name(text: str) -> str | None:
        grammar_calls.append(text)
        return real_operator_name(text)

    monkeypatch.setattr(schema_verification, "verification_predicate_operator_name", counting_operator_name)

    second_verdicts = (
        evaluate_predicate_expression(expression, violated, profile, authority=authority_operation),
        evaluate_predicate_expression(expression, satisfied, profile, authority=authority_operation),
    )

    assert grammar_calls == []
    assert first_verdicts == second_verdicts == (False, True)


# ---------------------------------------------------------------------------
# implies_nonzero — conditional predicate with strictly-positive antecedent
# Authority: conditional predicate rule-set reference
# ---------------------------------------------------------------------------

_IMPLIES_NONZERO_C01_C07 = 'implies_nonzero(["01", "07"])'


def test_predicate_implies_nonzero_cases(authority_operation: PinnedAuthorityOperation) -> None:
    """implies_nonzero engages only for strictly-positive antecedents and treats absent consequents as zero."""
    cases = (
        ("antecedent-zero", verification_substance_casilla_values((CASILLA_01, "0"), (CASILLA_07, "0")), True),
        ("antecedent-negative", verification_substance_casilla_values((CASILLA_01, "-100"), (CASILLA_07, "0")), True),
        ("both-positive", verification_substance_casilla_values((CASILLA_01, "500"), (CASILLA_07, "200")), True),
        (
            "positive-antecedent-zero-consequent",
            verification_substance_casilla_values((CASILLA_01, "500"), (CASILLA_07, "0")),
            False,
        ),
        ("positive-antecedent-absent-consequent", verification_substance_casilla_values((CASILLA_01, "500")), False),
    )

    for case_id, values, expected in cases:
        assert (
            evaluate_predicate_expression(
                _IMPLIES_NONZERO_C01_C07, values, workflow_profile(), authority=authority_operation
            )
            is expected
        ), case_id


# ---------------------------------------------------------------------------
# casilla_equals_implies_nonzero — categorical-conditional material
# implication; the antecedent is a TEXT casilla's operator-entered raw
# value (read from a separate text_values mapping), not the Decimal
# casilla_values projection. ADVISORY-only (the m210 categorical-conditional
# predicate decision); authored for the M210 IRNR
# inmobiliaria branch (tipo_renta == "inmobiliaria" implies a non-zero
# base_imponible), the no-silent-under-declaration shape implies_nonzero
# cannot express because its trigger is a categorical equality.
# ---------------------------------------------------------------------------

_CASILLA_EQUALS_IMPLIES_NONZERO = 'casilla_equals_implies_nonzero(["01", "literal-value", "07"])'


def test_casilla_equals_implies_nonzero_fires_cases(authority_operation: PinnedAuthorityOperation) -> None:
    """The advisory fires only when the antecedent text value equals the literal AND the consequent is zero."""
    cases = (
        (
            "antecedent-matches-consequent-zero-fires",
            verification_substance_casilla_values((CASILLA_07, "0")),
            {CASILLA_01: "literal-value"},
            True,
        ),
        (
            "antecedent-matches-consequent-nonzero-holds",
            verification_substance_casilla_values((CASILLA_07, "500")),
            {CASILLA_01: "literal-value"},
            False,
        ),
        (
            "antecedent-differs-holds",
            verification_substance_casilla_values((CASILLA_07, "0")),
            {CASILLA_01: "other-value"},
            False,
        ),
        (
            "antecedent-absent-holds",
            verification_substance_casilla_values((CASILLA_07, "0")),
            {},
            False,
        ),
    )

    for case_id, casilla_values, text_values, expected in cases:
        assert (
            evaluate_advisory_predicate_fires(
                _CASILLA_EQUALS_IMPLIES_NONZERO, casilla_values, text_values, authority=authority_operation
            )
            is expected
        ), case_id


def test_casilla_equals_implies_nonzero_defaults_text_values_to_empty(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Callers that omit text_values (every pre-existing call site) never fire this operator."""
    values: dict[CasillaId, Decimal] = {CASILLA_07: Decimal("0")}
    assert (
        evaluate_advisory_predicate_fires(_CASILLA_EQUALS_IMPLIES_NONZERO, values, authority=authority_operation)
        is False
    )


def test_casilla_equals_implies_nonzero_bad_arity_refuses_on_both_routes(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Two tokens where three are required is a malformed predicate on either route."""
    expr = 'casilla_equals_implies_nonzero(["01", "07"])'
    values: dict[CasillaId, Decimal] = {CASILLA_07: Decimal("0")}
    text_values = {CASILLA_01: "literal-value"}
    _assert_predicate_refused(
        lambda: evaluate_advisory_predicate_fires(expr, values, text_values, authority=authority_operation),
        refusal=VerificationPredicateRefusal.ARITY,
        operator=VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO,
        route=VerificationPredicateRoute.ADVISORY,
    )
    _assert_predicate_refused(
        lambda: evaluate_predicate_expression(
            expr, values, workflow_profile(), text_values, authority=authority_operation
        ),
        refusal=VerificationPredicateRefusal.ARITY,
        operator=VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO,
        route=VerificationPredicateRoute.BLOCKING,
    )


def test_casilla_equals_implies_nonzero_blocking_branch_uses_exact_text(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Missing/nonmatching text does not trigger; an exact match requires the value."""
    values: dict[CasillaId, Decimal] = {CASILLA_07: Decimal("0")}
    assert (
        evaluate_predicate_expression(
            _CASILLA_EQUALS_IMPLIES_NONZERO, values, workflow_profile(), authority=authority_operation
        )
        is True
    )
    assert not evaluate_predicate_expression(
        _CASILLA_EQUALS_IMPLIES_NONZERO,
        values,
        workflow_profile(),
        {CASILLA_01: "literal-value"},
        authority=authority_operation,
    )
    assert evaluate_predicate_expression(
        _CASILLA_EQUALS_IMPLIES_NONZERO,
        values,
        workflow_profile(),
        {CASILLA_01: "literal-value "},
        authority=authority_operation,
    )


def test_casilla_equals_implies_nonzero_emits_advisory_finding_via_evaluate_verification_predicates() -> None:
    """The full evaluate_verification_predicates entry point threads text_values into the ADVISORY branch."""
    predicate = VerificationPredicateDefinition(
        id="casilla-equals-implies-nonzero:test-categorical-conditional-invariant",
        predicate_id="test-categorical-conditional-invariant",
        legal_refs=("ley-35-2006:art-99",),
        expression=_CASILLA_EQUALS_IMPLIES_NONZERO,
        finding_kind="ADVISORY",
    )
    values: dict[CasillaId, Decimal] = {CASILLA_07: Decimal("0")}
    text_values = {CASILLA_01: "literal-value"}

    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), values, workflow_profile(), text_values, operation=operation
        )
    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.ADVISORY
    assert "ley-35-2006:art-99" in findings[0].legal_refs

    # When the antecedent text value does not match, no finding is produced.
    with bundled_indexed_authority().operation() as operation:
        assert evaluate_verification_predicates((predicate,), values, workflow_profile(), {}, operation=operation) == []


def test_evaluate_verification_predicates_empty_returns_no_findings() -> None:
    """Empty predicate tuple yields empty findings list."""
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates((), {}, workflow_profile(), operation=operation)
    assert findings == []


def test_evaluate_verification_predicates_violation_produces_blocking_rule() -> None:
    """A violated all_nonzero predicate produces a BLOCKING_RULE finding."""
    predicate = VerificationPredicateDefinition(
        id="all-nonzero:test-invariant",
        predicate_id="test-invariant",
        legal_refs=("ley-35-2006:art-99",),
        expression='all_nonzero(["01", "02"])',
        finding_kind="BLOCKING_RULE",
    )
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000"), CASILLA_02: Decimal("0")}
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates((predicate,), values, workflow_profile(), operation=operation)
    assert len(findings) == 1
    assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
    assert findings[0].message_locale_key == "application.modelo.findings.cross_casilla_invariant_violated"
    assert dict(findings[0].message_facts) == {"predicate_id": "test-invariant"}


def test_evaluate_verification_predicates_passing_predicate_no_finding() -> None:
    """A satisfied predicate does not produce any finding."""
    predicate = VerificationPredicateDefinition(
        id="all-nonzero:test-invariant",
        predicate_id="test-invariant",
        legal_refs=("ley-35-2006:art-99",),
        expression='all_nonzero(["01", "02"])',
        finding_kind="BLOCKING_RULE",
    )
    values: dict[CasillaId, Decimal] = {CASILLA_01: Decimal("1000"), CASILLA_02: Decimal("500")}
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates((predicate,), values, workflow_profile(), operation=operation)
    assert findings == []


def _shipped_m100_m200_predicates(
    *,
    operator: VerificationPredicateOperator,
    finding_kind: str,
) -> tuple[tuple[VerificationPredicateDefinition, ParsedVerificationPredicate], ...]:
    matches: list[tuple[VerificationPredicateDefinition, ParsedVerificationPredicate]] = []
    modelo_ids = {Modelo("100").value, Modelo("200").value}
    for modelo in published_revision_definitions():
        if modelo.id not in modelo_ids:
            continue
        for revision in modelo.revisions.values():
            for predicate in revision.verification_predicates:
                parsed = parse_verification_predicate_expression(predicate.expression)
                if parsed is not None and parsed.operator is operator and predicate.finding_kind == finding_kind:
                    matches.append((predicate, parsed))
    return tuple(matches)


def test_shipped_m100_m200_cap_predicates_allow_the_ceiling_and_refuse_an_overage() -> None:
    """Every loaded M100/M200 cap keeps its equality boundary and blocking finding."""
    predicates = _shipped_m100_m200_predicates(
        operator=VerificationPredicateOperator.CAP_LE_WHEN_POSITIVE,
        finding_kind="BLOCKING_RULE",
    )
    assert predicates
    unit = Decimal("1")

    for predicate, parsed in predicates:
        limited, ceiling = (
            validated_casilla_id(token, surface="verification predicate substance test") for token in parsed.casilla_ids
        )
        with bundled_indexed_authority().operation() as operation:
            assert (
                evaluate_verification_predicates(
                    (predicate,), {limited: unit, ceiling: unit}, workflow_profile(), operation=operation
                )
                == []
            )
        with bundled_indexed_authority().operation() as operation:
            findings = evaluate_verification_predicates(
                (predicate,),
                {limited: unit + unit, ceiling: unit},
                workflow_profile(),
                operation=operation,
            )
        assert tuple(dict(finding.message_facts)["predicate_id"] for finding in findings) == (predicate.predicate_id,)


def test_shipped_m100_m200_advisory_implications_fire_only_for_a_positive_missing_consequent() -> None:
    """Every loaded M100/M200 implication stays an advisory in its active direction."""
    predicates = _shipped_m100_m200_predicates(
        operator=VerificationPredicateOperator.IMPLIES_NONZERO,
        finding_kind="ADVISORY",
    )
    assert predicates
    unit = Decimal("1")

    for predicate, parsed in predicates:
        antecedent, consequent = (
            validated_casilla_id(token, surface="verification predicate substance test") for token in parsed.casilla_ids
        )
        with bundled_indexed_authority().operation() as operation:
            findings = evaluate_verification_predicates(
                (predicate,),
                {antecedent: unit, consequent: Decimal("0")},
                workflow_profile(),
                operation=operation,
            )
        assert tuple(dict(finding.message_facts)["predicate_id"] for finding in findings) == (predicate.predicate_id,)
        with bundled_indexed_authority().operation() as operation:
            assert (
                evaluate_verification_predicates(
                    (predicate,),
                    {antecedent: unit, consequent: unit},
                    workflow_profile(),
                    operation=operation,
                )
                == []
            )
        with bundled_indexed_authority().operation() as operation:
            assert (
                evaluate_verification_predicates(
                    (predicate,),
                    {antecedent: Decimal("0"), consequent: Decimal("0")},
                    workflow_profile(),
                    operation=operation,
                )
                == []
            )


@pytest.mark.parametrize("marker", ["C ", " S"])
@pytest.mark.parametrize("receipt", [None, "0", "1560000000001"])
def test_categorical_blocking_rule_reports_required_field(marker, receipt) -> None:
    expression = f'casilla_equals_implies_nonzero(["01", "{marker}", "07"])'
    predicate = VerificationPredicateDefinition(
        id="casilla-equals-implies-nonzero:test-receipt",
        predicate_id="test-receipt",
        legal_refs=("ley-35-2006:art-99",),
        expression=expression,
        finding_kind="BLOCKING_RULE",
    )
    values = {} if receipt is None else {CASILLA_07: Decimal(receipt)}
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), values, workflow_profile(), {CASILLA_01: marker}, operation=operation
        )
    if receipt == "1560000000001":
        assert findings == []
    else:
        assert len(findings) == 1
        assert findings[0].kind is ModeloVerificationFindingKind.BLOCKING_RULE
        assert findings[0].casilla_id == CASILLA_07
        assert findings[0].message_locale_key == "application.modelo.findings.selected_option_requires_nonzero"
    with bundled_indexed_authority().operation() as operation:
        assert (
            evaluate_verification_predicates(
                (predicate,), values, workflow_profile(), {CASILLA_01: "  "}, operation=operation
            )
            == []
        )


@pytest.mark.parametrize("marker", [None, "  ", "C ", " S", " "])
@pytest.mark.parametrize("receipt", [None, "0", "1", "-1", "0.01"])
def test_categorical_zero_rule_requires_explicit_zero_only_for_exact_marker(
    marker, receipt, authority_operation: PinnedAuthorityOperation
) -> None:
    expression = 'casilla_equals_implies_zero(["01", "  ", "07"])'
    predicate = VerificationPredicateDefinition(
        id="casilla-equals-implies-zero:test-receipt",
        predicate_id="test-receipt",
        legal_refs=("ley-35-2006:art-99",),
        expression=expression,
        finding_kind="BLOCKING_RULE",
    )
    values = {} if receipt is None else {CASILLA_07: Decimal(receipt)}
    texts = {} if marker is None else {CASILLA_01: marker}
    violation = marker == "  " and receipt != "0"
    with bundled_indexed_authority().operation() as operation:
        findings = evaluate_verification_predicates(
            (predicate,), values, workflow_profile(), texts, operation=operation
        )
    assert bool(findings) is violation
    assert evaluate_advisory_predicate_fires(expression, values, texts, authority=authority_operation) is violation
    if violation:
        assert findings[0].casilla_id == CASILLA_07
        assert findings[0].message_locale_key == "application.modelo.findings.selected_option_requires_zero"
