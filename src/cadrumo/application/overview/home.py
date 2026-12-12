"""Pure composition of the frontend-neutral Home projection.

The composer accepts results that have already been read by the application
composition root.  It does not resolve repositories, contact AEAT, or import a
frontend.  Zone availability is supplied alongside those results so absence is
never silently presented as a known empty collection or zero count.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Final, Self

from pydantic import BaseModel, Field, NonNegativeInt, computed_field, model_validator

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.identity.hex_ids import WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.ids import ModeloId, RevisionId
from ..modelo.work_form_wording import date_text, period_words
from ..operator_actions.models import DeclaredNextAction
from .calendar_models import (
    OverviewAeatSubmissionState,
    OverviewFilingStatus,
    OverviewLocalFilingState,
    OverviewPeriodState,
    decide_filing_status,
)
from .filing_status_words import filing_status_words

HOME_PREVIEW_LIMIT: Final = 3
"""How many next actions the Home zone previews.

The agenda is not previewed: it lists every open deadline the declarations
list lists, so Home never shows fewer overdue returns than that list.
"""

HOME_REASON_BLOCKED_DEPENDENCY: str = "blocked_dependency"
HOME_REASON_BLOCKED_EVIDENCE: str = "blocked_evidence"
HOME_REASON_BLOCKED_REVIEW: str = "blocked_review"
HOME_REASON_DECLARATION_NEEDS_REVIEW: str = "declaration_needs_review"
HOME_REASON_CALCULATION_OUTDATED: str = "calculation_outdated"
HOME_REASON_EVIDENCE_MISSING: str = "evidence_missing"
HOME_REASON_LEDGER_CLASSIFICATION_PENDING: str = "ledger_classification_pending"


class HomeAvailability(StrEnum):
    """Whether one Home zone can make an authoritative claim."""

    AVAILABLE = "available"
    LOCKED = "locked"
    STALE = "stale"
    NEVER_CAPTURED = "never_captured"
    UNAVAILABLE = "unavailable"
    BEING_PREPARED = "being_prepared"
    """The zone's source is readable, but an answer it needs is still being computed in the background.

    The zone shows only what is current; the figure being prepared is absent,
    never an older value, and the person's view reads Home again when the
    computation has stored it.
    """

    @property
    def is_observable(self) -> bool:
        """Whether the zone holds an observation that can support a claim, current or stale."""
        return self in {HomeAvailability.AVAILABLE, HomeAvailability.STALE}


class HomeSessionPosture(StrEnum):
    """Local profile-custody posture for the current TUI session."""

    NO_PROFILE = "no_profile"
    LOCKED = "locked"
    ACTIVE = "active"
    EXPIRED = "expired"


class HomeDeclarationState(StrEnum):
    """Closed operator-facing lifecycle for a resumable declaration."""

    DRAFT = "draft"
    NEEDS_REVIEW = "needs_review"
    READY = "ready"
    FILED = "filed"
    DISCARDED = "discarded"


class HomeTargetKind(StrEnum):
    """Which Home zone a selected row came from.

    One vocabulary that the production Home screen and the devtools candidate
    prototypes had each written out.  The three members are the three
    selectable zones of :class:`HomeProjectionV1`, so the projection that
    defines those zones is where the vocabulary belongs; a frontend that
    restates it can disagree with the projection it renders.
    """

    ACTION = "action"
    """A row from the next-action zone."""

    DECLARATION = "declaration"
    """A row from the resumable-declaration zone."""

    AGENDA = "agenda"
    """A row from the agenda zone."""


class HomeZoneState(BaseModel):
    """Authority and freshness state shared by every Home zone."""

    model_config = STRICT_FROZEN_CONFIG

    availability: HomeAvailability
    observed_at: datetime | None = None
    reason_code: str | None = Field(default=None, min_length=1, max_length=128)
    missing_profile_paths: tuple[str, ...] = ()
    """Profile paths whose absence is the reason, when the reason is one.

    A zone refused because the profile is incomplete must name what to fill
    in; a reason code alone sends the operator to guess which of dozens of
    fields the refusal meant.
    """
    reason_words: str | None = Field(default=None, min_length=1, max_length=512)
    """The reason said in ``reason_words_language``; served with the projection, absent where the catalogue has none."""
    reason_words_language: OutputLanguage | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _require_honest_availability_evidence(self) -> Self:
        _validate_words_language(self.reason_words, self.reason_words_language)
        _validate_missing_paths_reason(self)
        _validate_reason_matches_availability(self)
        _validate_observation_matches_availability(self)
        return self


def _validate_words_language(words: str | None, language: OutputLanguage | None) -> None:
    if (words is None) != (language is None):
        raise ValueError("served Home words and their language travel together")


def _validate_missing_paths_reason(state: HomeZoneState) -> None:
    if state.missing_profile_paths and state.reason_code is None:
        raise ValueError("missing profile paths explain a reason and require one")


def _validate_reason_matches_availability(state: HomeZoneState) -> None:
    if state.availability is HomeAvailability.AVAILABLE and state.reason_code is not None:
        raise ValueError("an available Home zone cannot carry an unavailability reason")
    if state.availability is not HomeAvailability.AVAILABLE and state.reason_code is None:
        raise ValueError("a non-available Home zone requires a reason code")


def _validate_observation_matches_availability(state: HomeZoneState) -> None:
    if state.availability is HomeAvailability.NEVER_CAPTURED and state.observed_at is not None:
        raise ValueError("a never-captured Home zone cannot carry an observation time")
    if state.availability is HomeAvailability.STALE and state.observed_at is None:
        raise ValueError("a stale Home zone requires its last observation time")


class HomeAccountSession(BaseModel):
    """Non-secret account identity and local custody posture for the header."""

    model_config = STRICT_FROZEN_CONFIG

    posture: HomeSessionPosture
    profile_label: str | None = Field(default=None, min_length=1, max_length=256)
    expires_at: datetime | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_posture_shape(self) -> Self:
        if self.posture is HomeSessionPosture.NO_PROFILE and self.profile_label is not None:
            raise ValueError("a no-profile session cannot carry a profile label")
        if self.posture is not HomeSessionPosture.NO_PROFILE and self.profile_label is None:
            raise ValueError("a selected-profile session requires a profile label")
        if self.posture is not HomeSessionPosture.ACTIVE and self.expires_at is not None:
            raise ValueError("only an active session may carry an expiry")
        return self


class HomeNextAction(BaseModel):
    """Application-ranked action shown without frontend-owned urgency logic."""

    model_config = STRICT_FROZEN_CONFIG

    rank: NonNegativeInt
    action: DeclaredNextAction
    reason_code: str = Field(min_length=1, max_length=128)
    modelo: ModeloId | None = None
    filing_year: FilingYear | None = None
    period: Period | None = None
    action_words: str | None = Field(default=None, min_length=1, max_length=256)
    """What the action does, said in ``words_language``; served with the projection."""
    reason_words: str | None = Field(default=None, min_length=1, max_length=256)
    """Why the action is offered, said in ``words_language``; served with the projection."""
    period_words: str | None = Field(default=None, min_length=1, max_length=128)
    """The period the action names, said in ``words_language``; served with the projection."""
    modelo_words: str | None = Field(default=None, min_length=1, max_length=256)
    """The modelo the action names, by its number and title as the declarations list says it."""
    work_unit_id: WorkUnitId | None = None
    """The declaration the action opens, where it names one; its form offers the action's door."""
    words_language: OutputLanguage | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_complete_natural_address(self) -> Self:
        _validate_words_language(
            self.action_words or self.reason_words or self.period_words or self.modelo_words, self.words_language
        )
        address = (self.modelo, self.filing_year, self.period)
        if any(value is not None for value in address) and not all(value is not None for value in address):
            raise ValueError("a next-action declaration address must be complete or absent")
        if self.period is not None and self.filing_year != self.period.filing_year:
            raise ValueError("next-action filing_year must match its period year")
        return self


