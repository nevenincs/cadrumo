"""The transaction repository refuses a row its governed rules refuse before any byte is written.

Every ledger write reaches the repository's one encoder. A row built or copied
without running ``Transaction.validate_governed_facts`` (an inherited
``model_copy`` is the realistic case) is refused there under the operation's
pinned authority, so a row is never stored that its next read would refuse.
A stored row the diff leaves unchanged is compared only, never revalidated.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import override

import pytest

from .....application.ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from .....core.classification.policies import SensitivityClass
from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.iva.schema import IvaCashAccountingTreatment
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.errors import TransactionValidationError
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from .....domain.transactions.repository import transaction_object_key
from ...storage.envelope.governed_fact_codec import encode_governed_envelope_payload
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..transaction_row_writes import transaction_row_write
from ..transactions import TransactionCatalogueRepository

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "44444444-4444-4444-8444-444444444444"
_EDITED_AT = datetime(_HORIZON - 2, 5, 2, 8, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def operation() -> Iterator[PinnedAuthorityOperation]:
    """Lease one published generation per test, as a command boundary does for the ledger."""
    with bundled_indexed_authority().operation() as held:
        yield held


def _transaction(provider_id: str, amount: Decimal) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(_HORIZON - 2, 4, 10),
        value_date=date(_HORIZON - 2, 4, 10),
        amount=amount,
        currency="EUR",
        counterparty="Supplier SL",
        description=f"Movement {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=3,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(_HORIZON - 2, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": f"Movement {provider_id}"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
        }
    )


def _rule_breaking(row: Transaction) -> Transaction:
    """Copy ``row`` under the cash-accounting regime without its operation date, as a copy skips validation."""
    return row.model_copy(
        update={
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": None,
            "modified_at": _EDITED_AT,
        }
    )


def _stored_payload(objects: SecureObjectRepository, bucket_id: str, transaction_id: str) -> bytes | None:
    record = objects.load(
        TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        transaction_object_key(bucket_id, transaction_id),
        expected_class=SensitivityClass.FINANCIAL,
        max_supported_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
    )
    return None if record is None else record.payload


def test_the_broken_copy_is_refused_by_the_governed_rules(operation: PinnedAuthorityOperation) -> None:
    """The fixture row breaks a row-level governed rule only, so each refusal below is that rule's."""
    good = _transaction("funnel-rule", Decimal("77.00"))
    with pytest.raises(TransactionValidationError):
        _rule_breaking(good).validate_governed_facts(operation)


def test_save_refuses_a_changed_row_and_stores_nothing(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        stored = _transaction("funnel-save-stored", Decimal("77.00"))
        repo.save(TransactionCatalogue.from_transactions([stored], authority=operation), operation=operation)
        before = _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id)
        fresh = _transaction("funnel-save-new", Decimal("40.00"))

        with pytest.raises(LedgerWriteRefusedBeforeWriteError):
            repo.save(
                TransactionCatalogue.model_validate((_rule_breaking(stored), fresh)),
                operation=operation,
            )

        assert _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id) == before
        assert _stored_payload(profile.repository, profile.bucket_id, fresh.transaction_id) is None
        reloaded = every_transaction(TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=operation)
        assert set(reloaded.transactions) == {stored.transaction_id}
        assert (
            reloaded.transactions[stored.transaction_id].cash_accounting_treatment == stored.cash_accounting_treatment
        )


