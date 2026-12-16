"""Real-behaviour idempotency and duplicate-preservation proofs for manual ledger add.

No mocks: every case drives ``create_manual_transaction`` /
``import_ledger_transactions`` against a real encrypted
:class:`SecureObjectRepository`. Covers the guarded-idempotent keyed no-op
(P01), the same-key conflict refusal, the append-only keyless path (two genuine
identical same-day movements both persist), the content-fingerprint stamp (P02),
import-vs-manual interplay, and the adversarial hardening cases (3+ retries,
cross-bucket key reuse, zero-amount, boundary timestamps).
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TypedDict

import pytest
from pydantic import ValidationError

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.action_ports import LedgerActionPorts
from cadrumo.application.ledger.actions_import import import_ledger_transactions
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventType
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_import_ports

from ....adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from ....adapters.persistence.profile.tests.ledger_action_persistence_support import (
    BUCKET_ID,
    OTHER_BUCKET_ID,
    create_manual_row,
    parsed_import_transaction,
    repositories,
)
from ....application.ledger.tests.manual_transaction_support import create_manual_transaction
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]
_DEFAULT_AMOUNT = Decimal("25.00")
_DEFAULT_BOOKED_DATE = date(2026, 5, 2)
_DEFAULT_OCCURRED_AT = datetime(2026, 5, 4, 9, 30, tzinfo=UTC)


class _ManualTransactionBaseArgs(TypedDict):
    """Base arguments for ManualLedgerTransactionCommand construction."""

    bucket_id: str
    booked_date: date
    amount: Decimal
    direction: TransactionDirection
    description: str
    idempotency_key: str


@contextmanager
def _ledger_ports(
    objects: SecureObjectRepository,
    transaction_repository: TransactionCatalogueRepository,
    event_repository: BucketEventHistoryRepository,
    *,
    bucket_id: str = BUCKET_ID,
) -> Generator[LedgerActionPorts]:
    """Yield canonical ledger action ports over the isolated repositories."""
    with ledger_ports_for_test(
        bucket_id=bucket_id,
        objects=objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        yield ports


def _created_event_count(event_repository: BucketEventHistoryRepository, *, bucket_id: str = BUCKET_ID) -> int:
    return sum(
        1
        for event in event_repository.load().for_bucket(bucket_id)
        if event.event_type is BucketEventType.LEDGER_TRANSACTION_CREATED
    )


def _add(
    objects: SecureObjectRepository,
    transaction_repository: TransactionCatalogueRepository,
    event_repository: BucketEventHistoryRepository,
    *,
    description: str = "cash sale",
    amount: Decimal = _DEFAULT_AMOUNT,
    idempotency_key: str | None = None,
    booked_date: date = _DEFAULT_BOOKED_DATE,
    occurred_at: datetime = _DEFAULT_OCCURRED_AT,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    bucket_id: str = BUCKET_ID,
    operation: PinnedAuthorityOperation,
):
    with _ledger_ports(objects, transaction_repository, event_repository, bucket_id=bucket_id) as ports:
        return create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=bucket_id,
                booked_date=booked_date,
                amount=amount,
                direction=direction,
                description=description,
                idempotency_key=idempotency_key,
            ),
            ports=ports,
            occurred_at=occurred_at,
            operation=operation,
        )


def test_retried_keyed_add_is_guarded_noop(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Same key + identical content on retry: one row, one event, created_at unchanged, no-op signal."""
    repo, events, first = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="k-001", operation=authority_operation
    )
    first_tx = every_transaction(repo, operation=authority_operation).get(first.ref.transaction_id)
    assert first_tx is not None
    first_created_at = first_tx.created_at

    second = _add(
        secure_objects,
        repo,
        events,
        idempotency_key="k-001",
        occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
        operation=authority_operation,
    )

    catalogue = every_transaction(repo, operation=authority_operation)
    assert tuple(catalogue.transactions) == (first.ref.transaction_id,)
    assert second.ref.transaction_id == first.ref.transaction_id
    assert second.bucket_event_ids == ()
    assert _created_event_count(events) == 1
    second_tx = catalogue.get(second.ref.transaction_id)
    assert second_tx is not None
    assert second_tx.created_at == first_created_at


