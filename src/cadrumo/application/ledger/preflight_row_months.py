"""A period's ledger preflight assembled from what was last found on each month's rows.

What the preflight finds on a movement depends on nothing but the movement,
the period and the authority, unless an invoice concerns the movement, the
movement takes a home-office usage ratio, whose findings come from the
profile, or it is an issued row whose box turns on the profile's
one-stop-shop statement. What is found on every other row is therefore kept
for the month the row is filed in
(:mod:`cadrumo.application.ledger.kept_row_months`), and a preflight decodes
only the months that moved and the rows just named.

The invoice side and the profile's part are read at every preflight, as
:func:`~cadrumo.application.ledger.preflight.preflight_ledger_tax_readiness`
reads them. That function's reading of every row is what answers whenever
nothing can be kept, and what every report here must equal.

It works with :class:`Transaction`, :class:`TransactionCatalogue`, :class:`Invoice`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, TypeAdapter

from ...core.hashing import content_hash_hex
from ...core.i18n.render import output_language
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.iva_one_stop_shop_gate import one_stop_shop_statement_decides
from .kept_row_months import KeptRowFacts, PeriodKeptRows, period_kept_rows, prepare_period_kept_rows
from .month_results import KeepsMonthResults
from .preflight import HomeOfficeRatioScreen, LedgerPreflightIssue, issues_for_transaction

if TYPE_CHECKING:
    from ...domain.invoices.models import Invoice
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol

#: Names what a kept month of preflight rows is derived as. It moves whenever a month derived from
#: the same rows, period, authority and language would hold anything else, so every month kept
#: under an earlier name is derived again.
PREFLIGHT_ROW_MONTHS_DERIVATION: Final = "1"


class KeptPreflightRow(BaseModel):
    """What the preflight of a period finds on one movement when it is read on its own."""

    model_config = STRICT_FROZEN_CONFIG

    facts: KeptRowFacts
    #: An active row the period files, which is all the preflight checks.
    checked: bool
    #: Money in, the only side the one-stop-shop registration reads.
    incoming: bool
    #: The row takes a home-office usage ratio, whose findings come from the profile.
    home_office: bool
    #: A checked row whose findings read the profile: checked again at every read.
    read_again: bool
    issues: tuple[LedgerPreflightIssue, ...] = ()


_ROWS: Final[TypeAdapter[tuple[KeptPreflightRow, ...]]] = TypeAdapter(tuple[KeptPreflightRow, ...])


def kept_preflight_row(
    transaction: Transaction, *, period: Period, home_office: HomeOfficeRatioScreen, operation: PinnedAuthorityOperation
) -> KeptPreflightRow:
    """Return what the preflight of ``period`` finds on ``transaction`` when no invoice and no profile fact is read."""
    facts = KeptRowFacts.of(transaction)
    checked = transaction.lifecycle_state is TransactionLifecycleState.ACTIVE and period.contains(facts.filed)
    takes_home_office = home_office.takes(transaction)
    read_again = checked and (takes_home_office or one_stop_shop_statement_decides(transaction, operation=operation))
    return KeptPreflightRow(
        facts=facts,
        checked=checked,
        incoming=transaction.direction is TransactionDirection.INCOMING,
        home_office=takes_home_office,
        read_again=read_again,
        issues=(
            issues_for_transaction(
                transaction, period=period, operation=operation, linked_invoices={}, home_office=home_office
            )
            if checked and not read_again and not facts.citing
            else ()
        ),
    )


def preflight_row_months_inputs(operation: PinnedAuthorityOperation) -> str:
    """Return the digest naming everything but its rows and its period a kept month of preflight rows derives from."""
    return content_hash_hex(
        json.dumps(
            {"authority": operation.generation.logical_generation, "language": output_language()}, sort_keys=True
        )
    )


@dataclass(frozen=True, slots=True)
class KeptPeriodPreflight:
    """A period's preflight rows from its kept months, with the rows decoded for this read."""

    kept: PeriodKeptRows[KeptPreflightRow]
    #: The rows the period's invoice side reads: the window it is given.
    window: TransactionCatalogue
    #: Every decoded row a finding is made on now, by id.
    decoded: dict[str, Transaction]

    @property
    def has_issued_rows(self) -> bool:
        """Whether any row of the period's window is money in."""
        rows = self.kept.rows
        return any(
            rows[transaction_id].incoming for transaction_id in self.kept.window_ids if transaction_id in rows
        ) or any(
            self.window.transactions[transaction_id].direction is TransactionDirection.INCOMING
            for transaction_id in self.kept.strays
        )

    @property
    def uses_home_office_ratio(self) -> bool:
        """Whether any active row the period files takes a home-office usage ratio."""
        return any(row.checked and row.home_office for row in self.kept.rows.values())

    def row_issues(
        self, check: Callable[[Transaction], tuple[LedgerPreflightIssue, ...]]
    ) -> tuple[int, list[LedgerPreflightIssue]]:
        """Return how many rows the period checks and what is found on them, in report order.

        ``check`` finds the issues of a decoded row with everything this read knows.
        """
        checked = sorted(
            (row for row in self.kept.rows.values() if row.checked),
            key=lambda row: (row.facts.filed, row.facts.transaction_id),
        )
        issues: list[LedgerPreflightIssue] = []
        for row in checked:
            transaction = self.decoded.get(row.facts.transaction_id)
            issues.extend(row.issues if transaction is None else check(transaction))
        return len(checked), issues


