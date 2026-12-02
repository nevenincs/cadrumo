"""Join portfolio summaries and legal calendar facts for one grouped filing list, and say each row.

Every frontend lists declarations from these rows: local work, returns due
with no local work, returns the AEAT already holds with no local work linked,
and obligations the coverage only advises. Each row keeps its own result and
local state apart from the AEAT's, and names its next step and its words in
the filer's language, so no frontend classifies a row itself. Whether a
frontend may open or start a row is that frontend's admission to decide; a
step it cannot perform is simply not offered there.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from pydantic import BaseModel, Field

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.user_profile.labels import profile_field_label_key
from ..operations.next_step import OperationOpenProfileFieldStepV1
from ..overview.calendar_models import OverviewAeatSubmissionState, OverviewCalendarRange, OverviewLocalFilingState
from ..overview.coverage import CoverageAdviceReason
from .declaration_targets import DeclarationTarget
from .declarations_calendar import DeclarationsCalendarEntryRefV1
from .declarations_list import (
    DeclarationListGroup,
    DeclarationListNextStep,
    DeclarationListRow,
    aeat_filing_notes,
    applicable_modelos,
    blocking_count,
    calculation_note_words,
    creation_targets,
    group_words,
    is_unlinked_local_draft,
    next_step,
    next_step_words,
    opens_aeat_filing,
    opens_local_work,
    result_words,
    row_days,
    row_help_words,
    starting_creation_targets,
    state_words,
)
from .declarations_workspace_contracts import DeclarationsWorkspaceFilingRefV1
from .filing_projection import ModeloRelatedFilingProjection
from .profile_readiness_gate import open_profile_path_step
from .work_form_header import ModeloFormDeadlineTone, deadline_tone, deadline_words
from .work_form_wording import date_text, modelo_number, modelo_title, period_words

#: The effective close the registry's own filing window dates for a modelo and period, ``None`` when none does.
type RegistryDeadline = Callable[[str, Period], date | None]


class ModeloDeclarationAeatFilingV1(BaseModel):
    """The details a row opens of a return the AEAT holds with no local work linked."""

    model_config = STRICT_FROZEN_CONFIG

    #: That the AEAT confirms the filing, that it need not be filed again, and what cannot be done here yet.
    notes: tuple[str, ...] = Field(min_length=1)


class ModeloDeclarationProfileQuestionV1(BaseModel):
    """One unanswered profile field an undetermined obligation waits on, with the door to that field."""

    model_config = STRICT_FROZEN_CONFIG

    #: The field's label in the filer's language.
    label: str = Field(min_length=1)
    next_step: OperationOpenProfileFieldStepV1


class ModeloDeclarationListRowV1(BaseModel):
    """One row of the declarations list as every frontend shows it, with the AEAT's facts kept apart."""

    model_config = STRICT_FROZEN_CONFIG

    key: str = Field(min_length=1, max_length=128)
    group: DeclarationListGroup
    #: The heading of the row's group, in the filer's language.
    group_words: str
    state: str = Field(min_length=1, max_length=64)
    modelo: str = Field(min_length=1, max_length=16)
    modelo_title: str
    modelo_number: str
    #: The declaration's local work, which a form read opens; ``None`` for a row with no local work.
    work_unit_id: str | None = None
    filing_year: int | None = None
    period_code: str | None = None
    period_words: str | None = None
    #: The registry's effective last day to file, when the calendar knows it, and that day in words.
    deadline: date | None = None
    deadline_text: str | None = None
    #: The days left until the deadline, or the days it is overdue, counted from the calendar's own day;
    #: neither once the row is closed or has no deadline left to meet.
    days_remaining: int | None = Field(default=None, ge=0)
    days_overdue: int | None = Field(default=None, gt=0)
    #: The deadline with the days left, "today" or that it passed, as the declaration's header says it.
    due_words: str | None = None
    #: How urgently the deadline reads, at the header's thresholds.
    due_tone: ModeloFormDeadlineTone | None = None
    state_words: str
    result_words: str | None = None
    next_step: DeclarationListNextStep | None = None
    next_step_words: str | None = None
    #: Whether the step opens the row's own local work, which a frontend offers only where it may open it.
    opens_local_work: bool = False
    blocking_count: int = Field(default=0, ge=0)
    #: Whether choosing the row opens the details of a return the AEAT holds, to read; nothing is linked or sent.
    opens_aeat_filing: bool = False
    #: What choosing a row with no step of its own says, such as why it cannot be opened.
    help_words: str | None = None
    #: What the row's current calculation noted that withholds nothing, such as a box whose zero was proven.
    calculation_notes: tuple[str, ...] = ()
    #: The details the row opens of a return the AEAT holds; set exactly when ``opens_aeat_filing`` is.
    aeat_filing: ModeloDeclarationAeatFilingV1 | None = None
    advice: CoverageAdviceReason | None = None
    #: What the coverage advises, naming the profile fields the obligation waits on where it knows them.
    advice_words: str | None = None
    #: The unanswered profile fields whose answer decides whether this obligation is owed, each with its door.
    profile_questions: tuple[ModeloDeclarationProfileQuestionV1, ...] = ()
    #: Original local work beside a return the AEAT already holds.
    local_draft: bool = False
    local_filing_state: OverviewLocalFilingState | None = None
    aeat_submission_state: OverviewAeatSubmissionState | None = None
    aeat_submitted_at: datetime | None = None
    aeat_needs_check: bool = False
    evidence_conflicted: bool = False
    related_filings: tuple[ModeloRelatedFilingProjection, ...] = ()


