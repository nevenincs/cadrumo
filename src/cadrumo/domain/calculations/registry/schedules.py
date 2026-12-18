"""Filing schedule selection from registry profile predicates.

Evaluates the profile conditions declared on the filing schedules of a
:class:`ModeloRevision`, or of the revision selection metadata that carries
the same schedules, against a profile facts mapping and returns only the
schedules whose predicates are satisfied.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Protocol

from pydantic import ValidationError

from ....core.type_adapters import STRICT_STR_KEYED_MAPPING_ADAPTER
from .errors import RegistryValidationError
from .schema_deadlines import ModeloScheduleDefinition
from .schema_live_verification import ProfilePredicateDefinition, ProfilePredicateOp

__all__ = [
    "FilingScheduleCarrier",
    "applicable_filing_schedules",
    "evaluate_profile_conditions",
    "profile_condition_matches",
    "schedule_fields_decided_by_period_operations",
    "undecided_profile_condition_fields",
    "unresolved_schedule_deciding_fields",
]

IVA_REGIME_PATH: Final[str] = "iva.regime"
_IRPF_ESTIMATION_REGIME_PATH: Final[str] = "irpf.estimation_regime"
TAXPAYER_ENTITY_TYPE_PATH: Final[str] = "taxpayer.entity_type"
_PROFILE_ATTRIBUTE_FACTS: Final[dict[str, tuple[str, bool]]] = {
    IVA_REGIME_PATH: ("iva_regime", True),
    _IRPF_ESTIMATION_REGIME_PATH: ("irpf_estimation_regime", True),
    TAXPAYER_ENTITY_TYPE_PATH: ("entity_type", False),
}


class FilingScheduleCarrier(Protocol):
    """A revision, or its selection metadata, declaring the revision's filing schedules."""

    @property
    def filing_schedules(self) -> tuple[ModeloScheduleDefinition, ...]:
        """Return the declared filing schedules in authored order."""
        ...


def applicable_filing_schedules(
    revision: FilingScheduleCarrier,
    profile_facts: Mapping[str, object] | object,
    *,
    period: str | None = None,
) -> tuple[ModeloScheduleDefinition, ...]:
    """Return :class:`ModeloScheduleDefinition` items whose profile predicates match the supplied facts.

    Args:
        revision: The revision, or its selection metadata, whose filing
            schedules to evaluate.
        profile_facts: Profile facts (mapping or aggregate) consulted by each
            schedule's :class:`ProfilePredicateDefinition` set.
        period: Optional period token; when supplied, schedules whose
            ``periods`` set excludes it are filtered out before predicate
            evaluation.
    """
    matched: list[ModeloScheduleDefinition] = []
    for schedule in revision.filing_schedules:
        if period is not None and period not in schedule.periods:
            continue
        if (
            evaluate_profile_conditions(
                schedule.profile_conditions,
                profile_facts,
                mode=schedule.profile_condition_mode,
            )
            is not None
        ):
            matched.append(schedule)
    return tuple(matched)


def unresolved_schedule_deciding_fields(
    revision: FilingScheduleCarrier,
    profile_facts: Mapping[str, object] | object,
    *,
    period: str,
) -> tuple[str, ...]:
    """Return the unanswered predicate facts that leave ``period`` without a filing schedule.

    A schedule that admits the period but fails only on facts the profile has not
    answered is undecided rather than inapplicable: answering those facts can select
    it. When some schedule already matches, or every schedule for the period fails
    on an answered fact (a genuine cadence mismatch), nothing is unresolved.

    Args:
        revision: The revision, or its selection metadata, whose schedules decide.
        profile_facts: Profile facts consulted by each schedule's predicates.
        period: The period token the filing is for.
    """
    if not revision.filing_schedules or applicable_filing_schedules(revision, profile_facts, period=period):
        return ()
    fields: dict[str, None] = {}
    for schedule in revision.filing_schedules:
        if period not in schedule.periods:
            continue
        fields.update(
            dict.fromkeys(
                undecided_profile_condition_fields(
                    schedule.profile_conditions,
                    profile_facts,
                    mode=schedule.profile_condition_mode,
                ),
            ),
        )
    return tuple(fields)


def schedule_fields_decided_by_period_operations(revision: FilingScheduleCarrier) -> frozenset[str]:
    """Return the predicate facts the period's own operations settle.

    Such a fact, as whether the operations of the quarter pass the amount that
    makes a recapitulative statement monthly, says which schedule files a period
    and is known only as the period goes on. Work on the period can start
    without it; filing the period cannot.
    """
    return frozenset(
        condition.field
        for schedule in revision.filing_schedules
        for condition in schedule.profile_conditions
        if condition.decided_by_period_operations
    )