def test_keyed_add_three_retries_still_one_row_one_event(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """3+ retries of an identical keyed add collapse to exactly one row and one creation event."""
    repo, events, first = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="k-002", operation=authority_operation
    )
    for minute in (31, 32, 33):
        outcome = _add(
            secure_objects,
            repo,
            events,
            idempotency_key="k-002",
            occurred_at=datetime(2026, 5, 4, 9, minute, tzinfo=UTC),
            operation=authority_operation,
        )
        assert outcome.bucket_event_ids == ()
        assert outcome.ref.transaction_id == first.ref.transaction_id
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (first.ref.transaction_id,)
    assert _created_event_count(events) == 1


def test_interleaved_retry_through_fresh_repo_is_noop(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A retry observed through a fresh repository over the same store still no-ops.

    Models an interleaved/separate invocation: the single-writer upsert path
    (``_upsert_transaction`` + ``_save_transaction_catalogue_and_events``) loads
    the committed catalogue, so the second add reads the first's row and writes
    nothing rather than tearing a double-write.
    """
    repo, events, first = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="k-003", operation=authority_operation
    )
    fresh_repo, fresh_events = repositories(secure_objects)
    second = _add(
        secure_objects,
        fresh_repo,
        fresh_events,
        idempotency_key="k-003",
        occurred_at=datetime(2026, 5, 5, 8, 0, tzinfo=UTC),
        operation=authority_operation,
    )
    assert second.ref.transaction_id == first.ref.transaction_id
    assert second.bucket_event_ids == ()
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (first.ref.transaction_id,)
    assert _created_event_count(events) == 1


def test_same_key_different_content_raises_conflict(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Reusing a key for a different movement is a conflict refusal, never a silent overwrite."""
    repo, events, _ = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="k-004", operation=authority_operation
    )
    with pytest.raises(TransactionValidationError):
        _add(
            secure_objects,
            repo,
            events,
            idempotency_key="k-004",
            amount=Decimal("99.00"),
            description="different movement",
            operation=authority_operation,
        )
    # The original row is untouched and no second row appeared.
    assert len(every_transaction(repo, operation=authority_operation).transactions) == 1
    assert _created_event_count(events) == 1


def test_same_key_differing_only_in_recargo_raises_conflict(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A same-key add differing ONLY in recargo_amount is a conflict, never a silent no-op.

    Guards against a silent under-declaration: the idempotency match must include
    the recargo de equivalencia surcharge, or a retry that changes only the
    recargo would no-op and drop the new surcharge value.
    """
    repo, events = repositories(secure_objects)
    base: _ManualTransactionBaseArgs = {
        "bucket_id": BUCKET_ID,
        "booked_date": _DEFAULT_BOOKED_DATE,
        "amount": _DEFAULT_AMOUNT,
        "direction": TransactionDirection.OUTGOING,
        "description": "recargo sale",
        "idempotency_key": "rec-1",
    }
    with _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(**base, recargo_amount=Decimal("1.30")),
            ports=ports,
            occurred_at=_DEFAULT_OCCURRED_AT,
            operation=authority_operation,
        )
    with pytest.raises(TransactionValidationError), _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(**base, recargo_amount=Decimal("2.60")),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
            operation=authority_operation,
        )
    assert len(every_transaction(repo, operation=authority_operation).transactions) == 1
    assert _created_event_count(events) == 1


def test_same_key_differing_only_in_source_jurisdiction_raises_conflict(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A same-key add differing ONLY in source_jurisdiction is a conflict, never a silent no-op."""
    repo, events = repositories(secure_objects)
    base: _ManualTransactionBaseArgs = {
        "bucket_id": BUCKET_ID,
        "booked_date": _DEFAULT_BOOKED_DATE,
        "amount": _DEFAULT_AMOUNT,
        "direction": TransactionDirection.OUTGOING,
        "description": "cross-border sale",
        "idempotency_key": "jur-1",
    }
    with _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(**base, source_jurisdiction="ES"),
            ports=ports,
            occurred_at=_DEFAULT_OCCURRED_AT,
            operation=authority_operation,
        )
    with pytest.raises(TransactionValidationError), _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(**base, source_jurisdiction="PT"),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
            operation=authority_operation,
        )
    assert len(every_transaction(repo, operation=authority_operation).transactions) == 1
    assert _created_event_count(events) == 1


