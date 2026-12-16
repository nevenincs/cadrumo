"""Generic registry-authored predicate evaluation mechanics."""

from __future__ import annotations

import decimal as _decimal
from collections.abc import Callable, Collection, Mapping
from datetime import date as _date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.queries import RegistryQueryService
from ...domain.calculations.registry.renta_codes_catalogue import (
    is_ue_eea_country_code,
    resolve_fiscal_residency_catalogue,
)
from ...domain.calculations.registry.schema_verification import (
    KNOWN_PROFILE_FLAG_ADVISORY_FIELDS,
    VERIFICATION_PREDICATE_SPECIFICATIONS,
    ParsedVerificationPredicate,
    VerificationPredicateDefinition,
    VerificationPredicateOperator,
    parse_verification_predicate_expression,
    verification_predicate_operator_name,
)
from ...domain.deadlines.models import TaxpayerProfile
from ...domain.modelos.errors import ModeloError
from ...domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
)
from .action_errors import (
    ModeloApplicabilityFilterError,
    ModeloVerificationPredicateMalformedError,
)
from .finding_message_text import BOX_LIST_SEPARATOR
from .refusal_door_verdicts import caller_defect_verdict, registry_defect_verdict
from .verification_predicate_advisory import ADVISORY_PREDICATE_EVALUATORS
from .verification_predicate_operands import (
    AdmittedPredicate,
    equals_sum_operands,
    floor_subtraction_reading,
    parse_predicate_date,
    roll_forward_balance_reconciles,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

"""Predicate operator mechanics; all predicate instances come from the registry."""


class VerificationPredicateRoute(StrEnum):
    """The evaluation route a registry predicate is admitted to."""

    BLOCKING = "blocking"
    ADVISORY = "advisory"


class VerificationPredicateRefusal(StrEnum):
    """Why a registry predicate was refused at admission to its route."""

    #: The expression does not parse as any predicate of the vocabulary.
    UNPARSEABLE = "unparseable"
    #: The casilla count is outside the operator's specification.
    ARITY = "arity"
    #: The route has no evaluator for the operator.
    OPERATOR_FAMILY = "operator_family"
    #: A registry-authored literal of the operator is unreadable.
    LITERAL = "literal"
    #: A blocking predicate names a casilla the selected revision does not declare.
    UNDECLARED_CASILLA = "undeclared_casilla"


_BLOCKING_ROUTE = VerificationPredicateRoute.BLOCKING
_ADVISORY_ROUTE = VerificationPredicateRoute.ADVISORY


def _predicate_casilla_ids(predicate: ParsedVerificationPredicate) -> list[CasillaId]:
    """Validate a parsed predicate's casilla captures at the runtime boundary."""
    return [_validated_predicate_casilla_id(token) for token in predicate.casilla_ids]


def _validated_predicate_casilla_id(token: str) -> CasillaId:
    try:
        return validated_casilla_id(token, surface="verification predicate casilla id")
    except ValueError as exc:
        raise ModeloError(
            translated_message="errors.error.error_modelos",
            context={"casilla_id_token": token, "casilla_id_canonical": False},
            precondition_verdict=registry_defect_verdict("verification_predicate_casilla"),
        ) from exc


def _predicate_refusal(
    operator: VerificationPredicateOperator | None,
    refusal: VerificationPredicateRefusal,
    route: VerificationPredicateRoute,
) -> ModeloVerificationPredicateMalformedError:
    return ModeloVerificationPredicateMalformedError(
        translated_message="errors.refused.refused_modelo_verification_predicate_malformed",
        context={
            "predicate_expression_recognised": False,
            "predicate_operator": None if operator is None else operator.value,
            "predicate_refusal": refusal.value,
            "predicate_route": route.value,
        },
        precondition_verdict=registry_defect_verdict("verification_predicate"),
    )


def _vocabulary_operator(expression: str) -> VerificationPredicateOperator | None:
    """Name the expression's operator only when it is in the closed vocabulary."""
    name = verification_predicate_operator_name(expression)
    if name is None:
        return None
    try:
        return VerificationPredicateOperator(name)
    except ValueError:
        return None


def _registry_threshold(raw: str) -> Decimal | None:
    """Read a registry-authored ratio threshold, or ``None`` when it is not a finite number.

    A bare :class:`~decimal.Decimal` builds ``NaN`` and ``Infinity`` without
    raising, and either would silently disable the ratio comparison, so both
    count as unreadable alongside text that is not a number at all.
    """
    try:
        threshold = Decimal(raw)
    except _decimal.InvalidOperation:
        return None
    return threshold if threshold.is_finite() else None


_LITERAL_OPERATORS: frozenset[VerificationPredicateOperator] = frozenset(
    {
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_DIVERGES,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_PROFILE_FLAG,
    }
)
_PROFILE_FLAG_OPERATORS: frozenset[VerificationPredicateOperator] = frozenset(
    {
        VerificationPredicateOperator.PROFILE_FLAG_ENABLED,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_PROFILE_FLAG,
    }
)


def _predicate_literals(
    parsed: ParsedVerificationPredicate, route: VerificationPredicateRoute
) -> tuple[Decimal | None, _date | None]:
    operator = parsed.operator
    threshold: Decimal | None = None
    cutoff: _date | None = None
    if operator is VerificationPredicateOperator.ADVISORY_WHEN_RATIO_GE:
        threshold = _registry_threshold(parsed.threshold)
        if threshold is None:
            raise _predicate_refusal(operator, VerificationPredicateRefusal.LITERAL, route)
    elif operator is VerificationPredicateOperator.DEDUCCION_REQUIRES_ADQUISICION_BEFORE:
        cutoff = parse_predicate_date(parsed.cutoff)
        if cutoff is None:
            raise _predicate_refusal(operator, VerificationPredicateRefusal.LITERAL, route)
    if operator in _LITERAL_OPERATORS and not parsed.literal:
        raise _predicate_refusal(operator, VerificationPredicateRefusal.LITERAL, route)
    if operator in _PROFILE_FLAG_OPERATORS and parsed.profile_field not in KNOWN_PROFILE_FLAG_ADVISORY_FIELDS:
        raise _predicate_refusal(operator, VerificationPredicateRefusal.LITERAL, route)
    return threshold, cutoff


def _required_parsed_predicate(expression: str, *, route: VerificationPredicateRoute) -> AdmittedPredicate:
    """Admit one registry predicate to its route, refusing it before any evaluation.

    An unparseable expression, an operator the route has no evaluator for, a
    casilla count outside the operator's specification, or an unreadable
    registry-authored literal is a malformed registry predicate and raises the
    registered refusal :class:`ModeloVerificationPredicateMalformedError`; a
    non-canonical casilla token raises :class:`ModeloError`. Each refuses on
    every call; none is read as holding or as not firing.
    """
    parsed = parse_verification_predicate_expression(expression)
    if parsed is None:
        raise _predicate_refusal(_vocabulary_operator(expression), VerificationPredicateRefusal.UNPARSEABLE, route)
    operator = parsed.operator
    route_operators = _BLOCKING_PREDICATE_EVALUATORS if route is _BLOCKING_ROUTE else ADVISORY_PREDICATE_EVALUATORS
    if operator not in route_operators:
        raise _predicate_refusal(operator, VerificationPredicateRefusal.OPERATOR_FAMILY, route)
    specification = VERIFICATION_PREDICATE_SPECIFICATIONS[operator]
    casilla_count = len(parsed.casilla_ids)
    if casilla_count < specification.minimum_casilla_ids or (
        specification.maximum_casilla_ids is not None and casilla_count > specification.maximum_casilla_ids
    ):
        raise _predicate_refusal(operator, VerificationPredicateRefusal.ARITY, route)
    casilla_ids = tuple(_predicate_casilla_ids(parsed))
    threshold, cutoff = _predicate_literals(parsed, route)
    return AdmittedPredicate(parsed=parsed, casilla_ids=casilla_ids, threshold=threshold, cutoff=cutoff)


def _refuse_undeclared_blocking_casillas(
    predicates: tuple[VerificationPredicateDefinition, ...],
    declared_casilla_ids: Collection[CasillaId],
) -> None:
    """Refuse a blocking predicate naming a casilla outside the revision's declared set.

    A casilla that is declared but has no value reads as zero; an undeclared
    one is a registry typo whose zero reading would make the rule hold every
    time, so it is refused before any predicate is evaluated.
    """
    for predicate in predicates:
        if predicate.finding_kind == "ADVISORY":
            continue
        admitted = _required_parsed_predicate(predicate.expression, route=_BLOCKING_ROUTE)
        if any(casilla_id not in declared_casilla_ids for casilla_id in admitted.casilla_ids):
            raise _predicate_refusal(
                admitted.parsed.operator, VerificationPredicateRefusal.UNDECLARED_CASILLA, _BLOCKING_ROUTE
            )


def required_advisory_predicate(expression: str) -> ParsedVerificationPredicate:
    """Return an ADVISORY predicate's parse, refusing a malformed one exactly as evaluation does."""
    return _required_parsed_predicate(expression, route=_ADVISORY_ROUTE).parsed


def _unique_predicate_casilla_id(
    predicate: VerificationPredicateDefinition,
    *,
    route: VerificationPredicateRoute,
) -> CasillaId | None:
    """Return the predicate's sole casilla, preserving cross-casilla findings at record grain."""
    casilla_ids = _required_parsed_predicate(predicate.expression, route=route).casilla_ids
    return casilla_ids[0] if len(casilla_ids) == 1 else None


_NON_RESIDENT_IRNR_NON_EEA_FILTER = "non_resident_irnr_non_eea"
_IRNR_TAX_REGIME = "irnr"
_LEGAL_ENTITY_DECLARANT_FILTER = "legal_entity_declarant"


def evaluate_applicability_filter(
    filter_name: str, profile: TaxpayerProfile, *, fact_date: _date | None = None, authority: GovernedFactSource
) -> bool:
    """Return whether the profile falls inside a predicate's named applicability filter.

    Each filter name a registry predicate may cite has one entry here; any other
    name is refused rather than silently treated as applicable or not.

    ``profile`` is a :class:`TaxpayerProfile`. ``fact_date`` is the date the
    return's facts belong to: the tax regime a residency carries is read as it
    stood then, never at the date the program runs, and a filter that reads it
    without a date is refused.
    """
    if not filter_name:
        return True
    if filter_name == _LEGAL_ENTITY_DECLARANT_FILTER:
        # An Impuesto sobre Sociedades declarant: the profile states the entity's legal form.
        return profile.legal_entity_form is not None
    if filter_name == _NON_RESIDENT_IRNR_NON_EEA_FILTER:
        # TRLIRNR art. 10: a non-resident taxed under IRNR must appoint a fiscal
        # representative unless it resides in the EU/EEA.
        residency = profile.fiscal_residency
        if residency is None:
            return False
        if fact_date is None:
            raise ModeloError(
                translated_message="errors.error.error_modelos",
                context={"filter": filter_name},
                precondition_verdict=caller_defect_verdict("applicability_filter_fact_date"),
            )
        tax_regime = (
            resolve_fiscal_residency_catalogue(effective_date=fact_date, authority=authority)
            .definition(residency)
            .tax_regime
        )
        return tax_regime == _IRNR_TAX_REGIME and not is_ue_eea_country_code(
            profile.country_of_fiscal_residence, effective_date=fact_date, authority=authority
        )
    raise ModeloApplicabilityFilterError(
        f"Unknown applicability filter: {filter_name!r}",
        translated_message="application.modelo.errors.applicability_filter_unknown",
        context={"filter": filter_name},
        precondition_verdict=registry_defect_verdict("applicability_filter"),
    )


_BlockingPredicateEvaluator = Callable[
    [
        AdmittedPredicate,
        Mapping[CasillaId, Decimal],
        TaxpayerProfile,
        Mapping[CasillaId, str],
        _date | None,
        GovernedFactSource,
    ],
    bool,
]


def _evaluate_all_nonzero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    return all(casilla_values.get(cid, Decimal(0)) != Decimal(0) for cid in predicate.casilla_ids)


def _evaluate_any_nonzero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    return any(casilla_values.get(cid, Decimal(0)) != Decimal(0) for cid in predicate.casilla_ids)


def _evaluate_at_most_one_positive(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    return sum(1 for cid in predicate.casilla_ids if casilla_values.get(cid, Decimal(0)) > Decimal(0)) <= 1


def _evaluate_positive_amount_within_present_bound(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    """Bound a positive amount by a present bound operand.

    Serves ``cap_le_when_positive`` and ``positive_application_le_present_stock``.
    An omitted or non-positive amount holds. A positive one needs the bound to
    be present, because a missing bound is unknown rather than zero, and must
    not exceed it, so a bound at or below zero admits no positive amount.
    """
    amount_id, bound_id = predicate.casilla_ids
    amount = casilla_values.get(amount_id, Decimal(0))
    if amount <= Decimal(0):
        return True
    if bound_id not in casilla_values:
        return False
    return amount <= casilla_values[bound_id]


def _evaluate_application_equals_present_maximum(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    """Require a mandatory application to equal its present maximum exactly.

    An absent maximum never holds: the amount the law requires is unknown. An
    omitted application reads as zero, so it holds only against a zero maximum.
    """
    application_id, maximum_id = predicate.casilla_ids
    if maximum_id not in casilla_values:
        return False
    return casilla_values.get(application_id, Decimal(0)) == casilla_values[maximum_id]


def _evaluate_application_order_immaterial(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    """Hold when the amounts applied from each stock do not turn on the order the stocks are taken in.

    The capacity is split across the stocks one after another, so the split
    depends on the order only when two or more stocks are positive and a
    positive capacity falls short of their sum. An omitted stock reads as zero;
    an absent capacity facing two or more positive stocks never holds, because
    the split is then unknown.
    """
    capacity_id, *stock_ids = predicate.casilla_ids
    positive = [value for cid in stock_ids if (value := casilla_values.get(cid, Decimal(0))) > Decimal(0)]
    if len(positive) <= 1:
        return True
    if capacity_id not in casilla_values:
        return False
    capacity = casilla_values[capacity_id]
    return capacity <= Decimal(0) or capacity >= sum(positive, Decimal(0))


def _evaluate_equals(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    lhs, rhs = (casilla_values.get(cid, Decimal(0)) for cid in predicate.casilla_ids)
    return lhs == rhs


def _evaluate_equals_sum(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    _total_id, total, addend_sum = equals_sum_operands(predicate, casilla_values)
    return total == addend_sum


def _evaluate_implies_nonzero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    antecedent_id, consequent_id = predicate.casilla_ids
    antecedent = casilla_values.get(antecedent_id, Decimal(0))
    if antecedent <= Decimal(0):
        return True
    consequent = casilla_values.get(consequent_id, Decimal(0))
    return consequent != Decimal(0)


def _evaluate_implies_any_nonzero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    antecedent_id, *consequent_ids = predicate.casilla_ids
    antecedent = casilla_values.get(antecedent_id, Decimal(0))
    if antecedent <= Decimal(0):
        return True
    return any(casilla_values.get(cid, Decimal(0)) != Decimal(0) for cid in consequent_ids)


def _evaluate_casilla_equals_implies_nonzero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    antecedent, consequent = predicate.casilla_ids
    if text_values.get(antecedent) != predicate.parsed.literal:
        return True
    return casilla_values.get(consequent, Decimal(0)) != 0


def _evaluate_casilla_equals_implies_zero(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    antecedent, consequent = predicate.casilla_ids
    if text_values.get(antecedent) != predicate.parsed.literal:
        return True
    return consequent in casilla_values and casilla_values[consequent] == 0


def _evaluate_limited_subtractions_respect_floor(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    reading = floor_subtraction_reading(predicate, casilla_values)
    return not (reading.breached or reading.unresolved)


def _evaluate_profile_field_required(
    predicate: AdmittedPredicate,
    _casilla_values: Mapping[CasillaId, Decimal],
    profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    fact_date: _date | None,
    authority: GovernedFactSource,
) -> bool:
    if not evaluate_applicability_filter(
        predicate.parsed.applicability_filter, profile, fact_date=fact_date, authority=authority
    ):
        return True
    field_value = getattr(profile, predicate.parsed.profile_field, None)
    return not (field_value is None or (isinstance(field_value, str) and not field_value.strip()))


def _evaluate_roll_forward_balances(
    predicate: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
    _profile: TaxpayerProfile,
    _text_values: Mapping[CasillaId, str],
    _fact_date: _date | None,
    _authority: GovernedFactSource,
) -> bool:
    return roll_forward_balance_reconciles(predicate.casilla_ids, casilla_values)


_BLOCKING_PREDICATE_EVALUATORS: Mapping[VerificationPredicateOperator, _BlockingPredicateEvaluator] = MappingProxyType(
    {
        VerificationPredicateOperator.ALL_NONZERO: _evaluate_all_nonzero,
        VerificationPredicateOperator.ANY_NONZERO: _evaluate_any_nonzero,
        VerificationPredicateOperator.AT_MOST_ONE_POSITIVE: _evaluate_at_most_one_positive,
        VerificationPredicateOperator.CAP_LE_WHEN_POSITIVE: _evaluate_positive_amount_within_present_bound,
        VerificationPredicateOperator.POSITIVE_APPLICATION_LE_PRESENT_STOCK: (
            _evaluate_positive_amount_within_present_bound
        ),
        VerificationPredicateOperator.APPLICATION_EQUALS_PRESENT_MAXIMUM: (
            _evaluate_application_equals_present_maximum
        ),
        VerificationPredicateOperator.APPLICATION_ORDER_IMMATERIAL: _evaluate_application_order_immaterial,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO: _evaluate_casilla_equals_implies_nonzero,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO: _evaluate_casilla_equals_implies_zero,
        VerificationPredicateOperator.EQUALS: _evaluate_equals,
        VerificationPredicateOperator.EQUALS_SUM: _evaluate_equals_sum,
        VerificationPredicateOperator.IMPLIES_NONZERO: _evaluate_implies_nonzero,
        VerificationPredicateOperator.IMPLIES_ANY_NONZERO: _evaluate_implies_any_nonzero,
        VerificationPredicateOperator.LIMITED_SUBTRACTIONS_RESPECT_FLOOR: (
            _evaluate_limited_subtractions_respect_floor
        ),
        VerificationPredicateOperator.PROFILE_FIELD_REQUIRED: _evaluate_profile_field_required,
        VerificationPredicateOperator.ROLL_FORWARD_BALANCES: _evaluate_roll_forward_balances,
    }
)


def evaluate_predicate_expression(
    expression: str,
    casilla_values: Mapping[CasillaId, Decimal],
    profile: TaxpayerProfile,
    text_values: Mapping[CasillaId, str] | None = None,
    *,
    fact_date: _date | None = None,
    authority: GovernedFactSource,
) -> bool:
    """Return True when the predicate holds, False when it is violated.

    Supports the blocking DSL operators registered in
    :data:`~domain.calculations.registry.schema_verification.KNOWN_VERIFICATION_PREDICATE_OPERATORS`:

    - ``all_nonzero(["id1", "id2", ...])`` — all ids must have a non-zero value.
    - ``any_nonzero(["id1", "id2", ...])`` — at least one id must have a non-zero value.
    - ``at_most_one_positive(["id1", "id2", ...])`` — no more than one named
      casilla may be strictly positive.
    - ``cap_le_when_positive(["limited_id", "ceiling_id"])`` and
      ``positive_application_le_present_stock(["application_id", "stock_id"])``
      — an omitted/non-positive amount holds; a positive one requires a
      present bound value and must not exceed it.
    - ``application_equals_present_maximum(["application_id", "maximum_id"])``
      — the maximum must be present and the application must equal it.
    - ``application_order_immaterial(["capacity_id", "stock_id", ...])`` —
      the split of the capacity across the stocks must not depend on their
      order: at most one positive stock, a capacity at or below zero, or a
      capacity covering every positive stock.
    - ``casilla_equals_implies_nonzero`` / ``casilla_equals_implies_zero`` —
      when the antecedent's operator-entered text equals the literal, the
      consequent must be non-zero, or present and zero.
    - ``equals(["lhs_id", "rhs_id"])`` — binary consistency invariant: predicate
      holds iff the two named casillas hold the same value.
    - ``equals_sum(["total_id", "addend_id", "addend_id", ...])`` — printed-total
      invariant: predicate holds iff the first casilla equals the exact sum of
      the rest.
    - ``implies_nonzero(["antecedent_id", "consequent_id"])`` — material
      implication with strictly-positive antecedent: predicate holds iff
      antecedent <= 0 OR consequent != 0.
    - ``implies_any_nonzero(["antecedent_id", "c1_id", ...])`` — N-consequent
      generalisation: predicate holds iff antecedent <= 0 OR at least one
      listed consequent != 0.
    - ``limited_subtractions_respect_floor([floor, base], [pre_floor...],
      [limited...], [unclassified...], [exempt...])`` — under a positive floor,
      the base less the pre-floor and limited subtractions reaches the floor
      or nothing limited is subtracted, and the unclassified subtractions do
      not take what is left below the floor.
    - ``profile_field_required("field_name", "applicability_filter")`` —
      profile-state-aware conditional non-zero requirement; sibling of
      ``implies_nonzero``.
    - ``roll_forward_balances([closing, opening, applied, base])`` — the
      carry-forward closing balance reconciles to its roll-forward.

    An unparseable expression, an operator with no blocking evaluator, a
    casilla count outside the operator's specification or an unreadable
    comparison literal raises :class:`ModeloVerificationPredicateMalformedError`,
    and a non-canonical casilla token :class:`ModeloError`, before any
    evaluation, on every call. A malformed registry predicate never reads as
    holding.

    Core types:
    :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
    """
    predicate = _required_parsed_predicate(expression, route=_BLOCKING_ROUTE)
    evaluator = _BLOCKING_PREDICATE_EVALUATORS[predicate.parsed.operator]
    return evaluator(
        predicate,
        casilla_values,
        profile,
        MappingProxyType({}) if text_values is None else text_values,
        fact_date,
        authority,
    )


BLOCKING_PREDICATE_OPERATORS: frozenset[VerificationPredicateOperator] = frozenset(_BLOCKING_PREDICATE_EVALUATORS)
ADVISORY_PREDICATE_OPERATORS: frozenset[VerificationPredicateOperator] = frozenset(ADVISORY_PREDICATE_EVALUATORS)


def evaluate_advisory_predicate_fires(
    expression: str,
    casilla_values: Mapping[CasillaId, Decimal],
    text_values: Mapping[CasillaId, str] = MappingProxyType({}),
    profile: TaxpayerProfile | None = None,
    *,
    fact_date: _date | None = None,
    authority: GovernedFactSource,
) -> bool:
    """Return True when a registered ADVISORY predicate condition fires.

    ``fact_date`` is the date the return's facts belong to. A profile flag that
    is a dated fact (EU/EEA residence) is read on it and refuses without it;
    every other operator ignores it.

    An unparseable expression, an operator with no advisory evaluator, a
    casilla count outside the operator's specification, or an unreadable
    registry-authored literal (ratio threshold, deduction cutoff, comparison
    literal, profile-flag field) raises
    :class:`ModeloVerificationPredicateMalformedError`, and a non-canonical
    casilla token :class:`ModeloError`, before any evaluation, on every call. A
    malformed registry predicate never reads as not firing. Unreadable
    operator-entered values remain taxpayer input and follow each operator's
    own reading.

    Core types:
    :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
    """
    predicate = _required_parsed_predicate(expression, route=_ADVISORY_ROUTE)
    evaluator = ADVISORY_PREDICATE_EVALUATORS[predicate.parsed.operator]
    return evaluator(predicate, casilla_values, text_values, profile, fact_date, authority)


#: Suffixes of the two suffered-retencion advisory predicates. Their remedy is
#: to enter the payer's certificate value, which the generic message cannot
#: name, so each resolves to its own locale key.
_TRABAJO_RETENCION_ADVISORY_SUFFIX = "retenciones-trabajo-declaradas-cuando-ingresos-integros-trabajo-positivos"
_CAPITAL_MOBILIARIO_RETENCION_ADVISORY_SUFFIX = (
    "retenciones-capital-mobiliario-declaradas-cuando-ingresos-integros-positivos"
)


def advisory_predicate_finding(
    predicate: VerificationPredicateDefinition,
    casilla_values: Mapping[CasillaId, Decimal] | None = None,
) -> ModeloVerificationFinding:
    """Build the warning for a registry-authored advisory predicate.

    Each constructor carries its ``message_locale_key`` as a literal, so the
    two suffered-retencion families dispatch to their own call sites. Where
    ``casilla_values`` are given, an advisory that compares two boxes, or a
    total with the lines it adds, names the box and both figures, so the
    filer reads what disagrees rather than that something was flagged.
    """
    legal_refs = tuple(predicate.legal_refs)
    message_facts = {"predicate_id": predicate.predicate_id}
    if casilla_values is not None:
        compared = _compared_figures_finding(predicate, casilla_values) or _named_boxes_finding(
            predicate, casilla_values
        )
        if compared is not None:
            return compared
    casilla_id = _unique_predicate_casilla_id(predicate, route=_ADVISORY_ROUTE)
    if predicate.predicate_id.endswith(_TRABAJO_RETENCION_ADVISORY_SUFFIX):
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=casilla_id,
            message_locale_key="application.modelo.findings.suffered_retencion_trabajo_uncredited",
            message_facts=message_facts,
            legal_refs=legal_refs,
        )
    if predicate.predicate_id.endswith(_CAPITAL_MOBILIARIO_RETENCION_ADVISORY_SUFFIX):
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=casilla_id,
            message_locale_key="application.modelo.findings.suffered_retencion_capital_mobiliario_uncredited",
            message_facts=message_facts,
            legal_refs=legal_refs,
        )
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        casilla_id=casilla_id,
        message_locale_key="application.modelo.findings.registry_advisory_predicate_fired",
        message_facts=message_facts,
        legal_refs=legal_refs,
    )


def _compared_figures_finding(
    predicate: VerificationPredicateDefinition,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding | None:
    """The advisory naming the box and the two figures an ``equals`` or ``equals_sum`` predicate compared."""
    admitted = _required_parsed_predicate(predicate.expression, route=_ADVISORY_ROUTE)
    operator = admitted.parsed.operator
    legal_refs = tuple(predicate.legal_refs)
    if operator is VerificationPredicateOperator.EQUALS:
        box_id, compared_id = admitted.casilla_ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_boxes_disagree",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "box": box_id,
                "casilla_value": casilla_values.get(box_id, Decimal(0)),
                "computed_value": casilla_values.get(compared_id, Decimal(0)),
            },
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.EQUALS_SUM:
        total_id, _total, addend_sum = equals_sum_operands(admitted, casilla_values)
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=total_id,
            message_locale_key="application.modelo.findings.printed_total_mismatch",
            message_facts={"predicate_id": predicate.predicate_id, "box": total_id, "printed_sum": addend_sum},
            legal_refs=legal_refs,
        )
    if operator in (
        VerificationPredicateOperator.ADVISORY_WHEN_COMPUTED_DIVERGES,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_DIVERGES,
    ):
        box_id, compared_id = admitted.casilla_ids[-2:]
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_boxes_disagree",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "box": box_id,
                "casilla_value": casilla_values.get(box_id, Decimal(0)),
                "computed_value": casilla_values.get(compared_id, Decimal(0)),
            },
            legal_refs=legal_refs,
        )
    return None


def _named_boxes_finding(
    predicate: VerificationPredicateDefinition,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding | None:
    """The advisory that says which boxes the check read and what it found in them.

    Each operator states its own finding: a box left at zero though the box it
    follows from holds an amount, several boxes holding an amount where the
    design admits only one, a deduction claimed with no date that admits it.
    An operator not named here keeps the general sentence, naming its boxes.
    """
    admitted = _required_parsed_predicate(predicate.expression, route=_ADVISORY_ROUTE)
    operator = admitted.parsed.operator
    ids = admitted.casilla_ids
    legal_refs = tuple(predicate.legal_refs)
    if operator is VerificationPredicateOperator.IMPLIES_NONZERO:
        antecedent_id, box_id = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_box_zero_while_source_positive",
            message_facts={"predicate_id": predicate.predicate_id, "box": box_id, "source_box": antecedent_id},
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.IMPLIES_ANY_NONZERO:
        source_id, *consequent_ids = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=source_id,
            message_locale_key="application.modelo.findings.advisory_boxes_zero_while_source_positive",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "source_box": source_id,
                "boxes": BOX_LIST_SEPARATOR.join(consequent_ids),
            },
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.AT_MOST_ONE_POSITIVE:
        positive = [cid for cid in ids if casilla_values.get(cid, Decimal(0)) > Decimal(0)]
        named = positive or list(ids)
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=named[0],
            message_locale_key="application.modelo.findings.advisory_only_one_box_applies",
            message_facts={"predicate_id": predicate.predicate_id, "boxes": BOX_LIST_SEPARATOR.join(named)},
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.ADVISORY_WHEN_POSITIVE:
        (box_id,) = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_box_positive_review",
            message_facts={"predicate_id": predicate.predicate_id, "box": box_id},
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.DEDUCCION_REQUIRES_ADQUISICION_BEFORE and admitted.cutoff is not None:
        box_id, acquisition_id, construction_id = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_deduction_without_admitting_date",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "box": box_id,
                "acquisition_box": acquisition_id,
                "construction_box": construction_id,
                "cutoff_date": admitted.cutoff.isoformat(),
            },
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO:
        option_id, box_id = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_option_expects_amount",
            message_facts={"predicate_id": predicate.predicate_id, "box": box_id, "option_box": option_id},
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO:
        option_id, box_id = ids
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.ADVISORY,
            severity=ModeloVerificationFindingSeverity.WARNING,
            casilla_id=box_id,
            message_locale_key="application.modelo.findings.advisory_option_expects_zero",
            message_facts={"predicate_id": predicate.predicate_id, "box": box_id, "option_box": option_id},
            legal_refs=legal_refs,
        )
    if not ids:
        return None
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.ADVISORY,
        severity=ModeloVerificationFindingSeverity.WARNING,
        casilla_id=ids[0],
        message_locale_key="application.modelo.findings.registry_advisory_boxes_flagged",
        message_facts={"predicate_id": predicate.predicate_id, "boxes": BOX_LIST_SEPARATOR.join(ids)},
        legal_refs=legal_refs,
    )