class HomeDeclarationResume(BaseModel):
    """Natural declaration address and current revision state for resumption."""

    model_config = STRICT_FROZEN_CONFIG

    work_unit_id: WorkUnitId
    modelo: ModeloId
    filing_year: FilingYear
    period: Period
    name: str = Field(min_length=1, max_length=256)
    state: HomeDeclarationState
    revision_id: RevisionId | None = None
    state_words: str | None = Field(default=None, min_length=1, max_length=128)
    """The state said in ``words_language``; served with the projection."""
    period_words: str | None = Field(default=None, min_length=1, max_length=128)
    """The period said in ``words_language``; served with the projection."""
    modelo_words: str | None = Field(default=None, min_length=1, max_length=256)
    """The modelo by its number and title, as the declarations list says it."""
    words_language: OutputLanguage | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_period_year(self) -> Self:
        _validate_words_language(self.state_words or self.period_words or self.modelo_words, self.words_language)
        if self.filing_year != self.period.filing_year:
            raise ValueError("declaration filing_year must match its period year")
        return self


class HomeLedgerReadiness(BaseModel):
    """The ledger's own counts; zone availability decides whether zero is known.

    ``to_fix`` and ``to_classify`` count movements as the ledger page marks
    them: one the readiness check finds something to fix in, and one still to
    classify. ``documents_to_review`` counts the documents waiting in the
    ledger's review queue, which are not movements.
    """

    model_config = STRICT_FROZEN_CONFIG

    entries: NonNegativeInt
    to_fix: NonNegativeInt | None
    """``None`` exactly while the count is being prepared, in a Ledger zone that says so."""
    to_classify: NonNegativeInt
    documents_to_review: NonNegativeInt
    summary_words: str | None = Field(default=None, min_length=1, max_length=512)
    """The counts said in ``words_language``; served with the projection."""
    words_language: OutputLanguage | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _enforce_subsets(self) -> Self:
        _validate_words_language(self.summary_words, self.words_language)
        if any(value is not None and value > self.entries for value in (self.to_fix, self.to_classify)):
            raise ValueError("Ledger movement counts cannot exceed the entry count")
        return self