def test_same_key_differing_only_in_investment_asset_id_raises_conflict(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A same-key retry that only adds an investment-asset link is a conflict, never a silent no-op.

    The stored row carries no link, as every row written before the link could
    be recorded does. A faithful retry of that add still collapses to the no-op;
    a retry adding the link must not be absorbed into it, or the register
    identity the operator supplied is dropped.
    """
    repo, events = repositories(secure_objects)
    base: _ManualTransactionBaseArgs = {
        "bucket_id": BUCKET_ID,
        "booked_date": _DEFAULT_BOOKED_DATE,
        "amount": _DEFAULT_AMOUNT,
        "direction": TransactionDirection.OUTGOING,
        "description": "equipo informatico",
        "idempotency_key": "asset-1",
    }
    with _ledger_ports(secure_objects, repo, events) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(**base),
            ports=ports,
            occurred_at=_DEFAULT_OCCURRED_AT,
            operation=authority_operation,
        )
    with _ledger_ports(secure_objects, repo, events) as ports:
        retry = create_manual_transaction(
            ManualLedgerTransactionCommand(**base),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
            operation=authority_operation,
        )
    assert retry.ref.transaction_id == first.ref.transaction_id
    assert retry.bucket_event_ids == ()

    with pytest.raises(TransactionValidationError), _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(**base, investment_asset_id="bi-0001"),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 11, 0, tzinfo=UTC),
            operation=authority_operation,
        )
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (first.ref.transaction_id,)
    assert _created_event_count(events) == 1
    stored = every_transaction(repo, operation=authority_operation).get(first.ref.transaction_id)
    assert stored is not None
    assert stored.investment_asset_id is None


def test_same_key_differing_only_in_classified_by_override_raises_conflict(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A same-key add differing ONLY in classified_by_override is a conflict, never a silent no-op.

    ``classified_by_override`` is persisted content: the create path stamps it into
    ``Transaction.classified_by`` (falling back to ``manual``). An idempotency match
    that omitted it would return the stored row unchanged and silently drop the new
    classifier provenance — the failure mode
    ``aeat-cli-contract`` forbids.
    """
    repo, events = repositories(secure_objects)
    base: _ManualTransactionBaseArgs = {
        "bucket_id": BUCKET_ID,
        "booked_date": _DEFAULT_BOOKED_DATE,
        "amount": _DEFAULT_AMOUNT,
        "direction": TransactionDirection.OUTGOING,
        "description": "rule-classified sale",
        "idempotency_key": "cls-1",
    }
    with _ledger_ports(secure_objects, repo, events) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                **base,
                business_classification=BusinessClassification.BUSINESS,
                classified_by_override="rule:office-supplies",
            ),
            ports=ports,
            occurred_at=_DEFAULT_OCCURRED_AT,
            operation=authority_operation,
        )
    stored = every_transaction(repo, operation=authority_operation).get(first.ref.transaction_id)
    assert stored is not None
    assert stored.classified_by == "rule:office-supplies"

    with pytest.raises(TransactionValidationError), _ledger_ports(secure_objects, repo, events) as ports:
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                **base,
                business_classification=BusinessClassification.BUSINESS,
                classified_by_override="rule:travel",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
            operation=authority_operation,
        )

    # The refusal is loud, and the stored provenance is neither overwritten nor lost.
    assert len(every_transaction(repo, operation=authority_operation).transactions) == 1
    assert _created_event_count(events) == 1
    unchanged = every_transaction(repo, operation=authority_operation).get(first.ref.transaction_id)
    assert unchanged is not None
    assert unchanged.classified_by == "rule:office-supplies"