def _blocking_predicate_finding(
    predicate: VerificationPredicateDefinition,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding:
    """Build the refusal for a violated registry-authored blocking predicate.

    A violated ``equals_sum`` names its total box and the sum of the boxes the
    design adds into it, so the filer can see the two figures that disagree.
    A violated ``application_equals_present_maximum`` names the amount entered
    and the maximum required, or says the maximum is not yet known.
    A categorical requirement names the missing field with a human message;
    other operators retain their predicate identity.
    """
    legal_refs = tuple(predicate.legal_refs)
    admitted = _required_parsed_predicate(predicate.expression, route=_BLOCKING_ROUTE)
    operator = admitted.parsed.operator
    if operator in (
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_NONZERO,
        VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO,
    ):
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            casilla_id=admitted.casilla_ids[1],
            message_locale_key=(
                "application.modelo.findings.selected_option_requires_zero"
                if operator is VerificationPredicateOperator.CASILLA_EQUALS_IMPLIES_ZERO
                else "application.modelo.findings.selected_option_requires_nonzero"
            ),
            message_facts={},
            legal_refs=legal_refs,
        )
    if operator is VerificationPredicateOperator.APPLICATION_EQUALS_PRESENT_MAXIMUM:
        return _application_maximum_finding(predicate, admitted, casilla_values)
    if operator is VerificationPredicateOperator.APPLICATION_ORDER_IMMATERIAL:
        return _application_order_finding(predicate, admitted, casilla_values)
    if operator is VerificationPredicateOperator.LIMITED_SUBTRACTIONS_RESPECT_FLOOR:
        return _floor_subtraction_finding(predicate, admitted, casilla_values)
    if operator is VerificationPredicateOperator.EQUALS_SUM:
        total_id, _total, addend_sum = equals_sum_operands(admitted, casilla_values)
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            casilla_id=total_id,
            message_locale_key="application.modelo.findings.printed_total_mismatch",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "box": total_id,
                "printed_sum": addend_sum,
            },
            legal_refs=legal_refs,
        )
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id=admitted.casilla_ids[0] if len(admitted.casilla_ids) == 1 else None,
        message_locale_key="application.modelo.findings.cross_casilla_invariant_violated",
        message_facts={"predicate_id": predicate.predicate_id},
        legal_refs=legal_refs,
    )