def _calendar_details(
    calendar: DeclarationsCalendarEntryRefV1 | None,
) -> tuple[OverviewLocalFilingState | None, OverviewAeatSubmissionState | None, datetime | None, bool, bool]:
    if calendar is None:
        return None, None, None, False, False
    return (
        calendar.local_filing_state,
        calendar.aeat_submission_state,
        calendar.aeat_submitted_at,
        calendar.aeat_needs_check,
        calendar.evidence_conflicted,
    )


def _period_details(period: Period | None, language: OutputLanguage) -> tuple[int | None, str | None, str | None]:
    if period is None:
        return None, None, None
    return period.filing_year, str(period.code), period_words(period, language)


def _deadline_details(
    deadline: date | None, remaining: int | None, overdue: int | None, language: OutputLanguage
) -> tuple[str | None, str | None, ModeloFormDeadlineTone | None]:
    if deadline is None:
        return None, None, None
    due = remaining is not None or overdue is not None
    return (
        date_text(deadline, language),
        deadline_words(deadline, remaining, overdue, language) if due else None,
        deadline_tone(remaining, overdue) if due else None,
    )


def _step_details(
    row: DeclarationListRow, step: DeclarationListNextStep | None, language: OutputLanguage
) -> tuple[str | None, bool]:
    return (None if step is None else next_step_words(row, step, language), step is not None and opens_local_work(step))


def _profile_question(path: str, language: OutputLanguage) -> ModeloDeclarationProfileQuestionV1:
    return ModeloDeclarationProfileQuestionV1(
        label=_profile_field_words(path, language), next_step=open_profile_path_step(path)(language)
    )


def _advice_words(
    row: DeclarationListRow,
    questions: tuple[ModeloDeclarationProfileQuestionV1, ...],
    language: OutputLanguage,
) -> str | None:
    """The coverage's advice, naming the fields the obligation waits on instead of the generic sentence when known."""
    if row.advice is None:
        return None
    if questions:
        return tr(
            "workspace.declarations.list.waiting_for",
            fields="; ".join(question.label for question in questions),
            locale=language.value,
        )
    return tr("workspace.declarations.list.advice." + row.advice.value, locale=language.value)