def test_same_key_repeating_the_same_classified_by_override_is_a_noop(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A faithful retry carrying the same override still collapses to the guarded no-op.

    Anti-tautology companion to the conflict case above: the projection must
    discriminate a CHANGED override, not refuse every classified retry.
    """
    repo, events = repositories(secure_objects)
    base: _ManualTransactionBaseArgs = {
        "bucket_id": BUCKET_ID,
        "booked_date": _DEFAULT_BOOKED_DATE,
        "amount": _DEFAULT_AMOUNT,
        "direction": TransactionDirection.OUTGOING,
        "description": "rule-classified sale",
        "idempotency_key": "cls-2",
    }
    with _ledger_ports(secure_objects, repo, events) as ports:
        first = create_manual_transaction(
            ManualLedgerTransactionCommand(
                **base,
                business_classification=BusinessClassification.BUSINESS,
                classified_by_override="rule:office-supplies",
            ),
            ports=ports,
            occurred_at=_DEFAULT_OCCURRED_AT,
            operation=authority_operation,
        )
    with _ledger_ports(secure_objects, repo, events) as ports:
        retry = create_manual_transaction(
            ManualLedgerTransactionCommand(
                **base,
                business_classification=BusinessClassification.BUSINESS,
                classified_by_override="rule:office-supplies",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 10, 0, tzinfo=UTC),
            operation=authority_operation,
        )
    assert retry.ref.transaction_id == first.ref.transaction_id
    assert retry.bucket_event_ids == ()
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (first.ref.transaction_id,)
    assert _created_event_count(events) == 1


def test_deliberate_duplicate_via_distinct_keys_two_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Two genuinely-distinct movements with identical content but distinct keys both persist."""
    repo, events, first = create_manual_row(
        secure_objects, description="retainer", idempotency_key="dup-A", operation=authority_operation
    )
    second = _add(
        secure_objects, repo, events, description="retainer", idempotency_key="dup-B", operation=authority_operation
    )
    assert first.ref.transaction_id != second.ref.transaction_id
    assert set(every_transaction(repo, operation=authority_operation).transactions) == {
        first.ref.transaction_id,
        second.ref.transaction_id,
    }
    assert _created_event_count(events) == 2


def test_keyless_identical_same_day_movements_both_persist(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The keyless path is append-only: two identical same-day cash movements both persist."""
    repo, events = repositories(secure_objects)
    first = _add(
        secure_objects,
        repo,
        events,
        description="cash tip",
        occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
        operation=authority_operation,
    )
    second = _add(
        secure_objects,
        repo,
        events,
        description="cash tip",
        occurred_at=datetime(2026, 5, 4, 14, 15, tzinfo=UTC),
        operation=authority_operation,
    )
    assert first.ref.transaction_id != second.ref.transaction_id
    assert set(every_transaction(repo, operation=authority_operation).transactions) == {
        first.ref.transaction_id,
        second.ref.transaction_id,
    }
    assert first.bucket_event_ids and second.bucket_event_ids
    assert _created_event_count(events) == 2


def test_same_key_across_two_buckets_yields_two_distinct_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A reused idempotency key in a different bucket is a distinct row (bucket-scoped id), no false no-op."""
    repo_a, _events_a, first = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="shared", operation=authority_operation
    )
    repo_b, events_b = repositories(secure_objects, bucket_id=OTHER_BUCKET_ID)
    second = _add(
        secure_objects,
        repo_b,
        events_b,
        idempotency_key="shared",
        bucket_id=OTHER_BUCKET_ID,
        operation=authority_operation,
    )
    assert first.ref.transaction_id != second.ref.transaction_id
    assert second.bucket_event_ids != ()
    assert tuple(every_transaction(repo_a, operation=authority_operation).transactions) == (first.ref.transaction_id,)
    assert tuple(every_transaction(repo_b, operation=authority_operation).transactions) == (second.ref.transaction_id,)


def test_zero_amount_add_is_refused_not_silently_deduped(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A zero-amount manual add is refused at the command boundary, never silently created or deduped."""
    repo, events = repositories(secure_objects)
    with pytest.raises(ValidationError, match="non-zero"):
        _add(
            secure_objects,
            repo,
            events,
            amount=Decimal("0"),
            description="zero correction",
            idempotency_key="z-1",
            operation=authority_operation,
        )
    assert len(every_transaction(repo, operation=authority_operation).transactions) == 0


def test_keyed_retry_is_clock_free_across_boundary_timestamps(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The keyed id is clock-free: a retry at a boundary timestamp still resolves to the no-op."""
    repo, events, first = create_manual_row(
        secure_objects,
        description="cash sale",
        idempotency_key="bound-1",
        occurred_at=datetime(2026, 5, 4, 0, 0, 0, tzinfo=UTC),
        operation=authority_operation,
    )
    retry = _add(
        secure_objects,
        repo,
        events,
        idempotency_key="bound-1",
        occurred_at=datetime(2026, 5, 4, 23, 59, 59, tzinfo=UTC),
        operation=authority_operation,
    )
    assert retry.ref.transaction_id == first.ref.transaction_id
    assert retry.bucket_event_ids == ()
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (first.ref.transaction_id,)


def test_manual_row_carries_content_fingerprint_surviving_reload(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Roundtrip a created manual row's content fingerprint across the encrypted boundary.

    Strengthened beyond a presence check: the full row is compared for strict
    equality across a FRESH repository over the same store (so the non-default
    ``import_fingerprint`` genuinely roundtrips, not merely re-defaults), and an
    anti-tautology leg proves the fingerprint is content-bound rather than a
    constant — a different movement yields a different fingerprint, so a dropped
    or content-independent fingerprint would surface as an inequality here.
    """
    repo, _events, created = create_manual_row(
        secure_objects, description="cash sale", idempotency_key="fp-1", operation=authority_operation
    )
    original = every_transaction(repo, operation=authority_operation).get(created.ref.transaction_id)
    assert original is not None
    assert original.import_fingerprint is not None
    assert len(original.import_fingerprint) == 64
    assert all(char in "0123456789abcdef" for char in original.import_fingerprint)

    # Strict save->load equality across a fresh repository reading the same store:
    # every field, the non-default import_fingerprint included, roundtrips exactly.
    fresh_repo, _fresh_events = repositories(secure_objects)
    reloaded = every_transaction(fresh_repo, operation=authority_operation).get(created.ref.transaction_id)
    assert reloaded is not None
    assert reloaded == original

    # Anti-tautology: the fingerprint is content-derived, not a constant. A row
    # with different content produces a different fingerprint.
    other_repo, other_events = repositories(secure_objects, bucket_id=OTHER_BUCKET_ID)
    other = _add(
        secure_objects,
        other_repo,
        other_events,
        description="a different movement",
        amount=Decimal("77.00"),
        bucket_id=OTHER_BUCKET_ID,
        operation=authority_operation,
    )
    other_row = every_transaction(other_repo, operation=authority_operation).get(other.ref.transaction_id)
    assert other_row is not None
    assert other_row.import_fingerprint is not None
    assert other_row.import_fingerprint != original.import_fingerprint


def test_import_recognises_a_prior_manual_movement(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A movement entered manually is recognised by a later import of the same movement (no reduplication)."""
    repo, events, manual = create_manual_row(
        secure_objects,
        description="provider import row",
        idempotency_key="m-1",
        amount=Decimal("80.00"),
        booked_date=date(2026, 5, 1),
        operation=authority_operation,
    )
    outcome = import_ledger_transactions(
        bucket_id=BUCKET_ID,
        parsed_rows=(parsed_import_transaction(),),
        ports=compose_ledger_import_ports(),
        transaction_repository=repo,
        bucket_event_repository=events,
        occurred_at=datetime(2026, 5, 6, 9, 0, tzinfo=UTC),
        operation=authority_operation,
    )
    assert outcome.summary.imported == 0
    assert outcome.summary.skipped == 1
    assert tuple(every_transaction(repo, operation=authority_operation).transactions) == (manual.ref.transaction_id,)