def _application_maximum_finding(
    predicate: VerificationPredicateDefinition,
    admitted: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding:
    """Refuse an application that is not the required maximum, or whose maximum is unknown.

    The finding sits on the application box. A known maximum names both the
    entered amount and the amount required; an unknown one says the required
    amount cannot be worked out yet, so it blocks instead of passing.
    """
    application_id, maximum_id = admitted.casilla_ids
    legal_refs = tuple(predicate.legal_refs)
    if maximum_id not in casilla_values:
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            casilla_id=application_id,
            message_locale_key="application.modelo.findings.required_maximum_unresolved",
            message_facts={"predicate_id": predicate.predicate_id, "box": application_id},
            legal_refs=legal_refs,
        )
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id=application_id,
        message_locale_key="application.modelo.findings.application_not_required_maximum",
        message_facts={
            "predicate_id": predicate.predicate_id,
            "box": application_id,
            "casilla_value": casilla_values.get(application_id, Decimal(0)),
            "computed_value": casilla_values[maximum_id],
        },
        legal_refs=legal_refs,
    )


def _application_order_finding(
    predicate: VerificationPredicateDefinition,
    admitted: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding:
    """Refuse filing grade where the amount applied from each origin year turns on an order no text states.

    The finding names the capacity and the pending total it falls short of, or
    says the capacity is not yet known; the calculation itself stands.
    """
    capacity_id, *stock_ids = admitted.casilla_ids
    pending = sum(
        (value for cid in stock_ids if (value := casilla_values.get(cid, Decimal(0))) > Decimal(0)), Decimal(0)
    )
    legal_refs = tuple(predicate.legal_refs)
    if capacity_id not in casilla_values:
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            message_locale_key="application.modelo.findings.application_order_capacity_unresolved",
            message_facts={"predicate_id": predicate.predicate_id, "pending_total": pending},
            legal_refs=legal_refs,
        )
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        message_locale_key="application.modelo.findings.application_order_unsettled",
        message_facts={
            "predicate_id": predicate.predicate_id,
            "capacity": casilla_values[capacity_id],
            "pending_total": pending,
        },
        legal_refs=legal_refs,
    )