def _deriving(
    period: Period, home_office: HomeOfficeRatioScreen, operation: PinnedAuthorityOperation
) -> Callable[[TransactionCatalogue], tuple[KeptPreflightRow, ...]]:
    def derive(rows: TransactionCatalogue) -> tuple[KeptPreflightRow, ...]:
        return tuple(
            kept_preflight_row(transaction, period=period, home_office=home_office, operation=operation)
            for transaction in rows.values()
        )

    return derive


def prepare_preflight_row_months(
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period,
    *,
    home_office: HomeOfficeRatioScreen,
    operation: PinnedAuthorityOperation,
    going_on: Callable[[], bool],
) -> bool:
    """Keep ahead of its preflight the months of ``period`` not current, one at a time; whether none was left.

    ``going_on`` is asked before each month. A bucket that keeps no month has nothing to prepare.
    """
    if not isinstance(repository, KeepsMonthResults):
        return True
    return prepare_period_kept_rows(
        repository,
        period,
        kind=f"preflight-rows-{period.code}",
        inputs=preflight_row_months_inputs(operation),
        derivation=PREFLIGHT_ROW_MONTHS_DERIVATION,
        rows=_ROWS,
        derive=_deriving(period, home_office, operation),
        operation=operation,
        going_on=going_on,
    )


def kept_period_preflight(
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period,
    *,
    invoices: Sequence[Invoice],
    home_office: HomeOfficeRatioScreen,
    operation: PinnedAuthorityOperation,
) -> KeptPeriodPreflight | None:
    """Return the period's preflight rows from its kept months, or ``None`` when the bucket keeps none.

    Args:
        repository: The bucket's rows.
        period: The period checked, which has a date span.
        invoices: The bucket's invoices, as the invoice side reads them.
        home_office: The read's home-office ratio screen.
        operation: The pinned authority of the enclosing workflow.
    """
    if not isinstance(repository, KeepsMonthResults):
        return None
    kept = period_kept_rows(
        repository,
        period,
        kind=f"preflight-rows-{period.code}",
        inputs=preflight_row_months_inputs(operation),
        derivation=PREFLIGHT_ROW_MONTHS_DERIVATION,
        rows=_ROWS,
        derive=_deriving(period, home_office, operation),
        operation=operation,
    )
    if kept is None:
        return None
    window = repository.load_by_ids(kept.read_with_invoices(invoices, operation=operation), operation=operation)
    read_again = {
        transaction_id
        for transaction_id, row in kept.rows.items()
        if row.read_again and transaction_id not in window.transactions
    }
    decoded = dict(window.transactions)
    if read_again:
        decoded.update(repository.load_by_ids(read_again, operation=operation).transactions)
    return KeptPeriodPreflight(kept=kept, window=window, decoded=decoded)


__all__ = [
    "PREFLIGHT_ROW_MONTHS_DERIVATION",
    "KeptPeriodPreflight",
    "KeptPreflightRow",
    "kept_period_preflight",
    "kept_preflight_row",
    "preflight_row_months_inputs",
    "prepare_preflight_row_months",
]