def undecided_profile_condition_fields(
    conditions: tuple[ProfilePredicateDefinition, ...],
    profile_facts: Mapping[str, object] | object,
    *,
    mode: str,
) -> tuple[str, ...]:
    """Return the unanswered facts that answering could make ``conditions`` match.

    A predicate set that fails only on facts the profile has not answered is
    undecided rather than failed. Under ``"any"`` every unanswered failing
    predicate is reported; under ``"all"`` they are reported only when no
    answered predicate fails. A set that fails on an answered fact under
    ``"all"`` has nothing undecided, and the result is empty.

    Args:
        conditions: The declared predicates, evaluated under ``mode``.
        profile_facts: Profile facts consulted by each predicate.
        mode: ``"all"`` or ``"any"``, as the predicate set declares.
    """
    failing = [condition for condition in conditions if not profile_condition_matches(condition, profile_facts)]
    unanswered = [
        condition.field for condition in failing if resolve_profile_fact(profile_facts, condition.field) is None
    ]
    decidable = bool(unanswered) if mode == "any" else len(unanswered) == len(failing)
    return tuple(dict.fromkeys(unanswered)) if decidable else ()


def evaluate_profile_conditions(
    conditions: tuple[ProfilePredicateDefinition, ...],
    profile_facts: Mapping[str, object] | object,
    *,
    mode: str,
) -> tuple[str, ...] | None:
    """Return matched predicate explanations, or ``None`` when the profile fails."""
    if not conditions:
        return ()
    explanations: list[str] = []
    for condition in conditions:
        if profile_condition_matches(condition, profile_facts):
            explanations.append(condition.explanation)
            continue
        if mode == "all":
            return None
    if mode == "any" and not explanations:
        return None
    return tuple(explanations)


def profile_condition_matches(
    condition: ProfilePredicateDefinition,
    profile_facts: Mapping[str, object] | object,
) -> bool:
    """Return whether one declared predicate matches the supplied profile facts."""
    observed = resolve_profile_fact(profile_facts, condition.field)
    if condition.op == ProfilePredicateOp.EQUALS:
        return observed == condition.value
    if condition.op == ProfilePredicateOp.NOT_EQUALS:
        return observed != condition.value
    if condition.op == ProfilePredicateOp.INCLUDES:
        return _token_set_includes(observed, condition.value, field=condition.field)
    raise RegistryValidationError(f"profile condition uses unsupported op {str(condition.op)!r}")


def _token_set_includes(observed: object, token: object, *, field: str) -> bool:
    """Return whether an observed token set contains ``token``; an absent set matches nothing."""
    if observed is None:
        return False
    if not isinstance(observed, (frozenset, set, tuple)):
        raise RegistryValidationError(f"profile condition on {field!r} uses 'includes' against a non-set value")
    return token in observed


def _resolve_direct_profile_fact(profile_facts: object, field: str) -> tuple[bool, object]:
    """Resolve a predicate from a validated top-level mapping when present."""
    top_level_facts = _profile_fact_mapping(profile_facts)
    if top_level_facts is None or field not in top_level_facts:
        return False, None
    return True, top_level_facts[field]


def _resolve_profile_attribute_fact(profile_facts: object, field: str) -> tuple[bool, object]:
    """Resolve registry dotted paths exposed as flat profile attributes."""
    attribute_specification = _PROFILE_ATTRIBUTE_FACTS.get(field)
    if attribute_specification is None:
        return False, None
    attribute_name, unwrap_enum = attribute_specification
    if not hasattr(profile_facts, attribute_name):
        return False, None
    observed: object = getattr(profile_facts, attribute_name)
    return True, getattr(observed, "value", observed) if unwrap_enum else observed


def _resolve_profile_fact_part(current: object, part: str, field: str) -> object:
    """Resolve one mapping or attribute segment, retaining the canonical refusal."""
    current_mapping = _profile_fact_mapping(current)
    if current_mapping is not None:
        if part not in current_mapping:
            raise RegistryValidationError(f"profile facts missing {field!r}")
        return current_mapping[part]
    if not hasattr(current, part):
        raise RegistryValidationError(f"profile facts missing {field!r}")
    return getattr(current, part)


def _resolve_profile_fact_path(profile_facts: object, field: str) -> object:
    """Resolve a dotted profile path after known flat forms have been tried."""
    current: object = profile_facts
    for part in field.split("."):
        if current is None:
            return None
        current = _resolve_profile_fact_part(current, part, field)
    return current


def resolve_profile_fact(profile_facts: object, field: str) -> object:
    """Resolve one declared schedule predicate against mapping or profile facts."""
    found, observed = _resolve_direct_profile_fact(profile_facts, field)
    if found:
        return observed
    found, observed = _resolve_profile_attribute_fact(profile_facts, field)
    if found:
        return observed
    return _resolve_profile_fact_path(profile_facts, field)


def _profile_fact_mapping(value: object) -> Mapping[str, object] | None:
    """Validate a profile mapping before using values from its dynamic boundary."""
    if not isinstance(value, Mapping):
        return None
    try:
        return STRICT_STR_KEYED_MAPPING_ADAPTER.validate_python(value)
    except ValidationError:
        return None
