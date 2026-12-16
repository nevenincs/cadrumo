"""Composition-root scale gate for ``bulk_classify_from_csv``.

The per-row implementation re-encrypted the entire transaction catalogue on
every update, so a 270-row batch cost ~400s of O(n) re-encryption. The batch
reads the rows it names once and writes them as a single atomic unit.

The robust regression gate is structural, not wall-clock: a 270-row batch must
write its rows exactly **once**. A generous wall-clock ceiling rides
along as a smoke check, but the save-count assertion is what fails loudly if the
O(n)-save regression ever returns.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.storage.tests.secure_sql import TestRuntimeProfile
from cadrumo.adapters.persistence.tests.runtime_profile_fixture import bucket_scoped_runtime_profile_fixture
from cadrumo.application.ledger.actions_classification import bulk_classify_from_csv
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.entrypoints.ledger_action_composition import compose_ledger_action_ports
from cadrumo.tests.log_records import delivered_records

from ...domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_YEAR = filing_year_envelope().horizon

_ROW_COUNT = 270
_BUCKET_ID = "18181818-1818-4818-8818-181818181818"


def _raw(idx: int) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=f"provider-row-{idx:04d}",
        booked_date=date(_YEAR, 5, 1),
        value_date=date(_YEAR, 5, 1),
        amount=Decimal("80.00"),
        currency="EUR",
        counterparty="Proveedor SL",
        description=f"Compra material oficina lote {idx}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=idx + 1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(_YEAR, 5, 1, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": f"row {idx}"},
    )


def _unclassified(idx: int) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": _raw(idx),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": "ES",
        },
    )


profile = bucket_scoped_runtime_profile_fixture(_BUCKET_ID, autouse=False, name="profile")


def test_bulk_classify_270_rows_persists_catalogue_once(
    profile: TestRuntimeProfile,
    caplog: pytest.LogCaptureFixture,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    bucket_id = profile.bucket_id
    ports = compose_ledger_action_ports(bucket_id=bucket_id, operation=authority_operation)

    seed_repo = ports.transaction_repository
    transactions = tuple(_unclassified(i) for i in range(_ROW_COUNT))
    seed_repo.save(
        TransactionCatalogue.from_transactions(transactions, authority=authority_operation),
        operation=authority_operation,
    )

    lines = ["transaction_id,classification,category_id"]
    lines += [f"{txn.transaction_id},BUSINESS,material_oficina" for txn in transactions]
    csv_text = "\n".join(lines) + "\n"

    # The seeding save logged its own record; let it arrive so the clear below drops it.
    delivered_records(caplog)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="cadrumo.adapters.persistence.profile.transactions"):
        start = time.perf_counter()
        result = bulk_classify_from_csv(
            bucket_id=bucket_id,
            csv_text=csv_text,
            actor="operator",
            ports=ports,
        )
    elapsed = time.perf_counter() - start

    # Every row applied, none failed.
    assert result.applied == _ROW_COUNT, result
    assert result.failures == ()
    assert result.skipped == 0

    atomic_save_events = [
        record
        for record in delivered_records(caplog, "cadrumo.adapters.persistence.profile.transactions")
        if record.getMessage().startswith(
            (
                "saved transaction catalogue",
                "saved guarded transaction catalogue",
                "wrote opened transaction rows",
                "inserted transactions",
            )
        )
    ]
    assert len(atomic_save_events) == 1
    assert atomic_save_events[0].getMessage().startswith("wrote opened transaction rows")
    assert f"written={_ROW_COUNT}" in atomic_save_events[0].getMessage()

    # Smoke ceiling: a single save keeps a 270-row batch well under the prior
    # ~400s O(n) regression. Generous to absorb CI variance.
    assert elapsed < 30.0, f"bulk classify of {_ROW_COUNT} rows took {elapsed:.1f}s"

    # The classifications actually landed.
    reloaded = every_transaction(ports.transaction_repository, operation=authority_operation)
    assert all(txn.business_classification is BusinessClassification.BUSINESS for txn in reloaded.values())