class HomeAgendaEntry(BaseModel):
    """One legal filing date with independent local and observed-AEAT axes.

    ``due_on_text`` and ``period_words`` say the date and the period in
    ``words_language`` the way the declarations list says them, so no frontend
    formats a date or a period token itself. An entry Home takes from a
    declarations-list row also carries that row's modelo, deadline and state
    words, and the declaration it opens when it has local work.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: ModeloId
    filing_year: FilingYear
    period: Period
    due_on: date
    period_state: OverviewPeriodState
    local_filing_state: OverviewLocalFilingState
    aeat_submission_state: OverviewAeatSubmissionState
    due_on_text: str = Field(min_length=1, max_length=64)
    period_words: str = Field(min_length=1, max_length=128)
    words_language: OutputLanguage
    filing_status_words: str | None = Field(default=None, min_length=1, max_length=128)
    """The filing status said in ``words_language``, from the decided status."""
    modelo_words: str | None = Field(default=None, min_length=1, max_length=256)
    """The modelo by its number and title, as the declarations list says it."""
    due_words: str | None = Field(default=None, min_length=1, max_length=256)
    """The deadline with the days left or past, as the declarations list says it."""
    state_words: str | None = Field(default=None, min_length=1, max_length=256)
    """Where the declaration stands, as the declarations list says it."""
    work_unit_id: WorkUnitId | None = None
    """The declaration's local work, where it has any."""

    @classmethod
    def worded(
        cls,
        *,
        modelo: ModeloId,
        filing_year: FilingYear,
        period: Period,
        due_on: date,
        period_state: OverviewPeriodState,
        local_filing_state: OverviewLocalFilingState,
        aeat_submission_state: OverviewAeatSubmissionState,
        language: OutputLanguage,
        modelo_words: str | None = None,
        due_words: str | None = None,
        state_words: str | None = None,
        work_unit_id: WorkUnitId | None = None,
    ) -> Self:
        """Build the row with its date, period and filing status said in ``language``."""
        status = decide_filing_status(
            aeat_submission_state=aeat_submission_state,
            local_filing_state=local_filing_state,
            period_state=period_state,
        )
        return cls(
            modelo=modelo,
            filing_year=filing_year,
            period=period,
            due_on=due_on,
            period_state=period_state,
            local_filing_state=local_filing_state,
            aeat_submission_state=aeat_submission_state,
            due_on_text=date_text(due_on, language),
            period_words=period_words(period, language),
            words_language=language,
            filing_status_words=filing_status_words(status, language),
            modelo_words=modelo_words,
            due_words=due_words,
            state_words=state_words,
            work_unit_id=work_unit_id,
        )

    @computed_field
    @property
    def filing_status(self) -> OverviewFilingStatus:
        """The one filing status this row states, from the AEAT evidence Home may show."""
        return decide_filing_status(
            aeat_submission_state=self.aeat_submission_state,
            local_filing_state=self.local_filing_state,
            period_state=self.period_state,
        )


