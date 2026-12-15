"""Lightweight declaration state from current revisions and verification facts.

The portfolio reads preloaded catalogues and the pinned registry. It never
builds a form, reruns a calculation, or invents a result for an unreadable row.

See Also:
    :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`
        The stored calculation head carrying values, provenance and lifecycle facts.

Core types: :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from ...core.errors.hierarchy import CadrumoError
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.iva.refund_eligibility import RedemeEnrolmentState
from ...domain.modelos.calculation_revision import (
    CURRENT_SEALED_REVISION_STATES,
    CalculationRevision,
    CalculationRevisionState,
)
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact
from ...domain.modelos.verification_report import ModeloVerificationFindingSeverity, VerificationReportCatalogue
from ...domain.modelos.work_unit import WorkUnitState
from .calculation_note_gate import (
    NO_SOURCE_DISAGREEMENT_RESOLUTIONS,
    SourceDisagreementResolutions,
    blocking_calculation_issues,
    calculation_filed_before_grade_cap,
    calculation_screen_outdated,
    proven_zero_calculation_issues,
)
from .calculation_revision_gate import require_calculation_revision_coordinates_current
from .work_form_declaration_facts import ModeloFormResult
from .work_form_result import settlement_result_values
from .work_form_service import modelo_form_snapshot

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from .declarations_workspace_contracts import DeclarationsWorkspaceDeclarationRefV1


class DeclarationSummaryState(StrEnum):
    """The persisted work and verification state of a declaration."""

    DRAFT = "draft"
    CALCULATED = "calculated"
    BLOCKED = "blocked"
    CHECKED = "checked"
    RECORDED = "recorded"
    SUPERSEDED = "superseded"
    DISCARDED = "discarded"
    UNREADABLE = "unreadable"


class DeclarationSummary(BaseModel):
    """A row's current result and checking state, without constructing its form."""

    model_config = STRICT_FROZEN_CONFIG

    state: DeclarationSummaryState
    blocking_count: int | None = None
    checked: bool = False
    result: ModeloFormResult | None = None
    is_correction: bool = False
    #: Whether the calculation-note gate refuses the revision as stale; a recalculation is then its next step.
    calculation_outdated: bool = False
    #: The facts of each capped value the calculation proved to be zero: they withhold nothing and are shown.
    proven_zero_notes: tuple[CalculationNoteFact, ...] = ()
    #: Whether the revision was recorded as filed before screens existed with a figure in a capped box, so its
    #: export is refused until it is calculated again and recorded anew; a recalculation is then its next step.
    filed_before_grade_cap: bool = False
    technical_reason: str | None = Field(default=None, exclude=True, repr=False)


def declaration_summary(
    declaration: DeclarationsWorkspaceDeclarationRefV1,
    *,
    revisions: Mapping[str, CalculationRevision],
    verification: VerificationReportCatalogue | None,
    operation: PinnedAuthorityOperation,
    resolutions: SourceDisagreementResolutions = NO_SOURCE_DISAGREEMENT_RESOLUTIONS,
    redeme: RedemeEnrolmentState = RedemeEnrolmentState.UNSTATED,
) -> DeclarationSummary:
    """Project one row; a registry refusal cannot erase its neighbours.

    ``resolutions`` are the source disagreements the operator accepted for this
    declaration: the row counts a disagreement they cover as the gate does, which
    is as no blocker.

    ``redeme`` is the filer's stated inscription in the Registro de devolución
    mensual, which decides whether a negative IVA result may be asked back in
    this period. The caller reads it once for the whole list, so a row and the
    declaration's own form answer that from the same fact.

    See Also:
        :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`
            The stored calculation head carrying values, provenance and lifecycle facts.
    """
    heads = [item for item in revisions.values() if item.work_unit_id == declaration.work_unit_id]
    # The caller passes only current revisions, selected by work-unit pointers.
    if len(heads) > 1:
        return DeclarationSummary(
            state=DeclarationSummaryState.UNREADABLE,
            technical_reason="declaration summary requires one current revision",
        )
    head = heads[0] if heads else None
    try:
        snapshot = modelo_form_snapshot(operation, declaration.modelo, declaration.filing_year, declaration.period)
        if head is not None:
            _require_selected_calculation_coordinate(head, declaration, snapshot, operation)
    except (CadrumoError, ValueError, LookupError) as exc:
        return DeclarationSummary(state=DeclarationSummaryState.UNREADABLE, technical_reason=str(exc))
    if declaration.state is WorkUnitState.DESCARTADO:
        return DeclarationSummary(state=DeclarationSummaryState.DISCARDED)
    if head is None:
        return DeclarationSummary(state=DeclarationSummaryState.DRAFT)
    blockers, checked = _verification_summary(head, verification)
    try:
        outdated, blockers, checked = _gated_by_calculation(
            declaration, head, operation, blockers, checked, resolutions
        )
        filed_before_cap = _filed_before_grade_cap(declaration, head, operation)
        state = _summary_state(declaration, head, blockers, checked)
        result = settlement_result_values(
            str(declaration.modelo),
            snapshot.revision,
            head.casilla_values,
            declaration.period,
            redeme=redeme,
            authority=operation,
        )
    except (CadrumoError, ValueError, LookupError) as exc:
        return DeclarationSummary(state=DeclarationSummaryState.UNREADABLE, technical_reason=str(exc))
    return DeclarationSummary(
        state=state,
        blocking_count=blockers,
        checked=checked,
        result=result,
        is_correction=head.amendment_identity is not None,
        calculation_outdated=outdated,
        filed_before_grade_cap=filed_before_cap,
        proven_zero_notes=_proven_zero_facts(head),
    )


