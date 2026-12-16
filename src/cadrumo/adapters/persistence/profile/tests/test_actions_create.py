"""Manual ledger transaction application tests split by workflow."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.fx.ecb_provider import EcbReferenceRateProvider
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.errors import StorageValidationError
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger.models import ManualLedgerTransactionCommand
from cadrumo.domain.buckets.event import BucketEventObjectType, BucketEventType
from cadrumo.domain.currency.service import CurrencyNormalizationService
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.errors import TransactionValidationError
from cadrumo.domain.transactions.raw_transaction import SourceFormat
from cadrumo.tests.ecb_stub import ecb_csv_fetch

from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .ledger_action_create_support import (
    PROVENANCE_RAW_FIELD_EXPECTATIONS,
    TAXABLE_IVA_EXPECTATIONS,
    drive_create_manual_transaction,
)
from .ledger_action_persistence_support import (
    BUCKET_ID,
    OTHER_BUCKET_ID,
    repositories,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

__all__ = ["secure_objects"]


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    """Provide one isolated encrypted profile store for each integration case."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        yield profile.repository


def test_create_manual_transaction_returns_bucket_ref(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.result.ref.bucket_id == BUCKET_ID


def test_create_manual_transaction_persists_source_provenance(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.persisted.raw.provenance.source_format is SourceFormat.MANUAL
    assert outcome.persisted.raw.provenance.provider_name == "manual-ledger"


def test_create_manual_transaction_persists_raw_field(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    for field, expected in PROVENANCE_RAW_FIELD_EXPECTATIONS:
        assert outcome.persisted.raw.raw_fields[field] == expected, field


def test_create_manual_transaction_persists_purchase_invoice_evidence_in_raw_fields(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.persisted.raw.raw_fields["purchase_invoice_evidence_id"] == outcome.purchase_invoice_evidence_id


def test_create_manual_transaction_persists_taxable_iva(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    for attribute, expected in TAXABLE_IVA_EXPECTATIONS:
        assert getattr(outcome.persisted, attribute) == expected, attribute


def test_create_manual_transaction_links_purchase_invoice_evidence(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.persisted.purchase_invoice_evidence_id == outcome.purchase_invoice_evidence_id


def test_create_manual_transaction_records_audit_actor_and_command(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.persisted.created_by == "operator-A"
    assert outcome.persisted.source_command == "aeat app ledger add"
    assert outcome.persisted.created_event_id == outcome.result.bucket_event_ids[0]


def test_create_manual_transaction_persists_evidence_provenance(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    provenance = outcome.persisted.evidence_provenance[0]
    assert provenance.evidence_id == outcome.purchase_invoice_evidence_id
    assert provenance.evidence_kind == "purchase_invoice_evidence"
    assert provenance.actor == "operator-A"
    assert provenance.bucket_event_id == outcome.result.bucket_event_ids[0]


def test_create_manual_transaction_classifies_as_business(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert outcome.persisted.business_classification is BusinessClassification.BUSINESS
    assert outcome.persisted.classified_by == "manual"


def test_create_manual_transaction_emits_bucket_event_chain(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    outcome = drive_create_manual_transaction(secure_objects, operation=authority_operation)
    assert [event.event_id for event in outcome.events] == list(outcome.result.bucket_event_ids)
    first = outcome.events[0]
    assert first.event_type is BucketEventType.LEDGER_TRANSACTION_CREATED
    assert first.object_type is BucketEventObjectType.LEDGER_TRANSACTION
    assert first.object_id == outcome.result.ref.transaction_id
    assert first.payload["source_command"] == "aeat app ledger add"


def test_create_manual_transaction_rejects_repository_bucket_mismatch(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository, event_repository = repositories(secure_objects, bucket_id=OTHER_BUCKET_ID)

    with (
        pytest.raises(TransactionValidationError, match="bucket_id"),
        ledger_ports_for_test(
            bucket_id=OTHER_BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("10.00"),
                direction=TransactionDirection.OUTGOING,
                description="wrong bucket",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )


def test_create_manual_transaction_default_event_repository_fails_closed_for_inactive_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    transaction_repository = TransactionCatalogueRepository(bucket_id=OTHER_BUCKET_ID, objects=secure_objects)

    # The production default binds event history through the requested bucket's
    # own runtime; the live session serves only the active bucket, so it refuses.
    with (
        pytest.raises(StorageValidationError),
        ledger_ports_for_test(
            bucket_id=OTHER_BUCKET_ID,
            objects=secure_objects,
            transaction_repository=transaction_repository,
            bucket_event_repository=BucketEventHistoryRepository(
                objects=secure_object_repository_for_bucket(OTHER_BUCKET_ID),
            ),
        ) as ports,
    ):
        create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=OTHER_BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("10.00"),
                direction=TransactionDirection.OUTGOING,
                description="inactive bucket",
                actor="operator-A",
                source_command="aeat app ledger add",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )


def test_manual_foreign_currency_row_converts_at_entry(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A manually entered GBP row carries fx_rate and value_in_eur.

    Without conversion at entry the row persists with ``value_in_eur = None``
    and every aggregation gate withholds it, so a manually entered foreign
    invoice never reaches the modelo at all.
    """
    from datetime import date as _date

    transaction_repository, event_repository = repositories(secure_objects)
    # ECB EXR.D.GBP.EUR.SP00.A 2026-05-02 stubbed at the real 2025-03-14 quote.
    quote = Decimal("0.84183")
    normalizer = CurrencyNormalizationService(
        rate_provider=EcbReferenceRateProvider(fetch=ecb_csv_fetch({"GBP": {_date(2026, 5, 2): quote}})),
    )

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("1000.00"),
                currency="GBP",
                direction=TransactionDirection.INCOMING,
                description="UK client invoice",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            currency_normalizer=normalizer,
            operation=authority_operation,
        )

    expected_eur = (Decimal("1000.00") * (Decimal("1") / quote)).quantize(Decimal("0.01"))
    assert result.transaction.fx_rate == Decimal("1") / quote
    assert result.transaction.value_in_eur == expected_eur
    assert result.transaction.raw.currency == "GBP"
    # The native amount is untouched; only the euro equivalent is added.
    assert result.transaction.raw.amount == Decimal("1000.00")


def test_manual_eur_row_carries_no_conversion_stamp(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A euro row is already euro: stamping it would imply a conversion that never happened."""
    transaction_repository, event_repository = repositories(secure_objects)

    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        result = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=BUCKET_ID,
                booked_date=date(2026, 5, 2),
                amount=Decimal("100.00"),
                direction=TransactionDirection.INCOMING,
                description="Domestic invoice",
            ),
            ports=ports,
            occurred_at=datetime(2026, 5, 4, 9, 30, tzinfo=UTC),
            operation=authority_operation,
        )

    assert result.transaction.raw.currency == "EUR"
    assert result.transaction.fx_rate is None
    assert result.transaction.value_in_eur is None
