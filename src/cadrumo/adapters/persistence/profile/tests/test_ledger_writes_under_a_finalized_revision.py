"""A ledger write to a movement a finalized declaration cites is accepted; the declaration says it moved.

The ledger is financial data a calculation only reads, so no ledger write asks
a declaration anything. Whether a finalized declaration still matches the
movements it cited is the declaration's own question, answered when it is
read: the digest a check recorded and the ledger anchor it took are compared
against the movements as they are now.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.aggregation.ledger_filing_snapshot import (
    compute_ledger_filing_snapshot,
    evaluate_ledger_filing_staleness,
)
from cadrumo.application.ledger.actions_lifecycle import remove_manual_transaction
from cadrumo.application.ledger.manual_update import update_manual_transaction
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.application.modelo.verification_report_facts import verification_sources_digest
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.ledger_walk import every_transaction

from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import BUCKET_ID, create_manual_row, repositories
from .remove_draft_revision_support import seed_revision_citing_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CAPTURED_AT = datetime(1980, 5, 3, 9, 0, tzinfo=UTC)


def _citing_revision(
    secure_objects: SecureObjectRepository, revision_id: str, *, operation: PinnedAuthorityOperation
) -> CalculationRevision:
    revision = (
        CalculationRevisionCatalogueRepository(objects=secure_objects).load(operation=operation).revisions[revision_id]
    )
    assert revision.state is CalculationRevisionState.VERIFICADO_COMPLETO
    return revision


def test_a_classification_of_a_cited_movement_is_accepted_and_the_declaration_reports_it_changed(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository, created = create_manual_row(
        secure_objects, description="fee a finalized 303 cites", idempotency_key="cited-fee", operation=operation
    )
    transaction_id = created.ref.transaction_id
    revision_id = seed_revision_citing_transaction(
        secure_objects,
        transaction_id=transaction_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        period_code="2T",
        operation=operation,
    )
    revision = _citing_revision(secure_objects, revision_id, operation=operation)
    as_checked = transaction_repository.load_by_ids(revision.source_transaction_ids, operation=operation)
    recorded_digest = verification_sources_digest(revision, as_checked)
    anchor = compute_ledger_filing_snapshot(
        source_transaction_ids=revision.source_transaction_ids, catalogue=as_checked, captured_at=_CAPTURED_AT
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        classified = update_manual_transaction(
            transaction_id=transaction_id,
            command=ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=as_checked.transactions[transaction_id].raw.booked_date,
                amount=Decimal("25.00"),
                direction=TransactionDirection.OUTGOING,
                description="fee a finalized 303 cites",
                idempotency_key="cited-fee",
                business_classification=BusinessClassification.BUSINESS,
                taxable_base=Decimal("25.00"),
                iva_rate=Decimal("0"),
                iva_amount=Decimal("0"),
            ),
            ports=ports,
            occurred_at=datetime.now(UTC),
        )

    assert classified.ref.transaction_id == transaction_id
    assert classified.transaction.taxable_base == Decimal("25.00")
    assert classified.bucket_event_ids
    unchanged = _citing_revision(secure_objects, revision_id, operation=operation)
    assert unchanged == revision
    now = transaction_repository.load_by_ids(revision.source_transaction_ids, operation=operation)
    assert verification_sources_digest(unchanged, now) != recorded_digest
    verdict = evaluate_ledger_filing_staleness(anchor, now)
    assert verdict.is_stale
    assert tuple(verdict.changed) == (transaction_id,)


def test_a_removal_of_a_cited_movement_is_accepted_and_the_declaration_reports_it_gone(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    _, _, created = create_manual_row(
        secure_objects, description="row a finalized 303 cites", idempotency_key="cited-row", operation=operation
    )
    transaction_id = created.ref.transaction_id
    revision_id = seed_revision_citing_transaction(
        secure_objects,
        transaction_id=transaction_id,
        state=CalculationRevisionState.VERIFICADO_COMPLETO,
        period_code="2T",
        operation=operation,
    )
    transaction_repository, event_repository = repositories(secure_objects)
    revision = _citing_revision(secure_objects, revision_id, operation=operation)
    as_checked = transaction_repository.load_by_ids(revision.source_transaction_ids, operation=operation)
    recorded_digest = verification_sources_digest(revision, as_checked)
    anchor = compute_ledger_filing_snapshot(
        source_transaction_ids=revision.source_transaction_ids, catalogue=as_checked, captured_at=_CAPTURED_AT
    )

    report = remove_manual_transaction(
        bucket_id=BUCKET_ID,
        transaction_id=transaction_id,
        actor="operator-A",
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
        operation=operation,
    )

    assert report.removed
    assert every_transaction(transaction_repository, operation=operation).get(transaction_id) is None
    now = transaction_repository.load_by_ids(revision.source_transaction_ids, operation=operation)
    assert verification_sources_digest(revision, now) != recorded_digest
    verdict = evaluate_ledger_filing_staleness(anchor, now)
    assert verdict.is_stale
    assert tuple(verdict.removed) == (transaction_id,)
