"""Operator surface for off-host consent history.

``list`` pages the profile's off-host dispatches, or with ``--part artefacts``
the stored readings derived from off-host reads, newest first.

**Both surfaces state that transmitted bytes cannot be recalled, every time.**
The statement is carried in the JSON payload as well as the rendered lines,
because a script consuming the envelope never sees prose, and this is the one
caveat on this surface an operator must not act without. It is unconditional:
an empty history is still surfaced with the caveat, since an operator with no
history is precisely the one deciding whether to enable the route.

See Also:
    :class:`~application.ledger.evidence_followup_operation.LedgerEvidenceConsentListExecutor`
        The paged read behind ``consent list``.
"""

from __future__ import annotations

import typer

from ...application.ledger.evidence_followup_contracts import ConsentHistoryPart
from ...core.i18n.render import tr
from ...core.json_contract import Notice, NoticeSeverity
from .common import emit_envelope
from .ledger_business_payloads import CloudDerivedArtefactPayload, ConsentedDispatchPayload, EvidenceConsentListResult
from .operation_ledger_evidence_followup import run_ledger_evidence_consent_list
from .page_options import page_more_line, read_cli_page

_UNRECALLABLE_LOCALE_KEY = "cli.app.ledger.evidence.consent.bytes_unrecallable"
_NO_HISTORY_LOCALE_KEY = "cli.app.ledger.evidence.consent.no_history"


def _unrecallable_notice() -> Notice:
    """Build the standing "this cannot be undone" notice.

    A :class:`Notice` rather than a bespoke ``result`` field, per the envelope
    contract, and WARNING rather than INFO because an operator who reads it as
    routine has misunderstood what withdrawal does.
    """
    return Notice(
        code="evidence_consent_bytes_unrecallable",
        severity=NoticeSeverity.WARNING,
        message=tr(_UNRECALLABLE_LOCALE_KEY),
    )


def _no_history_notice() -> Notice:
    """Build the affirmative "nothing has left this host" notice.

    An empty survey has to SAY it is empty. Rows absent from a listing is not a
    statement -- an operator who sees none cannot tell "nothing was ever sent
    off-host" from "this verb did not report", and that indistinguishability is
    how a crash on this exact surface went unnoticed until a lane probing a real
    instance found it.

    INFO rather than WARNING: an empty history is the desired posture, not a
    problem. It rides the shared notice channel rather than a bespoke result
    field, per the envelope contract, so the text and JSON surfaces cannot drift.
    """
    return Notice(
        code="evidence_consent_no_history",
        severity=NoticeSeverity.INFO,
        message=tr(_NO_HISTORY_LOCALE_KEY),
    )


def consent_list(
    ctx: typer.Context,
    part: ConsentHistoryPart = ConsentHistoryPart.DISPATCHES,
    limit: int | None = None,
    cursor: str | None = None,
    all_rows: bool = False,
) -> None:
    """List off-host dispatches, or the readings derived from them: one page, or every page with ``--all``."""
    pages: list[EvidenceConsentListResult] = []

    def fetch(page_limit: int | None, page_cursor: str | None) -> EvidenceConsentListResult:
        page = run_ledger_evidence_consent_list(ctx, part=part, limit=page_limit, cursor=page_cursor)
        pages.append(page)
        return page

    items, next_cursor = read_cli_page(fetch, limit=limit, cursor=cursor, all_rows=all_rows)
    result = pages[-1].model_copy(update={"items": list(items), "next_cursor": next_cursor})
    lines = [_HEADERS[part]]
    lines.extend(_line(row) for row in items)
    more = page_more_line(next_cursor)
    if more is not None:
        lines.append(more)
    notices = [_unrecallable_notice()]
    if cursor is None and not items and next_cursor is None and _other_part_is_empty(ctx, part):
        notices.append(_no_history_notice())
    emit_envelope(
        ctx,
        command="ledger.evidence.consent.list",
        result=result,
        lines=lines,
        notices=notices,
    )


def _other_part_is_empty(ctx: typer.Context, part: ConsentHistoryPart) -> bool:
    """Whether the other half of the history is known to hold no row.

    Nothing has left this host only when neither half holds a row: a reading
    derived off-host is history even when no dispatch was recorded for it. A
    first page that is empty but names a next one leaves that unknown, so it
    does not count as empty.
    """
    other = ConsentHistoryPart.ARTEFACTS if part is ConsentHistoryPart.DISPATCHES else ConsentHistoryPart.DISPATCHES
    probe = run_ledger_evidence_consent_list(ctx, part=other, limit=1, cursor=None)
    return not probe.items and probe.next_cursor is None


_HEADERS = {
    ConsentHistoryPart.DISPATCHES: "recorded_at\tevidence_content_address\tdocument\tprovider\tmodel",
    ConsentHistoryPart.ARTEFACTS: "evidence_reference\tdocument\ttransport\tprovenance_stamp",
}


def _line(row: ConsentedDispatchPayload | CloudDerivedArtefactPayload) -> str:
    if isinstance(row, ConsentedDispatchPayload):
        return (
            f"{row.recorded_at}\t{row.evidence_content_address}\t{row.source_file_name or '-'}\t"
            f"{row.provider}\t{row.model}"
        )
    return f"{row.evidence_reference}\t{row.source_file_name or '-'}\t{row.transport or '-'}\t{row.provenance_stamp}"
