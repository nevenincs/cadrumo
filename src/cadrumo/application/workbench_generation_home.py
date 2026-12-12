"""Pure assembly of one installed-workbench projection generation.

The installed-session composition root owns secure readers and source
projectors.  It supplies the already-loaded, frontend-neutral inputs declared
here; this module joins those inputs into one immutable generation and derives
the Home and search projections through their existing application composers.

An absent reader result is deliberately not represented by an empty tuple or
an empty projection.  ``LOCKED``, ``NEVER_CAPTURED`` and ``UNAVAILABLE`` are
separate source outcomes and carry an explicit refusal.  The output contract
does not retain the source-input models, so raw source facts cannot cross this
assembly boundary accidentally.

Core types:
:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`,
:class:`~cadrumo.domain.invoices.catalogue.InvoiceCatalogue`,
:class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`,
:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`,
:class:`~cadrumo.domain.transactions.models.TransactionCatalogue`,
:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final

from ..core.external_constants import OutputLanguage
from ..core.i18n.render import tr
from ..core.identifier_grammar import NamespacedId
from ..core.time.utc import UtcInstant
from ..domain.modelos.verification_report import (
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
    VerificationReportCatalogue,
)
from ..domain.modelos.work_unit import WorkUnitCatalogue
from .aeat_sync.workspace import AeatSyncWorkspaceProjectionV1
from .ledger.workspace import (
    LedgerWorkspaceArea,
    LedgerWorkspaceProjectionV1,
    LedgerWorkspaceStatus,
)
from .modelo.calculation_screen import calculation_screen_outdated_message_key
from .modelo.declarations_calendar import (
    DeclarationsCalendarProjectionV1,
)
from .modelo.declarations_list import (
    DeclarationListGroup,
    DeclarationListNextStep,
    DeclarationListRow,
    declaration_list_rows,
    declaration_list_state_order_key,
)
from .modelo.declarations_list_projection import ModeloDeclarationListRowV1, worded_list_row
from .modelo.declarations_workspace_contracts import DeclarationsWorkspaceProjectionV1
from .modelo.workspace_models import (
    ModeloWorkspaceProjectionV1,
)
from .operations.error_detail import served_words_language
from .overview.calendar_models import OverviewAeatSubmissionState, OverviewLocalFilingState
from .overview.home import (
    HOME_REASON_BLOCKED_DEPENDENCY,
    HOME_REASON_CALCULATION_OUTDATED,
    HOME_REASON_DECLARATION_NEEDS_REVIEW,
    HOME_REASON_EVIDENCE_MISSING,
    HOME_REASON_LEDGER_CLASSIFICATION_PENDING,
    HomeAccountSession,
    HomeAgendaEntry,
    HomeAvailability,
    HomeDeclarationResume,
    HomeDeclarationState,
    HomeLedgerReadiness,
    HomeNextAction,
    HomeProjectionInput,
    HomeZoneState,
)
from .overview.next_actions import declare_next_action
from .search.workbench import WorkbenchDestinationAdmission, WorkbenchDestinationAdmissionState
from .workbench_generation_calendar import WorkbenchCalendarInputs
from .workbench_generation_contracts import (
    WorkbenchGenerationInputsV1,
    WorkbenchGenerationSourceResultV1,
)


def secure_profile_home_input(
    *,
    observed_at: UtcInstant,
    account_session: HomeAccountSession,
    agenda_evidence_state: HomeZoneState,
    ledger: HomeLedgerCounts | None,
    declarations: HomeDeclarationRows | None,
    ledger_to_fix: int | StoredAnswerFigure | None = None,
    blocked_revision_ids: frozenset[str] = frozenset(),
    agenda_refusal: HomeZoneState | None = None,
) -> HomeProjectionInput:
    """Assemble Home from the authorities this session actually read.

    Each zone carries its own state. A zone with no installed reader stays
    UNAVAILABLE and names what is missing, because a Home that renders an
    unread authority as an empty list is indistinguishable from one whose
    operator genuinely has nothing outstanding.

    The declarations, their next steps and the filing dates are the rows the
    declarations list shows, so Home names the same declarations, in the same
    words and with the same deadlines, as that list. ``ledger`` is the ledger's
    own counts, ``None`` when no ledger store was read; ``ledger_to_fix`` is
    its readiness count of movements to fix, ``None`` when it was not
    measured, and :attr:`StoredAnswerFigure.BEING_PREPARED` while a
    background refresh is computing it: the zone then shows the other counts,
    which are current, and says that one is being prepared.
    """

    def unavailable(reason_code: str) -> HomeZoneState:
        return HomeZoneState(availability=HomeAvailability.UNAVAILABLE, reason_code=reason_code)

    def never_captured(reason_code: str) -> HomeZoneState:
        """A zone whose source is readable but has never been captured.

        Distinct from `unavailable`, which says the reader cannot answer. An
        operator reading "unavailable" looks for something broken; one reading
        "never captured" knows the data is simply not here yet and that a pull
        is what produces it. Collapsing the two hides the only action that
        would resolve the zone.
        """
        return HomeZoneState(availability=HomeAvailability.NEVER_CAPTURED, reason_code=reason_code)

    available = HomeZoneState(availability=HomeAvailability.AVAILABLE, observed_at=observed_at)
    declarations_state = (
        available
        if declarations is not None
        else unavailable("workbench.home.declarations_resume_projector_unavailable")
    )
    addressed = home_declaration_actions(declarations, blocked_revision_ids)
    cross_cutting = home_ledger_actions(ledger)
    actions = (
        None
        if cross_cutting is None
        else (
            *addressed,
            *(item.model_copy(update={"rank": len(addressed) + offset}) for offset, item in enumerate(cross_cutting)),
        )
    )
    actions_state = available if actions is not None else unavailable("workbench.home.actions_projector_unavailable")
    readiness = home_ledger_readiness(ledger, ledger_to_fix)
    if readiness is not None and readiness.to_fix is None:
        ledger_state = HomeZoneState(
            availability=HomeAvailability.BEING_PREPARED, reason_code=LEDGER_READINESS_BEING_PREPARED
        )
    elif readiness is not None:
        ledger_state = available
    elif ledger is not None and ledger_to_fix is None:
        ledger_state = unavailable(LEDGER_READINESS_UNMEASURED)
    else:
        ledger_state = unavailable("workbench.ledger.snapshot_projector_unavailable")
    if agenda_refusal is not None:
        agenda_state = agenda_refusal
    elif declarations is None:
        agenda_state = unavailable("workbench.home.agenda_projector_unavailable")
    else:
        agenda_state = available
    agenda = home_agenda(declarations, evidence_state=agenda_evidence_state) if agenda_refusal is None else ()

    return HomeProjectionInput(
        generated_at=observed_at,
        account=account_session,
        actions_state=actions_state,
        actions=actions or (),
        declarations_state=declarations_state,
        declarations=() if declarations is None else declarations.resumes,
        ledger_state=ledger_state,
        agenda_state=agenda_state,
        ledger_readiness=readiness,
        agenda=agenda,
        # The AEAT side of the agenda is whatever the evidence read concluded,
        # not a separate refusal: before any pull it is NEVER CAPTURED, and
        # Home must say that rather than call the whole zone unavailable.
        agenda_evidence_state=agenda_evidence_state,
        # AEAT notifications exist only once a pull has persisted a snapshot, so
        # before that the reader is fine and the DATA is absent. The previous
        # code called this reader-unavailable, which named the wrong thing and
        # pointed the operator at a fault that does not exist.
        messages_state=never_captured("workbench.home.messages_never_pulled"),
    )


LEDGER_READINESS_UNMEASURED: Final = "workbench.home.ledger_readiness_unmeasured"
"""The ledger was read but its readiness check did not run, so no count of movements to fix is known."""

LEDGER_READINESS_BEING_PREPARED: Final = "workbench.home.ledger_readiness_being_prepared"
"""The ledger's count of movements to fix is being computed in the background; the other counts are current."""

