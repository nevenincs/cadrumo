"""The notes that name each movement RIRPF art. 7 places in no ejercicio, shared by the income and expense boxes."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import normalise_supported_language, output_language, tr
from .movements_left_out import LEFT_OUT_UNPLACED_CAUSES
from .renta_imputation import ImputationUnresolved
from .source_mesh import CalculationSourceDiagnostic


class UnplacedRowIssue(Protocol):
    """A ledger issue that says, when RIRPF art. 7 places its row in no ejercicio, why."""

    @property
    def transaction_id(self) -> str:
        """The movement the issue is about."""
        ...

    @property
    def unplaced_by(self) -> ImputationUnresolved | None:
        """Why the movement is placed in no ejercicio, or ``None`` when the issue says something else."""
        ...


def unplaced_rows[IssueT: UnplacedRowIssue](issues: Iterable[IssueT]) -> tuple[IssueT, ...]:
    """The movements RIRPF art. 7 places in no ejercicio for a reason of their own.

    Only an unplaced row carries ``unplaced_by``. A movement unplaced only because
    the criterion of a year it touches is unsettled is not among them: the box's note names the
    profile fact that places every such movement at once. Nor is one that lacks its own accrual
    fact: it is left out as incomplete, and holds no box.
    """
    return tuple(
        issue
        for issue in issues
        if issue.unplaced_by is not None
        and issue.unplaced_by is not ImputationUnresolved.CRITERION_UNSETTLED
        and issue.unplaced_by not in LEFT_OUT_UNPLACED_CAUSES
    )


def unplaced_row_diagnostics(
    issues: Iterable[UnplacedRowIssue], *, locale_root: str, source_kind: str, resolver_id: str
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each movement a box waits on, why it cannot be placed and what places it, in served words.

    The box's own note says how many movements hold it; each of these leads to
    one of them, so the filer opens the movement rather than searching for it.
    ``locale_root`` is the catalogue root of those sentences, one per reason.
    """
    language = OutputLanguage(normalise_supported_language(output_language()) or OutputLanguage.EN.value)
    return tuple(
        CalculationSourceDiagnostic(
            reason="source_domain_not_ready",
            source_kind=source_kind,
            resolver_id=resolver_id,
            message=tr(f"{locale_root}.{issue.unplaced_by.value}", locale=language.value),
            message_language=language,
            source_ref=f"transaction:{issue.transaction_id}",
        )
        for issue in unplaced_rows(issues)
        if issue.unplaced_by is not None
    )


__all__ = ["UnplacedRowIssue", "unplaced_row_diagnostics", "unplaced_rows"]
