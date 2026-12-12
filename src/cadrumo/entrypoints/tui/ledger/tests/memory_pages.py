"""Cut one page of an in-memory listing through the real page contract."""

from __future__ import annotations

from .....application.ledger.list_operation import LEDGER_LIST_OPERATION_DEFINITION_ID, LedgerListRequest
from .....application.operations.page_contract import (
    PageCursorRefusedError,
    PageRequest,
    encode_page_cursor,
    page_position,
)


def memory_page_window(request: LedgerListRequest, total: int) -> tuple[int, int, str | None]:
    """Return where ``request``'s page starts and ends in a listing of ``total`` rows, and its next cursor.

    The memory listing never changes order between pages, so its cursor is the
    index the next page starts at, sealed and refused as the real one is.
    """
    position = page_position(
        PageRequest(limit=request.limit, cursor=request.cursor),
        operation=LEDGER_LIST_OPERATION_DEFINITION_ID,
        profile_id=request.profile_id,
    )
    match position.after:
        case None:
            start = 0
        case (int() as start,):
            pass
        case _:
            raise PageCursorRefusedError
    end = min(start + position.limit, total)
    following = (
        encode_page_cursor((end,), operation=LEDGER_LIST_OPERATION_DEFINITION_ID, profile_id=request.profile_id)
        if end < total
        else None
    )
    return start, end, following
