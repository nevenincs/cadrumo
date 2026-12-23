"""The preflight's home-office ratio screen answers each row from its category or its ratio id."""

from __future__ import annotations

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import TransactionCatalogue
from ..preflight import HomeOfficeRatioScreen, LedgerPreflightIssueReason, period_row_issues
from .preflight_test_support import Q2_2026, preflight_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_HOME_OFFICE = "suministros_home_office_luz"
_ORDINARY = "material_oficina"


@pytest.mark.parametrize(
    ("category_id", "usage_ratio_id", "takes"),
    [
        (_HOME_OFFICE, None, True),
        (_ORDINARY, _HOME_OFFICE, True),
        (_ORDINARY, None, False),
        (_ORDINARY, _ORDINARY, False),
        (None, None, False),
    ],
)
def test_screen_answers_from_the_category_or_the_ratio_id(
    operation: PinnedAuthorityOperation, category_id: str | None, usage_ratio_id: str | None, *, takes: bool
) -> None:
    row = preflight_transaction("row-1", category_id=category_id, usage_ratio_id=usage_ratio_id)

    screen = HomeOfficeRatioScreen(operation)

    assert screen.takes(row) is takes
    # Asked again for a row with the same ids, the screen gives the same answer.
    assert screen.takes(preflight_transaction("row-2", category_id=category_id, usage_ratio_id=usage_ratio_id)) is takes


def test_a_screen_shared_across_rows_keeps_each_rows_own_answer(operation: PinnedAuthorityOperation) -> None:
    rows = (
        preflight_transaction("row-home", category_id=_HOME_OFFICE),
        preflight_transaction("row-plain", category_id=_ORDINARY),
        preflight_transaction("row-home-again", category_id=_HOME_OFFICE),
        preflight_transaction("row-ratio", category_id=_ORDINARY, usage_ratio_id=_HOME_OFFICE),
    )
    screen = HomeOfficeRatioScreen(operation)

    assert [screen.takes(row) for row in rows] == [True, False, True, True]


def test_period_rows_find_the_same_issues_with_or_without_a_held_screen(operation: PinnedAuthorityOperation) -> None:
    detail = "afectación sin declarar"
    rows = TransactionCatalogue.from_transactions(
        (
            preflight_transaction("row-home", category_id=_HOME_OFFICE),
            preflight_transaction("row-plain", category_id=_ORDINARY),
            preflight_transaction("row-income", direction=TransactionDirection.INCOMING, category_id=None),
            preflight_transaction(
                "row-archived", category_id=_HOME_OFFICE, lifecycle_state=TransactionLifecycleState.ARCHIVED
            ),
        ),
        authority=operation,
    )

    def found(screen: HomeOfficeRatioScreen | None) -> dict[str, tuple[str, ...]]:
        return {
            transaction.transaction_id: tuple(issue.reason.value for issue in issues)
            for transaction, issues in period_row_issues(
                rows,
                period=Q2_2026,
                operation=operation,
                linked_invoices={},
                paid_transaction_ids=(),
                missing_home_office_afectacion_detail=detail,
                home_office=screen,
            )
        }

    unheld = found(None)
    held = found(HomeOfficeRatioScreen(operation))

    assert held == unheld
    # The archived row is not checked; only the active home-office row reports the missing afectación.
    assert len(held) == 3
    afectacion = LedgerPreflightIssueReason.MISSING_HOME_OFFICE_AFECTACION.value
    assert [reasons.count(afectacion) for reasons in held.values()].count(1) == 1
    assert sum(reasons.count(afectacion) for reasons in held.values()) == 1