class HomeProjectionV1(BaseModel):
    """Complete immutable input rendered by Home; it performs no reads itself."""

    model_config = STRICT_FROZEN_CONFIG

    generated_at: datetime
    account: HomeAccountSession
    actions_state: HomeZoneState
    actions: tuple[HomeNextAction, ...] = ()
    declarations_state: HomeZoneState
    declarations: tuple[HomeDeclarationResume, ...] = ()
    ledger_state: HomeZoneState
    ledger: HomeLedgerReadiness | None = None
    agenda_state: HomeZoneState
    agenda_evidence_state: HomeZoneState
    agenda: tuple[HomeAgendaEntry, ...] = ()
    messages_state: HomeZoneState
    messages_requiring_attention: NonNegativeInt | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _prevent_unavailable_zones_from_claiming_empty_or_zero(self) -> Self:
        _reject_unavailable_zone_rows(
            (
                (self.actions_state, self.actions, "actions"),
                (self.declarations_state, self.declarations, "declarations"),
                (self.agenda_state, self.agenda, "agenda"),
            )
        )
        _validate_ledger_claim(self.ledger_state, self.ledger)
        _validate_messages_claim(self.messages_state, self.messages_requiring_attention)
        _validate_action_preview(self.actions)
        _validate_agenda_preview(self.agenda)
        _validate_agenda_evidence_claim(self.agenda_evidence_state, self.agenda)
        return self


def _reject_unavailable_zone_rows(
    zone_rows: tuple[tuple[HomeZoneState, tuple[object, ...], str], ...],
) -> None:
    for state, rows, name in zone_rows:
        if state.availability is not HomeAvailability.AVAILABLE and rows:
            raise ValueError(f"a non-available {name} zone cannot carry rows")


def _validate_ledger_claim(state: HomeZoneState, ledger: HomeLedgerReadiness | None) -> None:
    if state.availability is HomeAvailability.AVAILABLE and (ledger is None or ledger.to_fix is None):
        raise ValueError("an available Ledger zone requires every readiness count")
    if state.availability is HomeAvailability.BEING_PREPARED and (ledger is None or ledger.to_fix is not None):
        raise ValueError("a Ledger zone preparing its count to fix shows the current counts and not that one")
    if state.availability not in {HomeAvailability.AVAILABLE, HomeAvailability.BEING_PREPARED} and ledger is not None:
        raise ValueError("a non-available Ledger zone cannot claim readiness counts")


def _validate_messages_claim(state: HomeZoneState, count: NonNegativeInt | None) -> None:
    if state.availability is HomeAvailability.AVAILABLE and count is None:
        raise ValueError("an available Messages zone requires an attention count")
    if state.availability is not HomeAvailability.AVAILABLE and count is not None:
        raise ValueError("a non-available Messages zone cannot claim an attention count")


def _validate_action_preview(actions: tuple[HomeNextAction, ...]) -> None:
    if len(actions) > HOME_PREVIEW_LIMIT:
        raise ValueError("Home may preview at most three next actions")
    ranks = tuple(item.rank for item in actions)
    if ranks != tuple(range(len(actions))):
        raise ValueError("Home next actions require unique contiguous ranks in display order")


def _validate_agenda_preview(agenda: tuple[HomeAgendaEntry, ...]) -> None:
    addresses = tuple((item.modelo, item.filing_year, item.period.registry_token) for item in agenda)
    if len(set(addresses)) != len(addresses):
        raise ValueError("Home agenda entries require unique natural addresses")
    due_dates = tuple(item.due_on for item in agenda)
    if due_dates != tuple(sorted(due_dates)):
        raise ValueError("Home agenda entries must be chronological")


def _validate_agenda_evidence_claim(
    evidence_state: HomeZoneState,
    agenda: tuple[HomeAgendaEntry, ...],
) -> None:
    unobserved = evidence_state.availability in {
        HomeAvailability.LOCKED,
        HomeAvailability.NEVER_CAPTURED,
        HomeAvailability.UNAVAILABLE,
    }
    if unobserved and any(
        item.aeat_submission_state is not OverviewAeatSubmissionState.NOT_OBSERVED for item in agenda
    ):
        raise ValueError("agenda entries cannot claim AEAT submission when AEAT evidence is not observable")