def _filed_before_grade_cap(
    declaration: DeclarationsWorkspaceDeclarationRefV1,
    head: CalculationRevision,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether a revision recorded as filed predates screens and holds a figure in a capped box."""
    return head.state is CalculationRevisionState.PRESENTADO and (
        calculation_filed_before_grade_cap(
            head,
            modelo=str(declaration.modelo),
            filing_year=declaration.filing_year,
            period=declaration.period,
            operation=operation,
        )
        is not None
    )


def _proven_zero_facts(head: CalculationRevision) -> tuple[CalculationNoteFact, ...]:
    """The facts of each capped value the calculation proved to be zero, in the calculation's order."""
    return tuple(issue.fact for issue in proven_zero_calculation_issues(head) if issue.fact is not None)


def _verification_summary(
    head: CalculationRevision, verification: VerificationReportCatalogue | None
) -> tuple[int | None, bool]:
    """Read the latest verification for this exact calculation revision."""
    reports = (
        []
        if verification is None
        else [
            report
            for report in verification.reports.values()
            if report.calculation_revision_id == head.calculation_revision_id
        ]
    )
    report = max(reports, key=lambda item: (item.run_at, item.verification_report_id), default=None)
    blockers = (
        None
        if report is None
        else sum(finding.severity is ModeloVerificationFindingSeverity.BLOCKING for finding in report.findings)
    )
    checked = head.state in CURRENT_SEALED_REVISION_STATES
    return blockers, checked


def _gated_by_calculation(
    declaration: DeclarationsWorkspaceDeclarationRefV1,
    head: CalculationRevision,
    operation: PinnedAuthorityOperation,
    blockers: int | None,
    checked: bool,
    resolutions: SourceDisagreementResolutions,
) -> tuple[bool, int | None, bool]:
    """Apply the calculation-note gate to the summary: a refused revision is neither checked nor ready to file.

    It decides with the gate's own predicates, so the list never offers what
    export and filing refuse. A revision already recorded or replaced is
    exempt, as it is from the form's hold.
    """
    if declaration.has_current_filing or head.state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO:
        return False, blockers, checked
    outdated = calculation_screen_outdated(
        head,
        modelo=str(declaration.modelo),
        filing_year=declaration.filing_year,
        period=declaration.period,
        operation=operation,
    )
    notes = len(blocking_calculation_issues(head, resolutions))
    if notes:
        blockers = (blockers or 0) + notes
    return outdated, blockers, checked and not outdated and not notes


def _summary_state(
    declaration: DeclarationsWorkspaceDeclarationRefV1, head: CalculationRevision, blockers: int | None, checked: bool
) -> DeclarationSummaryState:
    """Preserve filing, supersession, blockers and checked-state precedence."""
    if declaration.has_current_filing:
        state = DeclarationSummaryState.RECORDED
    elif head.state is CalculationRevisionState.PRESENTADO_SUPERSEDIDO:
        state = DeclarationSummaryState.SUPERSEDED
    elif blockers is not None and blockers:
        state = DeclarationSummaryState.BLOCKED
    elif checked:
        state = DeclarationSummaryState.CHECKED
    else:
        state = DeclarationSummaryState.CALCULATED
    return state


def _require_selected_calculation_coordinate(
    head: CalculationRevision,
    declaration: DeclarationsWorkspaceDeclarationRefV1,
    snapshot: RegistrySnapshot,
    operation: PinnedAuthorityOperation,
) -> None:
    """Validate current authority before comparing the exact declaration coordinate."""
    require_calculation_revision_coordinates_current(head, operation=operation)
    coordinate = head.registry_snapshot_ref
    if (coordinate.modelo, coordinate.modelo_year, coordinate.period, coordinate.revision_id) != (
        str(declaration.modelo),
        declaration.filing_year,
        declaration.period.registry_token,
        snapshot.revision.id,
    ):
        raise ValueError("current calculation and selected declaration coordinates disagree")
