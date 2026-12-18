"""New-declaration choices from the pinned registry's supported legal windows.

A revision that declares filing schedules files each period only under the
schedule the taxpayer's own facts select, such as a monthly or a quarterly
family. The choices keep only the periods of the family the profile selects;
while a fact deciding the family is unanswered, every period it decides stays
offered and names that fact, so the choice is neither guessed nor hidden.
A modelo the profile leaves undecided (an ``INCOMPLETE`` applicability) is
offered the same way, naming the unanswered facts its applicability reads.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date
from threading import Lock
from typing import TYPE_CHECKING, Final

from ...core.period import Period
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict, ModeloApplicability
from ...domain.calculations.registry.errors import NoRevisionForPeriodError
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.calculations.registry.schedules import (
    applicable_filing_schedules,
    schedule_fields_decided_by_period_operations,
    unresolved_schedule_deciding_fields,
)
from ...domain.calculations.registry.temporal import select_revision_metadata
from ...domain.deadlines.effective_close import resolve_effective_filing_deadline
from ...domain.deadlines.errors import DeadlineValidationError, ProfileError
from ...domain.user_profile.errors import UserProfileValidationError
from ..overview.calendar_warnings import calendar_applicability_profile_keys_for_modelo
from ..user_profile.profile_read_recorder import active_profile_read_recorder
from ..user_profile.projections import record_to_path_values
from .work_create_policy import (
    BLOCKING_APPLICABILITY_VERDICTS,
    derive_work_applicability,
    project_work_taxpayer,
    work_profile_as_of,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.authority_artifact import AuthorityGenerationPin
    from ...domain.calculations.registry.temporal import RevisionSelectionMetadata
    from ...domain.deadlines.models import TaxpayerProfile
    from ...domain.user_profile.schema import ProfileSchemaDefinition
    from ...domain.user_profile.values import UserProfileRecord


@dataclass(frozen=True, slots=True)
class DeclarationTarget:
    """An admitted natural filing coordinate; the picker never accepts arbitrary years.

    ``profile_requirements`` holds the dotted profile paths of the unanswered
    facts that decide whether this period's filing schedule applies, or whether
    the modelo applies at all that year; empty when the profile already decides
    both or the revision declares no schedule.
    """

    modelo: str
    period: Period
    profile_requirements: tuple[str, ...] = ()
    #: Why the profile positively rules this modelo out for the year, the creation gate's own reason; the
    #: address stays offered so the filer reads it, and is not created. ``None`` when it may be created.
    not_applicable_reason: str | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class AdmittedDeclarationCoordinate:
    """One modelo period the envelope admits, with the revision that files it."""

    modelo: str
    period: Period
    revision: RevisionSelectionMetadata


#: Each generation's admitted coordinates, in offer order. They hold nothing of
#: a taxpayer, yet each profile's first offer selected a revision for every
#: modelo, envelope year and period again. Keyed by the generation's identity,
#: bounded to a few generations.
_ADMITTED_COORDINATES: OrderedDict[AuthorityGenerationPin, tuple[AdmittedDeclarationCoordinate, ...]] = OrderedDict()
_ADMITTED_COORDINATES_LIMIT: Final = 4
_ADMITTED_COORDINATES_LOCK: Final = Lock()


def admitted_declaration_coordinates(operation: PinnedAuthorityOperation) -> tuple[AdmittedDeclarationCoordinate, ...]:
    """Every modelo period the envelope admits under ``operation``, selected once per generation."""
    key = operation.pin()
    with _ADMITTED_COORDINATES_LOCK:
        cached = _ADMITTED_COORDINATES.get(key)
        if cached is not None:
            _ADMITTED_COORDINATES.move_to_end(key)
            return cached
    support = operation.supported_filing_years()
    coordinates: list[AdmittedDeclarationCoordinate] = []
    for modelo in sorted(operation.modelo_ids()):
        directory = operation.modelo_directory(modelo)
        codes = sorted(
            {str(window.period.code) for revision in directory.revisions for window in revision.deadline_windows}
        )
        for year in support.years:
            for code in codes:
                period = Period.from_year_and_code(year, code)
                try:
                    revision = select_revision_metadata(
                        directory, filing_year=period.filing_year, period=period.registry_token, support=support
                    )
                except NoRevisionForPeriodError:
                    continue
                coordinates.append(AdmittedDeclarationCoordinate(modelo, period, revision))
    selected = tuple(coordinates)
    with _ADMITTED_COORDINATES_LOCK:
        _ADMITTED_COORDINATES[key] = selected
        _ADMITTED_COORDINATES.move_to_end(key)
        while len(_ADMITTED_COORDINATES) > _ADMITTED_COORDINATES_LIMIT:
            _ADMITTED_COORDINATES.popitem(last=False)
    return selected


def declaration_targets(
    operation: PinnedAuthorityOperation, *, profile: UserProfileRecord | None
) -> tuple[DeclarationTarget, ...]:
    """Every modelo period the registry envelope admits, narrowed to the filing family the profile selects.

    A modelo's periods are those its editions declare filing windows for. Each is offered in every
    envelope year the resolver answers, a year without its own edition projected from the nearest
    authored one; a year before the modelo's declared inception is refused there and not offered.

    With ``profile``, the selected revision's filing schedules narrow its periods to the family the
    profile selects. A profile the taxpayer projection refuses, or no profile, decides no family,
    and every admitted period is offered.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`,
    :class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
    """
    schema = operation.profile_schema()
    today = today_madrid()
    taxpayers: dict[date | None, TaxpayerProfile | None] = {}
    # The projection reads the profile as of a date only through the facts in
    # force then, so dates with the same facts in force share one projection. A
    # recording read notes each date's projection, so it projects every date.
    projected: dict[tuple[bool, ...], TaxpayerProfile | None] = {}
    share_projections = active_profile_read_recorder() is None
    # A revision files the same period token in every year it covers, so one taxpayer's answer is shared.
    requirements: dict[tuple[int, str, int], tuple[str, ...] | None] = {}
    # A taxpayer's verdict on a modelo holds for each of its periods but those the verdict itself dates.
    verdicts: dict[int, dict[tuple[str, bool], ModeloApplicability]] = {}
    unanswered: dict[tuple[str, date | None], tuple[str, ...]] = {}
    targets: list[DeclarationTarget] = []
    for coordinate in admitted_declaration_coordinates(operation):
        modelo, period, revision = coordinate.modelo, coordinate.period, coordinate.revision
        as_of = work_profile_as_of(period, today=today)
        if profile is not None and as_of not in taxpayers:
            in_force = _facts_in_force(profile, as_of)
            if not share_projections or in_force not in projected:
                projected[in_force] = _taxpayer(profile, schema, period=period, today=today, authority=operation)
            taxpayers[as_of] = projected[in_force]
        taxpayer = taxpayers.get(as_of)
        if taxpayer is None:
            target = DeclarationTarget(modelo, period)
        else:
            key = (id(revision), period.registry_token, id(taxpayer))
            if key not in requirements:
                requirements[key] = _schedule_requirements(revision, taxpayer, period=period, schema=schema)
            needed = requirements[key]
            if needed is None:
                continue
            target = DeclarationTarget(modelo, period, needed)
        if taxpayer is not None and profile is not None:
            applicability = derive_work_applicability(
                taxpayer, modelo, period=period, operation=operation, verdicts=verdicts.setdefault(id(taxpayer), {})
            )
            if applicability.verdict in BLOCKING_APPLICABILITY_VERDICTS:
                target = replace(target, not_applicable_reason=applicability.reason)
            elif applicability.verdict is ApplicabilityVerdict.INCOMPLETE:
                if (modelo, as_of) not in unanswered:
                    unanswered[modelo, as_of] = _unanswered_applicability_facts(
                        modelo, profile=profile, as_of=as_of, schema=schema, operation=operation
                    )
                target = _with_requirements(target, unanswered[modelo, as_of])
        targets.append(target)
    return tuple(targets)


def registry_deadline(modelo: str, period: Period, *, operation: PinnedAuthorityOperation) -> date | None:
    """The effective last day the registry's own filing window dates for ``modelo`` and ``period``.

    It is a fact of the address, not of the profile, so a modelo the profile
    has not decided, which its calendar does not list, still has it. ``None``
    when no single window dates the address: none is declared, or windows that
    differ by result or income kind wait for the declaration to say which.
    """
    try:
        deadline = resolve_effective_filing_deadline(modelo, period.filing_year, period, operation=operation)
    except DeadlineValidationError:
        return None
    return None if deadline is None else deadline.closes_on


def _with_requirements(target: DeclarationTarget, paths: tuple[str, ...]) -> DeclarationTarget:
    if not paths:
        return target
    merged = tuple(dict.fromkeys((*target.profile_requirements, *paths)))
    return replace(target, profile_requirements=merged)


def _unanswered_applicability_facts(
    modelo: str,
    *,
    profile: UserProfileRecord,
    as_of: date | None,
    schema: ProfileSchemaDefinition,
    operation: PinnedAuthorityOperation,
) -> tuple[str, ...]:
    """Name the unanswered profile facts behind an incomplete verdict."""
    values = record_to_path_values(profile, as_of=as_of)
    paths: list[str] = []
    for key in calendar_applicability_profile_keys_for_modelo(modelo, operation=operation):
        path = schema.path_for_model_selector(key) or key
        if "." in path and path not in values:
            paths.append(path)
    return tuple(dict.fromkeys(paths))


def _facts_in_force(profile: UserProfileRecord, as_of: date | None) -> tuple[bool, ...]:
    """Which of the profile's facts an ``as_of`` projection keeps: those whose inclusive window contains it."""
    if as_of is None:
        return ()
    return tuple(
        (fact.valid_from is None or fact.valid_from <= as_of) and (fact.valid_to is None or as_of <= fact.valid_to)
        for fact in profile.facts
    )


def _taxpayer(
    profile: UserProfileRecord,
    schema: ProfileSchemaDefinition,
    *,
    period: Period,
    today: date,
    authority: GovernedFactSource,
) -> TaxpayerProfile | None:
    try:
        return project_work_taxpayer(profile, schema=schema, period=period, today=today, authority=authority)
    except (ProfileError, UserProfileValidationError):
        return None


def _schedule_requirements(
    revision: RevisionSelectionMetadata,
    taxpayer: TaxpayerProfile,
    *,
    period: Period,
    schema: ProfileSchemaDefinition,
) -> tuple[str, ...] | None:
    """Say whether ``period`` is offered under the profile's schedules, and what it still needs answered.

    ``None`` drops the period: every schedule filing it fails on an answered
    fact while the profile selects another family of the same revision. A fact
    the period's own operations settle withholds nothing: the filer can open
    the period before it is known, and is asked for it on filing. A
    revision whose schedules the profile selects none of, on answered facts,
    is not narrowed here; whether that modelo applies at all is the calendar's
    and the work gate's to say.
    """
    if not revision.filing_schedules:
        return ()
    token = period.registry_token
    if applicable_filing_schedules(revision, taxpayer, period=token):
        return ()
    unresolved = unresolved_schedule_deciding_fields(revision, taxpayer, period=token)
    if unresolved:
        deferred = schedule_fields_decided_by_period_operations(revision)
        paths = (schema.schedule_predicate_path(predicate) for predicate in unresolved if predicate not in deferred)
        return tuple(dict.fromkeys(path for path in paths if path is not None))
    return None if applicable_filing_schedules(revision, taxpayer) else ()
