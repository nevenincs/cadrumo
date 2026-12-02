"""Turn how an act settled into what the person reads.

A completed reply becomes the sections :mod:`.result_document` words for it:
sentences, labelled rows, tables and ways out in the language now in use,
never the reply's raw members. A refusal, a fault and a lost answer are
each one status sentence; a refusal's own sentence and ways out travel in its
recorded detail.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from cadrumo_client.contracts.installation_requests import (
    InstallationAct,
    InstallationActContract,
    InstallationRefused,
)

from ...application.operations.error_detail import OperationErrorDetailV1
from ...application.operator_output.connection_remedies import connection_unavailable_remedy
from ...core.i18n.render import tr
from .door import ActCompleted, ActFailed, ActOutcome, ActRefused, ActSecretDeclined, ActUnreachable
from .result_document import ResultSection, ResultTable, refusal_sections, reply_sections, reply_verdict
from .texts import act_label

type ActTone = Literal["success", "warning", "error"]
"""How a settled act reads: done, to look at, or failed."""


@dataclass(frozen=True, slots=True)
class ActPresentation:
    """One settled act as a frontend shows it."""

    tone: ActTone
    status: str
    sections: tuple[ResultSection, ...] = ()
    outcome_read_by: InstallationAct | None = None
    """The read that says how this act ended, when nobody was told."""
    refusal_detail: OperationErrorDetailV1 | None = None
    """The recorded detail of a refused act, which serves its sentence and its ways out."""

    @property
    def lines(self) -> tuple[str, ...]:
        """The sections as plain lines, for a surface that shows text and one table."""
        lines: list[str] = []
        for section in self.sections:
            if section.heading is not None:
                lines.append(section.heading)
            lines.extend(section.lines)
            lines.extend(
                f"{row.label}: {row.value}" + ("" if row.note is None else f" - {row.note}") for row in section.rows
            )
            lines.extend(remedy.words for remedy in section.remedies)
        return tuple(lines)

    @property
    def table(self) -> ResultTable | None:
        """The first table of the sections, when one holds a table."""
        return next((section.table for section in self.sections if section.table is not None), None)


def _completed(outcome: ActCompleted, *, preview: bool) -> ActPresentation:
    reply = outcome.reply
    verdict = reply_verdict(reply)
    if verdict is not None:
        return ActPresentation(tone=verdict[1], status=verdict[0], sections=reply_sections(reply))
    status = tr("tui.installation.status.preview") if preview else tr("tui.installation.status.completed")
    return ActPresentation(tone="success", status=status, sections=reply_sections(reply))


def _refused(reply: InstallationRefused, *, preview: bool) -> ActPresentation:
    if reply.act is InstallationAct.REPORT_VERIFY_DOCUMENT:
        # A summary the check could not open is told as the one verdict a person
        # reads; the refusal's own sentence would name the file's path.
        return ActPresentation(tone="warning", status=tr("tui.installation.result.verify.refused.unreadable"))
    return ActPresentation(
        tone="warning" if preview else "error",
        status=tr("tui.installation.status.refused"),
        sections=refusal_sections(reply.detail.context_mapping(), preview=preview),
        refusal_detail=reply.detail,
    )


def _failed(outcome: ActFailed, contract: InstallationActContract) -> ActPresentation:
    key_status = (
        tr("tui.installation.status.failed_unknown", act=act_label(outcome.reply.act))
        if outcome.may_have_changed_records
        else tr("tui.installation.status.failed", act=act_label(outcome.reply.act))
    )
    return ActPresentation(
        tone="error",
        status=key_status,
        outcome_read_by=contract.outcome_read_by if outcome.may_have_changed_records else None,
    )


def _unreachable(outcome: ActUnreachable, contract: InstallationActContract) -> ActPresentation:
    status = (
        tr("tui.installation.status.effect_unknown")
        if outcome.effect_unknown
        else tr("tui.installation.status.unreachable")
    )
    remedy = connection_unavailable_remedy(outcome.code)
    return ActPresentation(
        # An act that may have run has not failed: its outcome is unknown, and is shown as that.
        tone="warning" if outcome.effect_unknown else "error",
        status=status,
        sections=() if remedy is None else (ResultSection(lines=(remedy,)),),
        outcome_read_by=contract.outcome_read_by if outcome.effect_unknown else None,
    )


def present_outcome(
    outcome: ActOutcome, contract: InstallationActContract, *, preview: bool = False
) -> ActPresentation:
    """Render one settled act.

    Args:
        outcome: How the act settled.
        contract: The act's row of the runtime's table.
        preview: Whether the act was sent without confirmation to show what a
            confirmed one would do. A refusal is then information, not an error.
    """
    if isinstance(outcome, ActCompleted):
        return _completed(outcome, preview=preview)
    if isinstance(outcome, ActRefused):
        return _refused(outcome.reply, preview=preview)
    if isinstance(outcome, ActFailed):
        return _failed(outcome, contract)
    if isinstance(outcome, ActSecretDeclined):
        return ActPresentation(tone="warning", status=tr("tui.installation.status.recovery_declined"))
    return _unreachable(outcome, contract)


__all__ = ["ActPresentation", "ActTone", "present_outcome"]
