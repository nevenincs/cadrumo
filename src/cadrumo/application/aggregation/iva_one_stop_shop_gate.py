"""Hold a ledger-only supply whose box depends on a one-stop-shop registration nobody stated.

Modelo 303 box 120 declares the supplies not subject by the place-of-supply
rules "excepto las incluidas en la casilla 123", and box 123 those "acogidas a
los regimenes especiales de ventanilla unica"; Modelo 390 boxes 110 and 126
split the year the same way. An invoice names its scheme. A ledger row with no
invoice does not, and a taxpayer is under a scheme only by registering for it
(LIVA arts. 163 noniesdecies, 163 duovicies and 163 septvicies, each "Declarar
la fecha de inicio, modificacion o cese de sus operaciones comprendidas en este
regimen especial"). So the row reaches box 120 only where the profile states
the taxpayer is registered in no scheme on the row's date; otherwise it is held
with a finding naming it, never placed in either box by guess.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from functools import cache
from typing import TYPE_CHECKING

from ...core.i18n.render import tr as render_tr
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.iva_category_catalogue import registry_category_projection
from ...domain.transactions.dates import transaction_operation_date
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction
from .iva_ledger import IvaLedgerAggregationIssue, IvaLedgerAggregationIssueReason

if TYPE_CHECKING:
    from ...domain.user_profile.values import UserProfileRecord

#: Answers, for a date, whether the profile states the taxpayer is registered in no one-stop-shop scheme.
OneStopShopUnregisteredOn = Callable[[date], bool]

_OSS_ENROLLED_PATH = "iva.oss_enrolled"
_STATED_NOT_ENROLLED = "false"
_PROJECTION = "issued_one_stop_shop_statement_required"


def one_stop_shop_unregistered_on(record: UserProfileRecord | None) -> OneStopShopUnregisteredOn:
    """Read the profile's effective-dated ``iva.oss_enrolled`` fact; only a stated ``false`` answers yes.

    ``record`` is the profile's :class:`UserProfileRecord`.
    """
    if record is None:
        return _nothing_stated

    from ..user_profile.projections import record_to_path_values

    @cache
    def stated_unregistered(on: date) -> bool:
        return record_to_path_values(record, as_of=on).get(_OSS_ENROLLED_PATH) == _STATED_NOT_ENROLLED

    return stated_unregistered


def _nothing_stated(_on: date) -> bool:
    return False


def one_stop_shop_statement_decides(transaction: Transaction, *, operation: PinnedAuthorityOperation) -> bool:
    """Whether ``transaction`` is an issued row whose box turns on the profile's one-stop-shop statement."""
    if transaction.direction is not TransactionDirection.INCOMING or transaction.iva_category is None:
        return False
    return transaction.iva_category in registry_category_projection(
        _PROJECTION, effective_date=transaction_operation_date(transaction), authority=operation
    )


def one_stop_shop_registration_issue(
    transaction: Transaction,
    *,
    unregistered_on: OneStopShopUnregisteredOn,
    operation: PinnedAuthorityOperation,
) -> IvaLedgerAggregationIssue | None:
    """Return the finding that holds an issued ledger row whose box needs the unstated registration, or ``None``."""
    if not one_stop_shop_statement_decides(transaction, operation=operation):
        return None
    if unregistered_on(transaction_operation_date(transaction)):
        return None
    return IvaLedgerAggregationIssue(
        transaction_id=transaction.transaction_id,
        reason=IvaLedgerAggregationIssueReason.ONE_STOP_SHOP_REGISTRATION_UNSTATED,
        detail=render_tr("aggregation.iva_ledger.errors.one_stop_shop_registration_unstated"),
    )