AGENDA_BEING_PREPARED: Final = "workbench.home.agenda_being_prepared"
"""The filing dates wait for the invoices' payer-fact answers, which are being computed in the background."""


class StoredAnswerFigure(Enum):
    """A Home figure answered from a stored answer that is not current yet."""

    BEING_PREPARED = "being_prepared"
    """A background refresh is computing it; no older value stands in for it."""


@dataclass(frozen=True, slots=True)
class HomeLedgerCounts:
    """The ledger counts Home shows and offers work from; ``None`` where a count was not measured.

    A count is an integer only when somebody looked: an unmeasured count is
    ``None``, never the zero a genuinely empty ledger area reports.
    """

    entries: int | None
    to_classify: int | None
    documents_to_review: int | None


def home_ledger_counts(ledger: LedgerWorkspaceProjectionV1 | None) -> HomeLedgerCounts | None:
    """Home's counts as the Ledger workspace measured them, or nothing when no ledger was read.

    An area the workspace lacks or reports UNMEASURED gives ``None``: its
    `item_count` is a plain integer, so an unmeasured area reports the same
    zero a finished one does.
    """
    if ledger is None:
        return None
    by_area = {state.area: state for state in ledger.areas}

    def measured(area: LedgerWorkspaceArea) -> int | None:
        state = by_area.get(area)
        if state is None or state.status is LedgerWorkspaceStatus.UNMEASURED:
            return None
        return state.item_count

    return HomeLedgerCounts(
        entries=measured(LedgerWorkspaceArea.ENTRIES),
        to_classify=measured(LedgerWorkspaceArea.CLASSIFICATION),
        documents_to_review=measured(LedgerWorkspaceArea.EVIDENCE),
    )


