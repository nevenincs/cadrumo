"""Submit canonical ledger selections through exact-profile runtime custody."""

from __future__ import annotations

from uuid import UUID

import typer

from cadrumo_client.commands.profile_binding import require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error

from ...application.ledger.list_operation import (
    LEDGER_LIST_OPERATION_DEFINITION_ID,
    LedgerListProjection,
    LedgerListRequest,
)
from ...application.operations.page_contract import PAGE_LIMIT_DEFAULT
from ...application.review.filter import LedgerReviewFilterSpec
from ...core.bucket_pointer import require_active_bucket_id
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language as active_output_language
from ...core.ledger_sort import LedgerSortField, LedgerSortOrder
from ...core.operations import OperationEffect, profile_operation_subject


def read_ledger_list_for_cli(
    ctx: typer.Context,
    *,
    spec: LedgerReviewFilterSpec,
    group: str | None,
    by_group: bool,
    limit: int | None,
    cursor: str | None,
    sort_by: LedgerSortField | None,
    sort_order: LedgerSortOrder,
    exclude_llm_rejected: bool,
) -> LedgerListProjection:
    """Read one page, keeping private filter text in encrypted request storage, and correlate the result.

    ``limit`` of ``None`` reads the operation's default page.
    """
    client = require_profile_client(ctx, expected_profile_id=UUID(require_active_bucket_id()))
    request = LedgerListRequest(
        profile_id=client.profile_id,
        filters=tuple(f"{clause.key}={clause.value}" for clause in spec.clauses),
        group=group,
        by_group=by_group,
        limit=PAGE_LIMIT_DEFAULT if limit is None else limit,
        cursor=cursor,
        sort_by=sort_by,
        sort_order=sort_order,
        exclude_llm_rejected=exclude_llm_rejected,
        output_language=OutputLanguage(active_output_language()),
    )
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_LIST_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerListProjection,
        request_version=1,
        result_version=1,
        timeout=60,
    )
    result = completed.projection
    if (
        result.profile_id != client.profile_id
        or len(result.items) > request.limit
        or result.by_group != by_group
        or completed.effect is not OperationEffect.NONE
    ):
        raise invalid_completion_error(completed)
    return result
