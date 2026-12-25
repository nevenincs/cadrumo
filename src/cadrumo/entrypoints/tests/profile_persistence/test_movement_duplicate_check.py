"""The movement check finds the stored movements of one date and amount, says what else they share, and writes nothing."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select

from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ....adapters.persistence.storage.sql.tables import secure_object_route_table, secure_objects_table
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.ledger.duplicate_check_operation import (
    LEDGER_DUPLICATE_MATCHES_MAX,
    LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
    LedgerDuplicateExecutionResult,
    LedgerDuplicateExecutor,
    LedgerDuplicateRequest,
    LedgerDuplicateResult,
)
from ....application.ledger.models import LedgerImportDuplicateRule
from ....application.operations.models import OperationRequest
from ....application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from ....core.operations import profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.transactions.enums import TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "d0c5d0c5-0000-4000-8000-0000000000d2"


def _day() -> date:
    return date(filing_year_envelope().horizon, 2, 15)


@pytest.fixture
def objects(tmp_path: Path) -> Generator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


@pytest.fixture
def ledger(objects: SecureObjectRepository, operation: PinnedAuthorityOperation) -> TransactionCatalogueRepository:
    repository = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    repository.adopt_stored_layout(operation=operation)
    return repository


def _movement(
    name: str,
    *,
    amount: str = "12.50",
    booked: date | None = None,
    value: date | None = None,
    currency: str = "EUR",
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    account: str | None = None,
    state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE,
) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=name,
                booked_date=booked or _day(),
                value_date=value,
                amount=Decimal(amount),
                currency=currency,
                description=f"synthetic movement {name}",
                provenance=RawProvenance(
                    source_path=Path("synthetic.csv"),
                    source_sha256="c" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.CSV,
                    ingested_at=datetime(_day().year, 3, 1, tzinfo=UTC),
                    provider_name="synthetic",
                ),
                raw_fields={},
            ),
            "direction": direction,
            "source_jurisdiction": "ES",
            "group_label": None,
            "own_account_id": account,
            "lifecycle_state": state,
        }
    )


def _ask(operation: PinnedAuthorityOperation, **facts: object) -> LedgerDuplicateResult:
    operands = RecordingOperands("0" * 64)
    asked = {"booked_date": _day(), "amount": "12.5", "direction": "OUTGOING"} | facts
    request = OperationRequest[LedgerDuplicateRequest](
        definition_id=LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(_BUCKET),
        payload=LedgerDuplicateRequest.model_validate({"profile_id": UUID(_BUCKET)} | asked),
    )
    context = executor_context(
        LEDGER_DUPLICATE_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=RecordingEvents(),
        operands=operands,
    )
    asyncio.run(LedgerDuplicateExecutor().execute(request, context))
    (stored,) = operands.stored
    assert isinstance(stored, LedgerDuplicateExecutionResult)
    return stored.result


def test_a_repeated_movement_is_found_with_what_it_shares_whatever_the_spelling_of_its_amount(
    ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    stored = _movement("payment", account="acc-1")
    ledger.insert_with_secure_object_writes((stored,), (), operation=operation)

    answer = _ask(operation, amount="12.5", own_account_id="acc-1")

    assert (answer.checked, answer.not_checked_reason, answer.match_count) == (True, None, 1)
    assert answer.rule is LedgerImportDuplicateRule.SAME_DATE_AND_AMOUNT
    (match,) = answer.matches
    assert (match.transaction_id, match.lifecycle_state) == (stored.transaction_id, TransactionLifecycleState.ACTIVE)
    assert (match.same_direction, match.same_currency, match.same_account) == (True, True, True)


def test_every_movement_of_the_day_and_amount_is_named_and_the_closest_comes_first(
    ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    refund = _movement("refund", direction=TransactionDirection.INCOMING)
    dollars = _movement("dollars", currency="USD")
    elsewhere = _movement("elsewhere", account="acc-2")
    payment = _movement("payment", account="acc-1", state=TransactionLifecycleState.ARCHIVED)
    ledger.insert_with_secure_object_writes((refund, dollars, elsewhere, payment), (), operation=operation)

    answer = _ask(operation, own_account_id="acc-1")

    assert answer.match_count == 4
    assert [
        (match.transaction_id, match.same_direction, match.same_currency, match.same_account, match.lifecycle_state)
        for match in answer.matches
    ] == [
        (payment.transaction_id, True, True, True, TransactionLifecycleState.ARCHIVED),
        (elsewhere.transaction_id, True, True, False, TransactionLifecycleState.ACTIVE),
        (dollars.transaction_id, True, False, None, TransactionLifecycleState.ACTIVE),
        (refund.transaction_id, False, True, None, TransactionLifecycleState.ACTIVE),
    ]


def test_the_value_date_decides_the_day_and_a_neighbouring_day_or_cent_matches_nothing(
    ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    next_day = _day() + timedelta(days=1)
    stored = _movement("valued", booked=_day(), value=next_day)
    ledger.insert_with_secure_object_writes((stored,), (), operation=operation)

    assert _ask(operation, booked_date=next_day).matches[0].transaction_id == stored.transaction_id
    assert _ask(operation, booked_date=_day(), value_date=next_day).match_count == 1
    for facts in ({"booked_date": _day()}, {"booked_date": next_day, "amount": "12.51"}):
        answer = _ask(operation, **facts)
        assert (answer.checked, answer.match_count, answer.matches) == (True, 0, ())


def test_more_matches_than_are_listed_are_still_counted(
    ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    many = tuple(_movement(f"row-{index}") for index in range(LEDGER_DUPLICATE_MATCHES_MAX + 1))
    ledger.insert_with_secure_object_writes(many, (), operation=operation)

    answer = _ask(operation)

    assert answer.match_count == LEDGER_DUPLICATE_MATCHES_MAX + 1
    assert len(answer.matches) == LEDGER_DUPLICATE_MATCHES_MAX


def test_a_store_that_cannot_answer_says_it_was_not_checked(
    objects: SecureObjectRepository, ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    ledger.insert_with_secure_object_writes((_movement("payment"),), (), operation=operation)
    with objects._engine.begin() as connection:
        connection.execute(delete(secure_object_route_table))

    answer = _ask(operation)

    assert (answer.checked, answer.not_checked_reason, answer.match_count, answer.matches) == (
        False,
        "store_needs_upgrade",
        0,
        (),
    )


def test_asking_writes_nothing(
    objects: SecureObjectRepository, ledger: TransactionCatalogueRepository, operation: PinnedAuthorityOperation
) -> None:
    ledger.insert_with_secure_object_writes((_movement("payment"),), (), operation=operation)

    def stored() -> list[object]:
        with objects._engine.connect() as connection:
            return [
                tuple(row)
                for table in (secure_objects_table, secure_object_route_table)
                for row in connection.execute(select(table)).all()
            ]

    before = stored()
    assert _ask(operation).match_count == 1
    assert stored() == before


@pytest.mark.parametrize(
    "facts",
    [{"amount": "-12.50"}, {"amount": "12,50"}, {"direction": "SIDEWAYS"}, {"currency": "eur"}, {"booked_date": None}],
)
def test_a_movement_that_cannot_be_looked_up_as_stated_is_refused(facts: dict[str, object]) -> None:
    asked = {"profile_id": UUID(_BUCKET), "booked_date": _day(), "amount": "12.50", "direction": "OUTGOING"}
    with pytest.raises(ValidationError):
        LedgerDuplicateRequest.model_validate(asked | facts)