def home_ledger_readiness(
    ledger: HomeLedgerCounts | None, to_fix: int | StoredAnswerFigure | None
) -> HomeLedgerReadiness | None:
    """Home's Ledger counts, or nothing when any of them was not measured.

    The counts are the ledger's own: its entries, the movements its readiness
    check finds something to fix in (``to_fix``), the movements still to
    classify and the documents waiting for review. Home renders these as bare
    numbers with no room to qualify them, so an unmeasured count makes the
    whole readiness block refuse rather than publish a zero the operator would
    read as a finding. A count being prepared is carried as ``None`` beside
    the current counts, and its zone says it is being prepared.
    """
    if (
        ledger is None
        or to_fix is None
        or ledger.entries is None
        or ledger.to_classify is None
        or ledger.documents_to_review is None
    ):
        return None
    return HomeLedgerReadiness(
        entries=ledger.entries,
        to_fix=None if isinstance(to_fix, StoredAnswerFigure) else to_fix,
        to_classify=ledger.to_classify,
        documents_to_review=ledger.documents_to_review,
    )


HOME_DECLARATION_STATES: Final[Mapping[str, HomeDeclarationState]] = MappingProxyType(
    {
        # Read from the declarations list's own row states, so Home's closed
        # state and its words agree with that list. Nothing reads READY but a
        # declaration the list shows checked; telling an operator a declaration
        # is ready when nobody verified it is a filing-grade harm.
        "draft": HomeDeclarationState.DRAFT,
        "calculated": HomeDeclarationState.NEEDS_REVIEW,
        "blocked": HomeDeclarationState.NEEDS_REVIEW,
        "unreadable": HomeDeclarationState.NEEDS_REVIEW,
        "checked": HomeDeclarationState.READY,
        "recorded": HomeDeclarationState.FILED,
        "superseded": HomeDeclarationState.FILED,
        "discarded": HomeDeclarationState.DISCARDED,
    }
)
"""How a declarations-list row with local work reads on Home."""


@dataclass(frozen=True, slots=True)
class HomeListRow:
    """One declarations-list row, as the list holds it and as the list says it."""

    row: DeclarationListRow
    worded: ModeloDeclarationListRowV1


@dataclass(frozen=True, slots=True)
class HomeDeclarationRows:
    """The declarations list's rows in its order, and the declarations Home offers to resume from them."""

    rows: tuple[HomeListRow, ...]
    resumes: tuple[HomeDeclarationResume, ...]
    language: OutputLanguage
    """The language the rows are said in."""