def worded_list_row(
    row: DeclarationListRow,
    language: OutputLanguage,
    filings: tuple[DeclarationsWorkspaceFilingRefV1, ...] = (),
) -> ModeloDeclarationListRowV1:
    """Say one row in the filer's language, with its step and the AEAT's facts beside its own."""
    step = next_step(row)
    local_state, submission_state, submitted_at, needs_check, conflicted = _calendar_details(row.calendar)
    deadline = row.deadline if row.state != "aeat_unlinked" else None
    remaining, overdue = row_days(row)
    deadline_text, due_words, due_tone = _deadline_details(deadline, remaining, overdue, language)
    filing_year, period_code, period_label = _period_details(row.period, language)
    step_label, open_work = _step_details(row, step, language)
    notes = aeat_filing_notes(row, language)
    questions = tuple(_profile_question(path, language) for path in row.profile_paths)
    return ModeloDeclarationListRowV1(
        key=row.key,
        group=row.group,
        group_words=group_words(row.group, language),
        state=row.state,
        modelo=row.modelo,
        modelo_title=modelo_title(row.modelo, language),
        modelo_number=modelo_number(row.modelo, language),
        work_unit_id=None if row.declaration is None else str(row.declaration.work_unit_id),
        filing_year=filing_year,
        period_code=period_code,
        period_words=period_label,
        deadline=deadline,
        deadline_text=deadline_text,
        days_remaining=remaining,
        days_overdue=overdue,
        due_words=due_words,
        due_tone=due_tone,
        state_words=state_words(row, language),
        result_words=result_words(row, language),
        next_step=step,
        next_step_words=step_label,
        opens_local_work=open_work,
        blocking_count=blocking_count(row),
        opens_aeat_filing=opens_aeat_filing(row),
        help_words=row_help_words(row, language),
        calculation_notes=calculation_note_words(row, language),
        aeat_filing=None if notes is None else ModeloDeclarationAeatFilingV1(notes=notes),
        advice=row.advice,
        advice_words=_advice_words(row, questions, language),
        profile_questions=questions,
        local_draft=is_unlinked_local_draft(row),
        local_filing_state=local_state,
        aeat_submission_state=submission_state,
        aeat_submitted_at=submitted_at,
        aeat_needs_check=needs_check,
        evidence_conflicted=conflicted,
        related_filings=tuple(
            ModeloRelatedFilingProjection.from_reference(filing, language)
            for filing in sorted(filings, key=lambda item: (item.filed_at, item.filing_record_id))
            if str(filing.modelo) == row.modelo and filing.period == row.period and filing.member_nif is None
        ),
    )


class ModeloDeclarationExistingV1(BaseModel):
    """The declaration already at a creation address, which the dialog opens instead of making another."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: str = Field(min_length=1)
    state_words: str


class ModeloDeclarationCreationTargetV1(BaseModel):
    """One modelo and period the new-declaration dialog offers, as the pinned authority admits it."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str = Field(min_length=1, max_length=16)
    modelo_title: str
    filing_year: int
    period_code: str
    period_words: str
    #: The effective last day to file: the calendar's when it lists this address, else the one the registry's
    #: own filing window dates, which a modelo the profile has not decided still has.
    deadline: date | None = None
    deadline_text: str | None = None
    #: Why no deadline is shown, when ``deadline`` is ``None``: no single registry window dates the address and
    #: the profile's calendar could not be read, or lists no deadline for it between the dates it covers.
    deadline_missing_words: str | None = None
    #: Whether the list shows the filer this modelo, so the dialog offers it before being asked to show every one.
    expected: bool
    #: The address the dialog starts on for this modelo: its first return due and not started, else its latest
    #: period already ended, else its earliest.
    suggested: bool = False
    existing: ModeloDeclarationExistingV1 | None = None
    #: The profile facts still unanswered that decide whether this period is filed at all, such as the one
    #: choosing a monthly or a quarterly cadence, each by its label in the filer's language with the door to
    #: its field; empty when the profile decides it.
    profile_requirements: tuple[ModeloDeclarationProfileQuestionV1, ...] = ()
    #: What the dialog says above ``profile_requirements``; ``None`` when they are empty.
    profile_requirements_words: str | None = None
    #: Why the profile rules this modelo out for the year, as the creation gate says it, in the filer's
    #: language; the address is shown so the filer reads it, and is not created. ``None`` when it may be.
    not_applicable_words: str | None = None