class HomeProjectionInput(BaseModel):
    """Already-local reader results and explicit authority state for Home."""

    model_config = STRICT_FROZEN_CONFIG

    generated_at: datetime
    account: HomeAccountSession
    actions_state: HomeZoneState
    actions: tuple[HomeNextAction, ...] = ()
    declarations_state: HomeZoneState
    declarations: tuple[HomeDeclarationResume, ...] = ()
    ledger_state: HomeZoneState
    ledger_readiness: HomeLedgerReadiness | None = None
    agenda_state: HomeZoneState
    agenda_evidence_state: HomeZoneState
    agenda: tuple[HomeAgendaEntry, ...] = ()
    """The open filing dates, as the declarations list dates them, in chronological order."""
    messages_state: HomeZoneState
    messages_requiring_attention: int | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _reject_duplicate_reader_identities(self) -> Self:
        declaration_ids = tuple(item.work_unit_id for item in self.declarations)
        if len(set(declaration_ids)) != len(declaration_ids):
            raise ValueError("Home declarations require unique work_unit_id values")
        action_keys = tuple(_action_semantic_key(item) for item in self.actions)
        if len(set(action_keys)) != len(action_keys):
            raise ValueError("Home actions require unique semantic identities")
        return self


def compose_home_projection(source: HomeProjectionInput) -> HomeProjectionV1:
    """Compose one immutable Home snapshot from canonical local read models."""
    return HomeProjectionV1(
        generated_at=source.generated_at,
        account=source.account,
        actions_state=source.actions_state,
        actions=_rank_actions(source.actions),
        declarations_state=source.declarations_state,
        declarations=_project_declarations(source.declarations),
        ledger_state=source.ledger_state,
        ledger=source.ledger_readiness,
        agenda_state=source.agenda_state,
        agenda_evidence_state=source.agenda_evidence_state,
        agenda=_project_agenda(source.agenda, evidence_state=source.agenda_evidence_state),
        messages_state=source.messages_state,
        messages_requiring_attention=source.messages_requiring_attention,
    )


def _rank_actions(actions: tuple[HomeNextAction, ...]) -> tuple[HomeNextAction, ...]:
    ordered = sorted(
        actions,
        key=lambda item: (item.rank, _action_semantic_key(item)),
    )[:3]
    return tuple(item.model_copy(update={"rank": rank}) for rank, item in enumerate(ordered))


def _action_semantic_key(item: HomeNextAction) -> str:
    """Canonical ordering identity covering the complete declared action."""
    return item.model_dump_json(exclude={"rank"}, exclude_none=False)


def _project_declarations(declarations: tuple[HomeDeclarationResume, ...]) -> tuple[HomeDeclarationResume, ...]:
    return tuple(
        sorted(
            declarations,
            key=lambda unit: (
                unit.modelo,
                unit.filing_year,
                unit.period.registry_token,
                unit.work_unit_id,
            ),
        )
    )


def _project_agenda(
    agenda: tuple[HomeAgendaEntry, ...],
    *,
    evidence_state: HomeZoneState,
) -> tuple[HomeAgendaEntry, ...]:
    """The entries in date order, claiming no AEAT state where that evidence is not observable."""
    ordered = sorted(
        agenda,
        key=lambda entry: (entry.due_on, entry.modelo, entry.filing_year, entry.period.registry_token),
    )
    if evidence_state.availability.is_observable:
        return tuple(ordered)
    return tuple(
        entry
        if entry.aeat_submission_state is OverviewAeatSubmissionState.NOT_OBSERVED
        else HomeAgendaEntry.worded(
            modelo=entry.modelo,
            filing_year=entry.filing_year,
            period=entry.period,
            due_on=entry.due_on,
            period_state=entry.period_state,
            local_filing_state=entry.local_filing_state,
            aeat_submission_state=OverviewAeatSubmissionState.NOT_OBSERVED,
            language=entry.words_language,
            modelo_words=entry.modelo_words,
            due_words=entry.due_words,
            state_words=entry.state_words,
            work_unit_id=entry.work_unit_id,
        )
        for entry in ordered
    )


__all__ = [
    "HomeProjectionInput",
    "compose_home_projection",
]