def home_declaration_rows(
    declarations: DeclarationsWorkspaceProjectionV1 | None,
    calendar: DeclarationsCalendarProjectionV1,
    work_units: WorkUnitCatalogue,
    language: OutputLanguage,
) -> HomeDeclarationRows | None:
    """The declarations list's rows, said as the list says them, or nothing when the workspace is refused.

    The resumable declarations are the rows with open local work: a return
    recorded, replaced or discarded has nothing left to resume, and a row with
    no local work is a filing date, which the agenda lists.
    """
    if declarations is None:
        return None
    current_by_unit = {
        revision.work_unit_id: revision.calculation_revision_id
        for revision in declarations.calculation_revisions
        if revision.is_current
    }
    rows = tuple(
        HomeListRow(row=row, worded=worded_list_row(row, language, declarations.filings))
        for row in sorted(declaration_list_rows(declarations, calendar), key=declaration_list_state_order_key)
    )
    resumes: list[HomeDeclarationResume] = []
    for item in rows:
        declaration = item.row.declaration
        if declaration is None or item.row.group is DeclarationListGroup.RECORDED:
            continue
        unit = work_units.work_units.get(declaration.work_unit_id)
        if unit is None:
            # The declaration names a work unit this session did not load, so
            # the row cannot be resumed honestly and the zone refuses rather
            # than inventing one.
            return None
        resumes.append(
            HomeDeclarationResume(
                work_unit_id=declaration.work_unit_id,
                modelo=declaration.modelo,
                filing_year=declaration.filing_year,
                period=declaration.period,
                name=unit.name,
                state=HOME_DECLARATION_STATES[item.row.state],
                revision_id=current_by_unit.get(declaration.work_unit_id),
                state_words=item.worded.state_words,
                period_words=item.worded.period_words,
                modelo_words=item.worded.modelo_title,
                words_language=language,
            )
        )
    return HomeDeclarationRows(rows=rows, resumes=tuple(resumes), language=language)


def home_agenda(
    declarations: HomeDeclarationRows | None,
    *,
    evidence_state: HomeZoneState,
) -> tuple[HomeAgendaEntry, ...]:
    """Every deadline the declarations list still counts down or counts as passed, once per address.

    A row the list shows without days left or past -- closed, held by the
    AEAT, or with an unknown close -- has no date to meet, and is left out as
    the list leaves it out of its own count.
    """
    if declarations is None:
        return ()
    evidence_observable = evidence_state.availability.is_observable
    entries: dict[tuple[str, int, str], HomeAgendaEntry] = {}
    for item in declarations.rows:
        calendar, worded = item.row.calendar, item.worded
        if calendar is None or (worded.days_remaining is None and worded.days_overdue is None):
            continue
        address = (str(calendar.modelo), calendar.filing_year, calendar.period.registry_token)
        if address in entries:
            continue
        submitted = calendar.aeat_submission_state
        entries[address] = HomeAgendaEntry.worded(
            modelo=calendar.modelo,
            filing_year=calendar.filing_year,
            period=calendar.period,
            due_on=calendar.adjusted_closes_on,
            period_state=calendar.user_state,
            local_filing_state=calendar.local_filing_state or OverviewLocalFilingState.NOT_READY_TO_FILE,
            aeat_submission_state=(
                submitted if submitted is not None and evidence_observable else OverviewAeatSubmissionState.NOT_OBSERVED
            ),
            language=declarations.language,
            modelo_words=worded.modelo_title,
            due_words=worded.due_words,
            state_words=worded.state_words,
            work_unit_id=None if item.row.declaration is None else item.row.declaration.work_unit_id,
        )
    return tuple(entries.values())


_HOME_LEDGER_ACTIONS: Final[tuple[tuple[Callable[[HomeLedgerCounts], int | None], str, str], ...]] = (
    (lambda counts: counts.to_classify, "operator.ledger.classify", HOME_REASON_LEDGER_CLASSIFICATION_PENDING),
    (
        lambda counts: counts.documents_to_review,
        "operator.ledger.evidence.review.list",
        HOME_REASON_EVIDENCE_MISSING,
    ),
)


"""Cross-cutting Ledger work Home can offer, in the order it is offered."""


def dependency_blocked_revisions(
    verification: VerificationReportCatalogue | None,
) -> frozenset[str]:
    """Calculation revisions blocked by an unclean cross-period dependency.

    ONE finding kind is read, deliberately. `CROSS_PERIOD_DEPENDENCY_UNCLEAN`
    is `blocked_dependency` by its own name, so the reason Home renders is the
    domain's own word for the condition. The other two blocked reason codes
    Home declares are left unproduced: nothing in
    `ModeloVerificationFindingKind` names evidence, and routing
    `blocked_review` to BLOCKING_RULE or MISSING_REQUIRED_CASILLA would be a
    guess dressed as a finding.

    Only BLOCKING severity counts, and only on a report whose completeness is
    BLOCKED. An advisory finding of the same kind is information, not a
    blocker, and offering it as one would put work in front of an operator that
    nothing is actually waiting on.
    """
    if verification is None:
        return frozenset[str]()
    return frozenset(
        report.calculation_revision_id
        for report in verification.reports.values()
        if report.completeness_status is VerificationCompletenessStatus.BLOCKED
        and any(
            finding.kind is ModeloVerificationFindingKind.CROSS_PERIOD_DEPENDENCY_UNCLEAN
            and finding.severity is ModeloVerificationFindingSeverity.BLOCKING
            for finding in report.findings
        )
    )


