"""Hand the real transaction encoder a row that breaks a governed rule, as an inherited ``model_copy`` would.

Everything after the encoder's input is production code: the repository's own
validation, its typed pre-write refusal and every caller above it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from decimal import Decimal
from typing import override

from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.transactions.enums import BusinessClassification
from cadrumo.domain.transactions.models import Transaction

from .....domain.calculations.registry.authority import PinnedAuthorityOperation

type Serialiser = Callable[..., bytes]


def gross_breaking(row: Transaction) -> Transaction:
    """Copy ``row`` as a business row whose base and IVA do not reconstitute its gross, as a copy skips validation."""
    return row.model_copy(
        update={
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": Decimal("10.00"),
            "iva_amount": Decimal("2.10"),
        }
    )


def rule_breaking_serialiser(original: Serialiser, breaks: Collection[str]) -> Serialiser:
    """Wrap the repository's encoder so each validated write of a row in ``breaks`` encodes the broken copy."""

    def serialise(
        repository: TransactionCatalogueRepository,
        transaction: Transaction,
        *,
        authority: GovernedFactSource | None = None,
        validate: bool,
    ) -> bytes:
        if validate and transaction.transaction_id in breaks:
            transaction = gross_breaking(transaction)
        return original(repository, transaction, authority=authority, validate=validate)

    return serialise


class RuleBreakingTransactionRepository(TransactionCatalogueRepository):
    """Hand the real encoder one row that breaks a governed rule whenever that row is written."""

    def __init__(self, *, bucket_id: str, objects: SecureObjectRepository, breaks: str) -> None:
        """Bind the real repository and the one row id whose writes break a rule."""
        super().__init__(bucket_id=bucket_id, objects=objects)
        self._breaks = breaks

    @override
    def _serialise_transaction(
        self,
        transaction: Transaction,
        *,
        operation: PinnedAuthorityOperation,
        validate: bool,
    ) -> bytes:
        if validate and transaction.transaction_id == self._breaks:
            transaction = gross_breaking(transaction)
        return super()._serialise_transaction(transaction, operation=operation, validate=validate)