def _worded_creation_target(
    target: DeclarationTarget,
    rows: tuple[DeclarationListRow, ...],
    expected: frozenset[str],
    starting: frozenset[DeclarationTarget],
    deadlines: dict[tuple[str, Period], date],
    listed_range: OverviewCalendarRange | None,
    language: OutputLanguage,
    dated_by_registry: RegistryDeadline,
) -> ModeloDeclarationCreationTargetV1:
    existing = next(
        (
            row
            for row in rows
            if row.declaration is not None and row.modelo == target.modelo and row.period == target.period
        ),
        None,
    )
    listed = deadlines.get((target.modelo, target.period))
    deadline = listed if listed is not None else dated_by_registry(target.modelo, target.period)
    requirements = tuple(_profile_question(path, language) for path in target.profile_requirements)
    return ModeloDeclarationCreationTargetV1(
        modelo=target.modelo,
        modelo_title=modelo_title(target.modelo, language),
        filing_year=target.period.filing_year,
        period_code=str(target.period.code),
        period_words=period_words(target.period, language),
        deadline=deadline,
        deadline_text=None if deadline is None else date_text(deadline, language),
        deadline_missing_words=None if deadline is not None else _deadline_missing_words(listed_range, language),
        expected=target.modelo in expected,
        suggested=target in starting,
        existing=None
        if existing is None or existing.declaration is None
        else ModeloDeclarationExistingV1(
            work_unit_id=str(existing.declaration.work_unit_id), state_words=state_words(existing, language)
        ),
        profile_requirements=requirements,
        profile_requirements_words=tr("workspace.declarations.list.new.profile_requirements", locale=language.value)
        if requirements
        else None,
        not_applicable_words=None
        if target.not_applicable_reason is None
        else tr(
            "workspace.declarations.list.new.not_applicable",
            locale=language.value,
            reason=target.not_applicable_reason,
        ),
    )


def _deadline_missing_words(listed_range: OverviewCalendarRange | None, language: OutputLanguage) -> str:
    """Why a period offered is shown without a deadline: the calendar was not read, or lists none for it."""
    if listed_range is None:
        return tr("workspace.declarations.list.new.deadline_missing.calendar_unread", locale=language.value)
    return tr(
        "workspace.declarations.list.new.deadline_missing.not_listed",
        locale=language.value,
        from_date=date_text(listed_range.from_date, language),
        to_date=date_text(listed_range.to_date, language),
    )


def _profile_field_words(path: str, language: OutputLanguage) -> str:
    section_key, field_key = path.split(".", 1)
    return tr(profile_field_label_key(section_key, field_key), locale=language.value)


def worded_creation_targets(
    rows: tuple[DeclarationListRow, ...],
    admitted: tuple[DeclarationTarget, ...],
    language: OutputLanguage,
    *,
    as_of: date,
    dated_by_registry: RegistryDeadline,
    listed_range: OverviewCalendarRange | None = None,
) -> tuple[ModeloDeclarationCreationTargetV1, ...]:
    """Every address the new-declaration dialog offers, said in the filer's language, as of the list's day.

    A period takes the deadline its calendar row lists, else the one ``dated_by_registry`` reads from the
    registry's own filing window for the address, which a modelo the profile leaves undecided still has.
    ``listed_range`` is the span of dates the profile's calendar lists deadlines for, ``None`` when its
    schedule could not be read; a period offered with no deadline from either says which.
    """
    expected = applicable_modelos(rows)
    targets = creation_targets(rows, admitted)
    starting = starting_creation_targets(rows, targets, as_of=as_of)
    deadlines = {
        (row.modelo, row.period): row.calendar.adjusted_closes_on
        for row in rows
        if row.calendar is not None and row.period is not None
    }
    worded: list[ModeloDeclarationCreationTargetV1] = []
    for target in targets:
        worded.append(
            _worded_creation_target(
                target, rows, expected, starting, deadlines, listed_range, language, dated_by_registry
            )
        )
    return tuple(worded)