def _floor_subtraction_finding(
    predicate: VerificationPredicateDefinition,
    admitted: AdmittedPredicate,
    casilla_values: Mapping[CasillaId, Decimal],
) -> ModeloVerificationFinding:
    """Refuse limited subtractions that go below the floor, or a subtraction no text classifies.

    A breach is certain whatever the unclassified boxes turn out to be, since
    every subtraction only lowers the result, so it is the finding reported when
    both could apply. It sits on the floor box and names the floor, the limited
    total and what is left after it. An unresolved finding sits on the first
    unclassified box that carries an amount and names every such box.
    """
    reading = floor_subtraction_reading(admitted, casilla_values)
    legal_refs = tuple(predicate.legal_refs)
    if not (reading.breached or reading.unresolved):
        raise ValueError("a floor-subtraction finding needs a breached or unresolved reading")
    if reading.breached:
        return ModeloVerificationFinding(
            kind=ModeloVerificationFindingKind.BLOCKING_RULE,
            severity=ModeloVerificationFindingSeverity.BLOCKING,
            casilla_id=reading.floor_id,
            message_locale_key="application.modelo.findings.limited_subtractions_below_floor",
            message_facts={
                "predicate_id": predicate.predicate_id,
                "box": reading.floor_id,
                "floor_value": reading.floor,
                "limited_total": reading.limited_total,
                "after_limited": reading.after_limited,
            },
            legal_refs=legal_refs,
        )
    return ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.BLOCKING_RULE,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id=reading.unresolved_ids[0],
        message_locale_key="application.modelo.findings.floor_subtraction_unresolved",
        message_facts={
            "predicate_id": predicate.predicate_id,
            "box": reading.unresolved_ids[0],
            "boxes": BOX_LIST_SEPARATOR.join(reading.unresolved_ids),
            "floor_box": reading.floor_id,
        },
        legal_refs=legal_refs,
    )


