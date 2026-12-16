"""The door to a movement a refusal names opens the Libro on the quarter that shows that movement."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from ....core.external_constants import OutputLanguage
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction
from ...ledger.actions_manual import transaction_from_command
from ...ledger.models import ManualLedgerTransactionCommand
from ...operations.next_step import OperationOpenMovementStepV1
from ...operations.public_period import PublicPeriod
from ..calculation_preparation import open_movement_step, open_stored_movement_step

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_YEAR = filing_year_envelope().horizon


def _movement(booked: date, *, value: date | None = None, operation: PinnedAuthorityOperation) -> Transaction:
    return transaction_from_command(
        ManualLedgerTransactionCommand(
            bucket_id=str(uuid4()),
            booked_date=booked,
            value_date=value,
            amount=Decimal("2420.00"),
            currency="EUR",
            direction=TransactionDirection.INCOMING,
            description="Cobro factura",
            actor="operator",
            source_command="test",
        ),
        occurred_at=datetime(_YEAR, 12, 31, 12, tzinfo=UTC),
        operation=operation,
    )


def _step(movement: Transaction) -> OperationOpenMovementStepV1:
    step = open_stored_movement_step(movement)(OutputLanguage.ES)
    assert isinstance(step, OperationOpenMovementStepV1)
    return step


@pytest.mark.parametrize(
    ("booked", "value", "quarter"),
    [
        (date(_YEAR, 9, 15), None, "3T"),
        (date(_YEAR, 1, 1), None, "1T"),
        (date(_YEAR, 12, 31), None, "4T"),
        # The Libro files a movement under its value date where it has one.
        (date(_YEAR, 9, 30), date(_YEAR, 10, 1), "4T"),
    ],
)
def test_the_door_names_the_quarter_that_shows_the_movement(
    booked: date, value: date | None, quarter: str, authority_operation: PinnedAuthorityOperation
) -> None:
    movement = _movement(booked, value=value, operation=authority_operation)

    step = _step(movement)

    assert step.transaction_id == movement.transaction_id
    assert step.period == PublicPeriod(filing_year=_YEAR, code=quarter)


def test_a_door_built_without_the_movement_names_no_period() -> None:
    step = open_movement_step("a" * 64)(OutputLanguage.ES)

    assert isinstance(step, OperationOpenMovementStepV1)
    assert step.period is None
