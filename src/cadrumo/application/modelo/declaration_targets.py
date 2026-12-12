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

from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING

from ...core.period import Period
from ...core.time.clock import today_madrid
from ...domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ...domain.calculations.registry.errors import NoRevisionForPeriodError
from ...domain.calculations.registry.schedules import (
    applicable_filing_schedules,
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
    from ...domain.calculations.registry.snapshot_globals import SupportedFilingYearsCatalogue
    from ...domain.calculations.registry.temporal import ModeloRevisionDirectory, RevisionSelectionMetadata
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
    support = operation.supported_filing_years()
    schema = operation.profile_schema()
    today = today_madrid()
    taxpayers: dict[date | None, TaxpayerProfile | None] = {}
    # The projection reads the profile as of a date only through the facts in
    # force then, so dates with the same facts in force share one projection. A
    # recording read notes each date's projection, so it projects every date.
    projected: dict[tuple[bool, ...], TaxpayerProfile | None] = {}
    share_projections = active_profile_read_recorder() is None
    targets: list[DeclarationTarget] = []
    for modelo in sorted(operation.modelo_ids()):
        directory = operation.modelo_directory(modelo)
        codes = sorted(
            {str(window.period.code) for revision in directory.revisions for window in revision.deadline_windows}
        )
        for year in support.years:
            for code in codes:
                period = Period.from_year_and_code(year, code)
                as_of = work_profile_as_of(period, today=today)
                if profile is not None and as_of not in taxpayers:
                    in_force = _facts_in_force(profile, as_of)
                    if not share_projections or in_force not in projected:
                        projected[in_force] = _taxpayer(profile, schema, period=period, today=today)
                    taxpayers[as_of] = projected[in_force]
                taxpayer = taxpayers.get(as_of)
                target = _target_for(modelo, directory, period, support=support, taxpayer=taxpayer, schema=schema)
                if target is None:
                    continue
                if taxpayer is not None and profile is not None:
                    applicability = derive_work_applicability(taxpayer, modelo, period=period, operation=operation)
                    if applicability.verdict in BLOCKING_APPLICABILITY_VERDICTS:
                        target = replace(target, not_applicable_reason=applicability.reason)
                    elif applicability.verdict is ApplicabilityVerdict.INCOMPLETE:
                        target = _with_requirements(
                            target,
                            _unanswered_applicability_facts(
                                modelo, profile=profile, as_of=as_of, schema=schema, operation=operation
                            ),
                        )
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


def _target_for(
    modelo: str,
    directory: ModeloRevisionDirectory,
    period: Period,
    *,
    support: SupportedFilingYearsCatalogue,
    taxpayer: TaxpayerProfile | None,
    schema: ProfileSchemaDefinition,
) -> DeclarationTarget | None:
    """The offered target for one modelo period, or ``None`` when no revision admits it or the schedule drops it."""
    try:
        revision = select_revision_metadata(
            directory, filing_year=period.filing_year, period=period.registry_token, support=support
        )
    except NoRevisionForPeriodError:
        return None
    requirements = () if taxpayer is None else _schedule_requirements(revision, taxpayer, period=period, schema=schema)
    return None if requirements is None else DeclarationTarget(modelo, period, requirements)


def _facts_in_force(profile: UserProfileRecord, as_of: date | None) -> tuple[bool, ...]:
    """Which of the profile's facts an ``as_of`` projection keeps: those whose inclusive window contains it."""
    if as_of is None:
        return ()
    return tuple(
        (fact.valid_from is None or fact.valid_from <= as_of) and (fact.valid_to is None or as_of <= fact.valid_to)
        for fact in profile.facts
    )


def _taxpayer(
    profile: UserProfileRecord, schema: ProfileSchemaDefinition, *, period: Period, today: date
) -> TaxpayerProfile | None:
    try:
        return project_work_taxpayer(profile, schema=schema, period=period, today=today)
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
    fact while the profile selects another family of the same revision. A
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
        paths = (schema.schedule_predicate_path(predicate) for predicate in unresolved)
        return tuple(dict.fromkeys(path for path in paths if path is not None))
    return None if applicable_filing_schedules(revision, taxpayer) else ()