def _selected_revision_verification_predicates(
    *,
    modelo: str,
    filing_year: int,
    period: str,
    query_service: RegistryQueryService | None = None,
    operation: PinnedAuthorityOperation,
    as_of: _date | None = None,
) -> tuple[VerificationPredicateDefinition, ...]:
    """Read predicate instances from the revision selected by registry query."""
    if query_service is not None:
        revision = query_service.resolve_revision_for_scope(
            modelo,
            filing_year=filing_year,
            period=period,
            as_of=as_of,
        ).revision
    else:
        revision = operation.revision_for_context(
            modelo,
            filing_year=filing_year,
            period=period,
            on=as_of,
        )
    return tuple(revision.verification_predicates)


# Predicate instances, finding reasons, operands, and legal references are
# supplied by the selected ``RegistrySnapshot.revision`` at the verification
# action boundary.  This module deliberately retains only the generic
# predicate operators and finding projection; it does not author predicate
# facts or provide a fallback catalogue.
def evaluate_verification_predicates(
    predicates: tuple[VerificationPredicateDefinition, ...] | None,
    casilla_values: Mapping[CasillaId, Decimal],
    profile: TaxpayerProfile,
    text_values: Mapping[CasillaId, str] = MappingProxyType({}),
    blocking_finding_observer: Callable[
        [ModeloVerificationFinding, VerificationPredicateDefinition],
        None,
    ]
    | None = None,
    *,
    modelo: str | None = None,
    filing_year: int | None = None,
    period: str | None = None,
    query_service: RegistryQueryService | None = None,
    operation: PinnedAuthorityOperation,
    as_of: _date | None = None,
    declared_casilla_ids: Collection[CasillaId] | None = None,
    fact_date: _date | None = None,
) -> list[ModeloVerificationFinding]:
    """Evaluate Layer 2 cross-casilla predicates into verification findings.

    ``predicates`` are
    :class:`~domain.calculations.registry.schema_verification.VerificationPredicateDefinition`
    entries from the selected registry snapshot. The returned records are
    :class:`~ModeloVerificationFinding` values.

    ``text_values`` carries operator-entered raw strings (e.g.
    :attr:`~CalculationRevision.input_values_by_casilla_id`),
    independent of the Decimal ``casilla_values`` projection. It defaults to an
    empty mapping and is consumed by text-aware advisory operators and the
    categorical nonzero blocking rule.

    ``BLOCKING_RULE`` predicates use negative logic: the predicate expression must
    hold, and a violation emits a BLOCKING finding. ``ADVISORY`` predicates use
    affirmative logic: when their condition fires, the operator receives a
    WARNING-severity ADVISORY finding and the verified-complete grant remains
    possible if no blocking findings exist.

    ``profile`` is a :class:`~domain.deadlines.models.TaxpayerProfile` threaded
    through to support profile-state-aware predicate operators such as
    ``profile_field_required`` and ``profile_flag_enabled``. Casilla-only
    operators ignore the parameter.

    ``fact_date`` is the date the return's facts belong to, read by an
    applicability filter that decides a tax fact such as the regime a
    residency carries; such a filter refuses when it is absent.

    ``declared_casilla_ids`` is the selected revision's hydrated casilla set
    (inherited casillas included). When given, a blocking predicate naming a
    casilla outside it is refused as malformed before any evaluation. When
    omitted the caller owns that check, and
    :func:`evaluate_predicate_expression` alone never has the set.

    See Also:
        :func:`evaluate_predicate_expression`:
            Evaluates the blocking-rule predicate DSL.
        :func:`evaluate_advisory_predicate_fires`:
            Evaluates the advisory predicate DSL.
        :func:`~cadrumo.application.modelo.verification_report_facts.classify_verification_outcome`:
            Converts finding severity into report completeness and grant status.
    """
    if predicates is None:
        if modelo is None or filing_year is None or period is None:
            raise ValueError("predicate evaluation requires a selected registry revision")
        predicates = _selected_revision_verification_predicates(
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            query_service=query_service,
            operation=operation,
            as_of=as_of,
        )

    if not predicates:
        return []

    if declared_casilla_ids is not None:
        _refuse_undeclared_blocking_casillas(predicates, declared_casilla_ids)
    return _evaluate_selected_predicate_findings(
        predicates,
        casilla_values,
        profile,
        text_values,
        blocking_finding_observer,
        fact_date=fact_date,
        authority=operation,
    )