def test_save_leaves_an_unchanged_stored_row_unvalidated(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    """A stored row today's rules refuse does not block saving another row beside it."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        original = _transaction("funnel-historical", Decimal("77.00"))
        repo.save(TransactionCatalogue.from_transactions([original], authority=operation), operation=operation)
        historical = _rule_breaking(original)
        # Stored as an earlier write left it: the bytes the encoder gives without validation.
        historical_bytes = encode_governed_envelope_payload(
            historical,
            classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
            schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
            authority=operation,
            written_at=historical.modified_at,
        )
        profile.repository.apply_batch(
            (
                transaction_row_write(
                    bucket_id=profile.bucket_id,
                    transaction=historical,
                    written_at=historical.modified_at,
                    payload=historical_bytes,
                ),
            )
        )
        added = _transaction("funnel-added", Decimal("40.00"))

        repo.save(TransactionCatalogue.model_validate((historical, added)), operation=operation)

        assert _stored_payload(profile.repository, profile.bucket_id, historical.transaction_id) == historical_bytes
        assert _stored_payload(profile.repository, profile.bucket_id, added.transaction_id) is not None


def test_insert_refuses_and_stores_nothing(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        broken = _rule_breaking(_transaction("funnel-insert", Decimal("77.00")))

        with pytest.raises(LedgerWriteRefusedBeforeWriteError):
            repo.insert_with_secure_object_writes((broken,), (), operation=operation)

        assert _stored_payload(profile.repository, profile.bucket_id, broken.transaction_id) is None
        assert not TransactionCatalogueRepository(bucket_id=profile.bucket_id).exists(operation=operation)


def test_replace_refuses_and_keeps_the_stored_row(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        stored = _transaction("funnel-replace", Decimal("77.00"))
        repo.insert_with_secure_object_writes((stored,), (), operation=operation)
        before = _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id)
        current = every_transaction(repo, operation=operation).transactions[stored.transaction_id]

        with pytest.raises(LedgerWriteRefusedBeforeWriteError):
            repo.replace_if_current_with_secure_object_writes(current, _rule_breaking(current), (), operation=operation)

        assert _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id) == before


def test_replace_rows_refuses_the_whole_unit(tmp_path: Path, operation: PinnedAuthorityOperation) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        stored = _transaction("funnel-rows", Decimal("77.00"))
        repo.insert_with_secure_object_writes((stored,), (), operation=operation)
        before = _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id)
        current = every_transaction(repo, operation=operation).transactions[stored.transaction_id]
        sibling = _transaction("funnel-rows-sibling", Decimal("40.00"))

        with pytest.raises(LedgerWriteRefusedBeforeWriteError):
            repo.replace_rows_if_current_with_secure_object_writes(
                (current,), (_rule_breaking(current), sibling), (), operation=operation
            )

        assert _stored_payload(profile.repository, profile.bucket_id, stored.transaction_id) == before
        assert _stored_payload(profile.repository, profile.bucket_id, sibling.transaction_id) is None


def test_replace_rows_with_one_bad_row_among_several_stores_none_of_them(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        stored = tuple(_transaction(f"funnel-many-{index}", Decimal("77.00")) for index in range(3))
        repo.insert_with_secure_object_writes(stored, (), operation=operation)
        ids = [row.transaction_id for row in stored]
        before = {key: _stored_payload(profile.repository, profile.bucket_id, key) for key in ids}
        opened = tuple(every_transaction(repo, operation=operation).transactions[key] for key in ids)
        edited = (
            opened[0].model_copy(update={"group_label": "kept apart", "modified_at": _EDITED_AT}),
            _rule_breaking(opened[1]),
            opened[2].model_copy(update={"group_label": "kept apart", "modified_at": _EDITED_AT}),
        )

        with pytest.raises(LedgerWriteRefusedBeforeWriteError) as refused:
            repo.replace_rows_if_current_with_secure_object_writes(opened, edited, (), operation=operation)

        assert refused.value.fault == "ERROR_TRANSACTION_VALIDATION"
        assert isinstance(refused.value.__cause__, TransactionValidationError)
        assert {key: _stored_payload(profile.repository, profile.bucket_id, key) for key in ids} == before


class _CorrectionBreakingRepository(TransactionCatalogueRepository):
    """Hand the real encoder a correction copy its governed rules refuse."""

    @override
    def _serialise_transaction(
        self, transaction: Transaction, *, operation: PinnedAuthorityOperation, validate: bool
    ) -> bytes:
        if validate:
            transaction = _rule_breaking(transaction)
        return super()._serialise_transaction(transaction, operation=operation, validate=validate)


def test_invoice_correction_is_refused_before_any_write_is_prepared(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    """The correction copies the stored row, so a copy its rules refuse yields no write to commit."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).insert_with_secure_object_writes(
            (_transaction("funnel-correction", Decimal("77.00")),), (), operation=operation
        )
        repo = _CorrectionBreakingRepository(bucket_id=profile.bucket_id)
        current = next(iter(every_transaction(repo, operation=operation).transactions.values()))
        before = _stored_payload(profile.repository, profile.bucket_id, current.transaction_id)

        with pytest.raises(LedgerWriteRefusedBeforeWriteError):
            repo.prepare_invoice_correction(
                current, corrected_invoice_id="f" * 64, occurred_at=_EDITED_AT, operation=operation
            )

        assert _stored_payload(profile.repository, profile.bucket_id, current.transaction_id) == before