_STEP_ACTION_IDS: Final[Mapping[DeclarationListNextStep, str]] = MappingProxyType(
    {
        DeclarationListNextStep.RECALCULATE: "operator.modelo.work.calculate",
        DeclarationListNextStep.FIX: "operator.modelo.work.status",
        DeclarationListNextStep.CONTINUE: "operator.modelo.work.status",
        DeclarationListNextStep.CREATE_FILE: "operator.modelo.work.status",
        DeclarationListNextStep.OPEN_LOCAL_DRAFT: "operator.modelo.work.status",
    }
)
"""The catalogue action behind each step the list offers on a declaration's own work.

Every step but recalculating is taken inside the declaration, so it opens the
declaration; recalculating is the calculation the declaration's form offers.
"""


def home_declaration_actions(
    declarations: HomeDeclarationRows | None,
    blocked_revision_ids: frozenset[str] = frozenset(),
) -> tuple[HomeNextAction, ...]:
    """One action per declaration with open work, in the declarations list's order, naming its step.

    The step, its words and the declaration's state are the list's own, so Home
    offers exactly what that list offers on the same row: recalculating a
    calculation the note gate refuses as outdated, resolving what blocks it,
    continuing it or generating its file. Each action names its modelo and
    period, says why it is offered, and carries the declaration it opens.

    A declaration whose calculation is blocked by an unclean earlier period is
    named by that blocker, the domain's own word for the condition.
    """
    if declarations is None:
        return ()
    revisions = {str(resume.work_unit_id): resume.revision_id for resume in declarations.resumes}
    offered: list[HomeNextAction] = []
    for item in declarations.rows:
        declaration, worded = item.row.declaration, item.worded
        step = worded.next_step
        if declaration is None or step is None or item.row.group is DeclarationListGroup.RECORDED:
            continue
        action_id = _STEP_ACTION_IDS.get(step)
        if action_id is None:
            continue
        revision_id = revisions.get(str(declaration.work_unit_id))
        if revision_id is not None and revision_id in blocked_revision_ids:
            reason_code, reason_words = HOME_REASON_BLOCKED_DEPENDENCY, None
        elif step is DeclarationListNextStep.RECALCULATE:
            reason_code = HOME_REASON_CALCULATION_OUTDATED
            reason_words = tr(calculation_screen_outdated_message_key(), locale=declarations.language.value)
        else:
            reason_code, reason_words = HOME_REASON_DECLARATION_NEEDS_REVIEW, worded.state_words
        offered.append(
            HomeNextAction(
                rank=len(offered),
                reason_code=reason_code,
                action=declare_next_action(action_id, work_unit_id=declaration.work_unit_id),
                modelo=declaration.modelo,
                filing_year=declaration.filing_year,
                period=declaration.period,
                action_words=worded.next_step_words,
                reason_words=reason_words,
                period_words=worded.period_words,
                modelo_words=worded.modelo_title,
                work_unit_id=declaration.work_unit_id,
                words_language=declarations.language,
            )
        )
    return tuple(offered)


def home_ledger_actions(ledger: HomeLedgerCounts | None) -> tuple[HomeNextAction, ...] | None:
    """Offer the Ledger work that is outstanding, or nothing when unmeasured.

    An unmeasured count yields no action rather than an action for zero
    items: offering "classify 0 entries" is worse than offering nothing. The
    zone refuses as a whole under the same rule the readiness block uses.
    """
    if ledger is None:
        return None
    actions: list[HomeNextAction] = []
    for counted, action_id, reason_code in _HOME_LEDGER_ACTIONS:
        count = counted(ledger)
        if count is None:
            return None
        if count:
            actions.append(
                HomeNextAction(
                    rank=len(actions),
                    action=declare_next_action(action_id),
                    reason_code=reason_code,
                )
            )
    return tuple(actions)


def _generation_admission(
    destination: str,
    state: WorkbenchDestinationAdmissionState,
    *,
    reason_code: str | None = None,
) -> WorkbenchDestinationAdmission:
    return WorkbenchDestinationAdmission(destination=destination, state=state, reason_code=reason_code)