def _evaluate_selected_predicate_findings(
    predicates: tuple[VerificationPredicateDefinition, ...],
    casilla_values: Mapping[CasillaId, Decimal],
    profile: TaxpayerProfile,
    text_values: Mapping[CasillaId, str],
    blocking_finding_observer: Callable[[ModeloVerificationFinding, VerificationPredicateDefinition], None] | None,
    *,
    fact_date: _date | None,
    authority: GovernedFactSource,
) -> list[ModeloVerificationFinding]:
    """Preserve registry predicate order and notify only after a blocking finding."""
    findings: list[ModeloVerificationFinding] = []
    for predicate in predicates:
        if predicate.finding_kind == "ADVISORY":
            # ADVISORY predicates fire a WARNING finding when their condition IS met
            # (affirmative logic — opposite of BLOCKING_RULE predicates).
            if evaluate_advisory_predicate_fires(
                predicate.expression, casilla_values, text_values, profile, fact_date=fact_date, authority=authority
            ):
                findings.append(advisory_predicate_finding(predicate, casilla_values))
        else:
            if not evaluate_predicate_expression(
                predicate.expression, casilla_values, profile, text_values, fact_date=fact_date, authority=authority
            ):
                finding = _blocking_predicate_finding(predicate, casilla_values)
                findings.append(finding)
                if blocking_finding_observer is not None:
                    blocking_finding_observer(finding, predicate)
    return findings
