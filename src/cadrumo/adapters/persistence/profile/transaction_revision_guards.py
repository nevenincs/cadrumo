"""Encrypted SQL repository with atomic per-bucket transaction reads and writes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ....domain.transactions.errors import TransactionValidationError
from ....domain.transactions.models import (
    Transaction,
)

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    pass


def require_transaction_edit_link_identity(current: Transaction, replacement: Transaction) -> None:
    """Require linked invoice identity to be changed through its reciprocal owner."""
    old_id = current.transaction_id
    new_id = replacement.transaction_id
    if replacement.invoice_id != current.invoice_id:
        raise TransactionValidationError("invoice associations require the reciprocal link operation")
    if old_id != new_id and current.invoice_id is not None:
        raise TransactionValidationError("linked transaction identity cannot change without updating its invoice link")
