"""Manual ledger transaction create tests for evidence validation failures."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.manual_update import attach_manual_transaction_evidence
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.attachments.enums import AttachmentKind, AttachmentSource
from cadrumo.domain.attachments.models import Attachment
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.transactions.ledger_walk import every_transaction
from .ledger_action_create_support import ledger_ports_for_test
from .ledger_action_persistence_support import (
    BUCKET_ID,
    OTHER_BUCKET_ID,
    purchase_invoice,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


def _seed_evidence_free_transaction(
    secure_objects: SecureObjectRepository, *, idempotency_key: str, operation: PinnedAuthorityOperation
) -> str:
    transaction_repository, event_repository = repositories(secure_objects)
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 1),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                idempotency_key=idempotency_key,
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 1, 8, 0, tzinfo=UTC),
            operation=operation,
        )
    return created.ref.transaction_id


def test_create_manual_transaction_rejects_missing_purchase_evidence(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    invoice_repository = InvoiceCatalogueRepository(objects=secure_objects)
    invoice_repository.save(InvoiceCatalogue(), operation=authority_operation)

    with (
        pytest.raises(TransactionValidationError, match="purchase_invoice_evidence_id"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            invoice_repository=invoice_repository,
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                purchase_invoice_evidence_id="missing-purchase-evidence",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    assert every_transaction(transaction_repository, operation=authority_operation).transactions == {}
    assert event_repository.load().events == {}


def test_create_manual_transaction_rejects_missing_attachment_manifest(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    objects = secure_objects

    with (
        pytest.raises(TransactionValidationError, match="attachment_ids"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            attachment_store=AttachmentStore(objects=objects),
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                attachment_ids=("a" * 64,),
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    assert every_transaction(transaction_repository, operation=authority_operation).transactions == {}
    assert event_repository.load().events == {}


def test_create_manual_transaction_rejects_purchase_evidence_from_other_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    invoice_repository = InvoiceCatalogueRepository(objects=secure_objects)
    other_bucket_invoice = purchase_invoice().model_copy(update={"bucket_id": OTHER_BUCKET_ID})
    invoice_repository.save(build_invoice_catalogue((other_bucket_invoice,)), operation=authority_operation)

    with (
        pytest.raises(TransactionValidationError, match="command bucket"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            invoice_repository=invoice_repository,
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                purchase_invoice_evidence_id=other_bucket_invoice.invoice_id,
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    assert every_transaction(transaction_repository, operation=authority_operation).transactions == {}
    assert event_repository.load().events == {}


def test_create_manual_transaction_rejects_attachment_from_other_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    objects = secure_objects
    store = AttachmentStore(objects=objects)
    body = b"%PDF-1.4\nother bucket evidence\n%%EOF"
    attachment_id = store.put_bytes(body)
    store.write_manifest(
        Attachment(
            attachment_id=attachment_id,
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="other-bucket.pdf",
            sha256=hashlib.sha256(body).hexdigest(),
            mime_type="application/pdf",
            bytes_size=len(body),
            captured_at=datetime(2026, 5, 4, 9, 0, tzinfo=UTC),
            bucket_id=OTHER_BUCKET_ID,
            captured_by="operator-B",
            source_command="aeat app ledger attach",
        ),
    )

    with (
        pytest.raises(TransactionValidationError, match="command bucket"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            attachment_store=store,
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("121.00"),
                direction=TransactionDirection.OUTGOING,
                description="material oficina",
                attachment_ids=(attachment_id,),
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    assert every_transaction(transaction_repository, operation=authority_operation).transactions == {}
    assert event_repository.load().events == {}


# ── attach-time parity: the same missing / cross-bucket policy as create ──────
#
# Create validates evidence through _verify_evidence_references on the command;
# attach delegates to the same validator via the manual-write path. These tests
# assert the attach door enforces byte-for-byte the same refusals as create, so
# neither door is a weaker route into the evidence catalogue.


def test_attach_rejects_missing_purchase_evidence(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    invoice_repository = InvoiceCatalogueRepository(objects=secure_objects)
    invoice_repository.save(InvoiceCatalogue(), operation=authority_operation)
    transaction_id = _seed_evidence_free_transaction(
        secure_objects, idempotency_key="attach-missing-evidence", operation=authority_operation
    )

    with (
        pytest.raises(TransactionValidationError, match="purchase_invoice_evidence_id"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            invoice_repository=invoice_repository,
        ) as ports,
    ):
        attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id="missing-purchase-evidence",
            actor="operator-B",
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    persisted = every_transaction(transaction_repository, operation=authority_operation).get(transaction_id)
    assert persisted is not None
    assert persisted.purchase_invoice_evidence_id is None


def test_attach_rejects_purchase_evidence_from_other_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    invoice_repository = InvoiceCatalogueRepository(objects=secure_objects)
    other_bucket_invoice = purchase_invoice().model_copy(update={"bucket_id": OTHER_BUCKET_ID})
    invoice_repository.save(build_invoice_catalogue((other_bucket_invoice,)), operation=authority_operation)
    transaction_id = _seed_evidence_free_transaction(
        secure_objects, idempotency_key="attach-cross-bucket-evidence", operation=authority_operation
    )

    with (
        pytest.raises(TransactionValidationError, match="command bucket"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            invoice_repository=invoice_repository,
        ) as ports,
    ):
        attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=other_bucket_invoice.invoice_id,
            actor="operator-B",
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    persisted = every_transaction(transaction_repository, operation=authority_operation).get(transaction_id)
    assert persisted is not None
    assert persisted.purchase_invoice_evidence_id is None


def test_attach_rejects_missing_attachment_manifest(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    transaction_id = _seed_evidence_free_transaction(
        secure_objects, idempotency_key="attach-missing-attachment", operation=authority_operation
    )

    with (
        pytest.raises(TransactionValidationError, match="attachment_ids"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            attachment_store=AttachmentStore(objects=secure_objects),
        ) as ports,
    ):
        attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            attachment_ids=("a" * 64,),
            actor="operator-B",
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    persisted = every_transaction(transaction_repository, operation=authority_operation).get(transaction_id)
    assert persisted is not None
    assert persisted.attachment_ids == ()


def test_attach_rejects_attachment_from_other_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects)
    store = AttachmentStore(objects=secure_objects)
    body = b"%PDF-1.4\nother bucket evidence\n%%EOF"
    attachment_id = store.put_bytes(body)
    store.write_manifest(
        Attachment(
            attachment_id=attachment_id,
            kind=AttachmentKind.INVOICE_PDF,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="other-bucket.pdf",
            sha256=hashlib.sha256(body).hexdigest(),
            mime_type="application/pdf",
            bytes_size=len(body),
            captured_at=datetime(2026, 5, 4, 9, 0, tzinfo=UTC),
            bucket_id=OTHER_BUCKET_ID,
            captured_by="operator-B",
            source_command="aeat app ledger attach",
        ),
    )
    transaction_id = _seed_evidence_free_transaction(
        secure_objects, idempotency_key="attach-cross-bucket-attachment", operation=authority_operation
    )

    with (
        pytest.raises(TransactionValidationError, match="command bucket"),
        ledger_ports_for_test(
            bucket_id=BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            attachment_store=store,
        ) as ports,
    ):
        attach_manual_transaction_evidence(
            bucket_id=BUCKET_ID,
            transaction_id=transaction_id,
            attachment_ids=(attachment_id,),
            actor="operator-B",
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    persisted = every_transaction(transaction_repository, operation=authority_operation).get(transaction_id)
    assert persisted is not None
    assert persisted.attachment_ids == ()