def _source_result[SourceT](
    value: SourceT | None,
    *,
    observed_at: UtcInstant,
    refusal: NamespacedId,
) -> WorkbenchGenerationSourceResultV1[SourceT]:
    if value is None:
        return WorkbenchGenerationSourceResultV1[SourceT].unavailable(refusal=refusal)
    return WorkbenchGenerationSourceResultV1[SourceT].available(value, observed_at=observed_at)


def _source_admission(
    destination: str,
    value: object | None,
    *,
    unavailable_reason: str,
) -> WorkbenchDestinationAdmission:
    if value is None:
        return _generation_admission(
            destination,
            WorkbenchDestinationAdmissionState.UNAVAILABLE,
            reason_code=unavailable_reason,
        )
    return _generation_admission(destination, WorkbenchDestinationAdmissionState.AVAILABLE)


def build_workbench_home_source(
    *,
    observed_at: UtcInstant,
    account_session: HomeAccountSession,
    calendar_inputs: WorkbenchCalendarInputs,
    ledger: HomeLedgerCounts | None,
    ledger_to_fix: int | StoredAnswerFigure | None,
    declarations: DeclarationsWorkspaceProjectionV1 | None,
    work_units: WorkUnitCatalogue,
    verification: VerificationReportCatalogue | None,
) -> WorkbenchGenerationSourceResultV1[HomeProjectionInput]:
    """Assemble Home's source from what one capture read: the generation's Home and the Home read are this one."""
    return WorkbenchGenerationSourceResultV1[HomeProjectionInput].available(
        secure_profile_home_input(
            observed_at=observed_at,
            account_session=account_session,
            agenda_evidence_state=calendar_inputs.agenda_evidence_state,
            ledger=ledger,
            ledger_to_fix=ledger_to_fix,
            declarations=home_declaration_rows(
                declarations, calendar_inputs.declarations_calendar, work_units, served_words_language()
            ),
            blocked_revision_ids=dependency_blocked_revisions(verification),
            agenda_refusal=calendar_inputs.agenda_refusal,
        ),
        observed_at=observed_at,
    )


def build_workbench_generation_inputs(
    *,
    observed_at: UtcInstant,
    account_session: HomeAccountSession,
    calendar_inputs: WorkbenchCalendarInputs,
    ledger: LedgerWorkspaceProjectionV1 | None,
    declarations: DeclarationsWorkspaceProjectionV1 | None,
    aeat_sync: AeatSyncWorkspaceProjectionV1 | None,
    ledger_to_fix: int | StoredAnswerFigure | None,
    aeat_sync_refusal: NamespacedId,
    modelo: tuple[ModeloWorkspaceProjectionV1, ...] | None,
    work_units: WorkUnitCatalogue,
    verification: VerificationReportCatalogue | None,
) -> WorkbenchGenerationInputsV1:
    """Assemble measured workspace projections into the canonical generation input."""
    return WorkbenchGenerationInputsV1(
        assembled_at=observed_at,
        home=build_workbench_home_source(
            observed_at=observed_at,
            account_session=account_session,
            calendar_inputs=calendar_inputs,
            ledger=home_ledger_counts(ledger),
            ledger_to_fix=ledger_to_fix,
            declarations=declarations,
            work_units=work_units,
            verification=verification,
        ),
        ledger=_source_result(
            ledger,
            observed_at=observed_at,
            refusal="workbench.ledger.snapshot_projector_unavailable",
        ),
        declarations=_source_result(
            declarations,
            observed_at=observed_at,
            refusal="workbench.declarations.snapshot_projector_unavailable",
        ),
        declarations_calendar=WorkbenchGenerationSourceResultV1[DeclarationsCalendarProjectionV1].available(
            calendar_inputs.declarations_calendar,
            observed_at=observed_at,
        ),
        aeat_sync=_source_result(aeat_sync, observed_at=observed_at, refusal=aeat_sync_refusal),
        modelo=_source_result(
            modelo,
            observed_at=observed_at,
            refusal="workbench.modelo.bulk_reader_unavailable",
        ),
        ledger_admission=_source_admission(
            "workbench.ledger",
            ledger,
            unavailable_reason="workbench.ledger.snapshot_projector_unavailable",
        ),
        declarations_admission=_source_admission(
            "workbench.declarations",
            declarations,
            unavailable_reason="workbench.declarations.snapshot_projector_unavailable",
        ),
        aeat_sync_admission=_source_admission(
            "workbench.aeat_sync",
            aeat_sync,
            unavailable_reason=aeat_sync_refusal,
        ),
    )
