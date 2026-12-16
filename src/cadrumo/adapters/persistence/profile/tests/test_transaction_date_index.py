"""Coverage for the ledger index: membership, routing dates and day counts of a bucket's transactions.

:meth:`~adapters.persistence.profile.transactions.TransactionCatalogueRepository.load_for_date_range`
selects candidate transaction ids from the
:data:`~adapters.persistence.storage.sql.tables.ledger_transaction_index_table` rows
before decrypting only that subset -- never a full-namespace scan. The index
rows are written in the transaction that writes the encrypted rows, so the
two cannot disagree; a store that arrives with rows and no index has it
rebuilt from the rows on first use.

See Also:
    :meth:`~adapters.persistence.profile.transactions.TransactionCatalogueRepository.partition_by_date_range`:
        Split that returns in-window transactions and plaintext out-of-window
        projections.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy import inspect as sa_inspect

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from .....domain.transactions.ledger_walk import every_transaction
from .....domain.transactions.models import Transaction, TransactionCatalogue
from .....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...storage.secure_object_namespaces import TRANSACTION_CATALOGUE_NAMESPACE
from ...storage.sql.session import session_scope
from ...storage.sql.tables import ledger_transaction_index_table, metadata, secure_objects_table
from ...storage.tests.secure_sql import isolated_runtime_profile
from ..store_upgrade import ProfileStoreNeedsUpgradeError
from ..transactions import TransactionCatalogueRepository
from .date_index_inventory import all_date_index_rows, day_counted_rows, lose_ledger_index

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]

_BUCKET_ID = "44444444-4444-4444-8444-444444444444"
_PAGE_YEAR = filing_year_envelope().horizon

_NON_SENSITIVE_COLUMNS = frozenset(
    {
        "id",
        "bucket_id",
        "transaction_id",
        "filing_date",
        # Routing dates only, same non-sensitive class as ``filing_date``: the
        # inclusive span of every date the row can file an observation under,
        # so a period partition selects on overlap rather than on the filing
        # date alone. Carries no amount, counterparty, or other financial fact.
        "eligible_from",
        "eligible_to",
        # A keyed digest of the provider id, never the id: see the test below
        # that reads the stored bytes.
        "provider_key",
    },
)


def _raw(provider_id: str, filing_date: date, amount: Decimal, description: str) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=filing_date,
        value_date=filing_date,
        amount=amount,
        currency="EUR",
        counterparty="Supplier SL",
        description=description,
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(2024, 1, 1, 9, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": description},
    )


def dated_transaction(*, provider_id: str, filing_date: date, amount: Decimal, description: str) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": _raw(provider_id, filing_date, amount, description),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
        },
    )


def _cash_accounting_transaction(
    *,
    provider_id: str,
    filing_date: date,
    operation_date: date,
    payment_date: date,
) -> Transaction:
    """Build a real criterio-de-caja row whose devengo date differs from its filing date."""
    return Transaction.model_validate(
        {
            "raw": _raw(provider_id, filing_date, Decimal("1210.00"), "criterio de caja"),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.BUSINESS,
            "source_jurisdiction": "ES",
            "group_label": None,
            "taxable_base": Decimal("1000.00"),
            "iva_rate": Decimal("0.21"),
            "iva_amount": Decimal("210.00"),
            "iva_category": IvaCategory("domestic_general"),
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": operation_date,
            "cash_accounting_payment_evidence": (
                IvaCashAccountingPaymentEvidence(
                    payment_date=payment_date,
                    taxable_base=Decimal("1000.00"),
                    iva_amount=Decimal("210.00"),
                    recargo_amount=Decimal("0.00"),
                ),
            ),
            "classified_at": datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _normalise_sql(statement: str) -> str:
    return " ".join(statement.lower().split())


@pytest.mark.parametrize("descending", [True, False])
def test_date_page_decodes_only_its_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, descending: bool, authority_operation: PinnedAuthorityOperation
) -> None:
    rows = [
        dated_transaction(
            provider_id=f"page-{i}",
            filing_date=date(_PAGE_YEAR, 1, 1 + i // 4),
            amount=Decimal(i + 1),
            description=f"expense {i}",
        )
        for i in range(24)
    ]
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        repo.save(
            TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
        )
        decode = repo._decode_targeted_row
        decoded = []

        def observe(payload: bytes, *, read_context: str, operation: PinnedAuthorityOperation):
            envelope = decode(payload, read_context=read_context, operation=operation)
            decoded.append(envelope.payload.transaction_id)
            return envelope

        monkeypatch.setattr(repo, "_decode_targeted_row", observe)
        start, end = date(_PAGE_YEAR, 1, 2), date(_PAGE_YEAR, 1, 5)
        expected = sorted(
            (row for row in rows if start <= row.raw.booked_date <= end),
            key=lambda row: ((-1 if descending else 1) * row.raw.booked_date.toordinal(), row.transaction_id),
        )
        held = expected[2]
        result = repo.load_date_page(
            start,
            end,
            descending=descending,
            after=(held.raw.booked_date, held.transaction_id),
            limit=5,
            operation=authority_operation,
        )
        assert result is not None
        page, total = result
        assert total == len(expected)
        expected_ids = [row.transaction_id for row in expected[3:8]]
        assert [row.transaction_id for row in page] == expected_ids
        assert sorted(decoded) == sorted(expected_ids)


def test_date_index_table_carries_only_non_sensitive_routing_columns(
    tmp_path: Path,
) -> None:
    """Schema assertion: the plaintext index has no amount/counterparty/NIF column.

    Per ``sensitive-financial-data-secure-storage-only``: this table is
    plaintext by design, so it must never carry a financial-content column.
    Reflects the live table via SQLAlchemy inspection rather than trusting the
    table declaration's docstring, so a future column addition that widens the
    schema fails this test even if the docstring is not updated.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        engine = profile.repository.engine
        metadata.create_all(engine, tables=[ledger_transaction_index_table])
        columns = {column["name"] for column in sa_inspect(engine).get_columns("ledger_transaction_index")}

    assert columns == _NON_SENSITIVE_COLUMNS


def test_load_for_date_range_returns_exactly_the_in_window_transactions(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The plaintext index selects the correct candidate subset before decrypt."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        inside_q1 = dated_transaction(
            provider_id="row-q1",
            filing_date=date(_PAGE_YEAR - 2, 2, 10),
            amount=Decimal("10.00"),
            description="Q1 expense",
        )
        inside_q1_edge = dated_transaction(
            provider_id="row-q1-edge",
            filing_date=date(_PAGE_YEAR - 2, 3, 31),
            amount=Decimal("20.00"),
            description="Q1 last day",
        )
        outside_q2 = dated_transaction(
            provider_id="row-q2",
            filing_date=date(_PAGE_YEAR - 2, 4, 1),
            amount=Decimal("30.00"),
            description="Q2 expense",
        )
        catalogue = TransactionCatalogue.from_transactions(
            [inside_q1, inside_q1_edge, outside_q2], authority=authority_operation
        )
        repo.save(catalogue, operation=authority_operation)

        filtered = TransactionCatalogueRepository(bucket_id=profile.bucket_id).load_for_date_range(
            date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
        )

    assert set(filtered.transactions) == {inside_q1.transaction_id, inside_q1_edge.transaction_id}
    assert outside_q2.transaction_id not in filtered.transactions
    assert filtered.transactions[inside_q1.transaction_id] == inside_q1
    assert filtered.transactions[inside_q1_edge.transaction_id] == inside_q1_edge


def test_load_for_date_range_matches_full_load_filtered_in_memory(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Aggregation-identity proof: index-backed and full-scan filtering agree.

    Builds a catalogue spanning several windows, then asserts the index-backed
    :meth:`load_for_date_range` result equals a full :meth:`load` filtered in
    memory by the identical predicate every ledger aggregator already applies
    (``start <= filing_date <= end``, mirroring :meth:`~core.Period.contains`).
    This
    is the correctness guarantee the perf optimisation must never break.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        rows = [
            dated_transaction(
                provider_id=f"row-{i}",
                filing_date=date(2022 + (i % 4), (i % 12) + 1, 15),
                amount=Decimal("5.00") * i,
                description=f"txn {i}",
            )
            for i in range(1, 13)
        ]
        repo.save(
            TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
        )

        start, end = date(2023, 1, 1), date(_PAGE_YEAR - 2, 12, 31)
        via_index = TransactionCatalogueRepository(bucket_id=profile.bucket_id).load_for_date_range(
            start, end, operation=authority_operation
        )
        full = every_transaction(
            TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=authority_operation
        )

    expected_ids = {
        transaction_id
        for transaction_id, transaction in full.transactions.items()
        if start <= (transaction.raw.value_date or transaction.raw.booked_date) <= end
    }
    assert set(via_index.transactions) == expected_ids
    assert dict(via_index.transactions) == {tid: full.transactions[tid] for tid in expected_ids}


def test_load_by_ids_matches_exact_full_catalogue_subset_and_omits_missing(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Targeted secure reads preserve full-load row validation and identity."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        rows = [
            dated_transaction(
                provider_id=f"targeted-{index}",
                filing_date=date(_PAGE_YEAR - 2, index + 1, 15),
                amount=Decimal(index + 1),
                description=f"targeted row {index}",
            )
            for index in range(3)
        ]
        repo.save(
            TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
        )

        requested = (rows[2].transaction_id, "f" * 64, rows[0].transaction_id, rows[0].transaction_id)
        targeted = TransactionCatalogueRepository(bucket_id=profile.bucket_id).load_by_ids(
            requested, operation=authority_operation
        )
        full = every_transaction(
            TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=authority_operation
        )

    expected_ids = {rows[0].transaction_id, rows[2].transaction_id}
    assert set(targeted.transactions) == expected_ids
    assert dict(targeted.transactions) == {
        transaction_id: full.transactions[transaction_id] for transaction_id in expected_ids
    }


def test_date_index_is_co_written_atomically_with_save(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The index rows exist immediately after ``save``, with no separate sync call."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        txn = dated_transaction(
            provider_id="row-atomic",
            filing_date=date(_PAGE_YEAR - 2, 5, 20),
            amount=Decimal("15.00"),
            description="expense",
        )
        repo.save(
            TransactionCatalogue.from_transactions([txn], authority=authority_operation), operation=authority_operation
        )

        engine = profile.repository.engine
        with session_scope(engine) as session:
            rows = session.execute(
                select(ledger_transaction_index_table).where(
                    ledger_transaction_index_table.c.bucket_id == profile.bucket_id,
                ),
            ).all()
            stored_provider_key = bytes(
                session.exec_driver_sql("select provider_key from ledger_transaction_index").scalar_one()
            )
        counted = day_counted_rows(profile.repository, profile.bucket_id)

    assert len(rows) == 1
    (row,) = rows
    assert row.transaction_id == txn.transaction_id
    assert row.filing_date == date(_PAGE_YEAR - 2, 5, 20)
    assert counted == 1
    assert b"row-atomic" not in stored_provider_key, "the provider id is stored only as a keyed digest"
    assert len(stored_provider_key) == 32


def test_a_store_holding_rows_without_their_index_has_it_rebuilt_on_first_read(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology proof: rows that arrive without an index are still the ledger.

    A store copied as encrypted objects only (a mirror, a restored archive)
    holds every transaction row and no index. The first read rebuilds the
    index from the decrypted rows and answers exactly as before; nothing is
    reported missing and nothing is read as an empty ledger.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        inside = dated_transaction(
            provider_id="row-fallback-in",
            filing_date=date(_PAGE_YEAR - 2, 2, 1),
            amount=Decimal("9.00"),
            description="in",
        )
        outside = dated_transaction(
            provider_id="row-fallback-out",
            filing_date=date(_PAGE_YEAR - 2, 6, 1),
            amount=Decimal("11.00"),
            description="out",
        )
        repo.save(
            TransactionCatalogue.from_transactions([inside, outside], authority=authority_operation),
            operation=authority_operation,
        )
        indexed_before = all_date_index_rows(repo)

        lose_ledger_index(profile.repository, profile.bucket_id)
        assert all_date_index_rows(repo) == {}, "fixture must actually drop the index for this proof to be meaningful"

        reopened = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        with pytest.raises(ProfileStoreNeedsUpgradeError):
            reopened.load_for_date_range(
                date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
            )
        reopened.adopt_stored_layout(operation=authority_operation)
        via_rebuilt = reopened.load_for_date_range(
            date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
        )
        indexed_after = all_date_index_rows(reopened)
        counted = day_counted_rows(profile.repository, profile.bucket_id)
        found_by_provider_id = reopened.find_by_provider_transaction_id(
            "row-fallback-out", operation=authority_operation
        )

    assert set(via_rebuilt.transactions) == {inside.transaction_id}
    assert via_rebuilt.transactions[inside.transaction_id] == inside
    assert indexed_after == indexed_before
    assert counted == 2
    assert found_by_provider_id == outside


def test_date_index_unchanged_transaction_row_is_not_rewritten(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Re-saving an unchanged catalogue leaves the existing index row's surrogate id intact.

    Mirrors the diff-based sync the encrypted rows already use: an unchanged
    filing date must not trigger a delete+insert cycle, only a genuinely new,
    removed, or date-changed transaction should touch the index.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        txn = dated_transaction(
            provider_id="row-stable",
            filing_date=date(_PAGE_YEAR - 2, 3, 3),
            amount=Decimal("42.00"),
            description="stable",
        )
        catalogue = TransactionCatalogue.from_transactions([txn], authority=authority_operation)
        repo.save(catalogue, operation=authority_operation)

        engine = profile.repository.engine
        with session_scope(engine) as session:
            (first_id,) = session.execute(
                select(ledger_transaction_index_table.c.id).where(
                    ledger_transaction_index_table.c.bucket_id == profile.bucket_id,
                ),
            ).one()

        # Re-save the identical catalogue (no content change).
        repo.save(catalogue, operation=authority_operation)

        with session_scope(engine) as session:
            (second_id,) = session.execute(
                select(ledger_transaction_index_table.c.id).where(
                    ledger_transaction_index_table.c.bucket_id == profile.bucket_id,
                ),
            ).one()

    assert first_id == second_id


def test_date_index_updates_when_filing_date_changes(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Changing a transaction's filing date updates its index row, not a stale duplicate."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        original_txn = dated_transaction(
            provider_id="row-moved",
            filing_date=date(_PAGE_YEAR - 2, 1, 5),
            amount=Decimal("60.00"),
            description="moved",
        )
        repo.save(
            TransactionCatalogue.from_transactions([original_txn], authority=authority_operation),
            operation=authority_operation,
        )

        moved_raw = original_txn.raw.model_copy(
            update={"booked_date": date(_PAGE_YEAR - 2, 8, 20), "value_date": date(_PAGE_YEAR - 2, 8, 20)}
        )
        moved_payload = original_txn.model_dump(mode="python")
        moved_payload["raw"] = moved_raw
        moved_payload.pop("transaction_id")
        moved_txn = Transaction.model_validate(moved_payload)
        repo.save(
            TransactionCatalogue.from_transactions([moved_txn], authority=authority_operation),
            operation=authority_operation,
        )

        engine = profile.repository.engine
        with session_scope(engine) as session:
            index_rows = session.execute(
                select(
                    ledger_transaction_index_table.c.transaction_id, ledger_transaction_index_table.c.filing_date
                ).where(
                    ledger_transaction_index_table.c.bucket_id == profile.bucket_id,
                ),
            ).all()

    assert len(index_rows) == 1
    (transaction_id, filing_date) = index_rows[0]
    assert transaction_id == moved_txn.transaction_id
    assert filing_date == date(_PAGE_YEAR - 2, 8, 20)


def test_partition_by_date_range_splits_in_window_and_out_of_window(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The completeness-gated partition returns exactly the right in/out-of-window split.

    In-window rows are real, decrypted :class:`Transaction` records;
    out-of-window rows are plaintext index projections (id + filing date only)
    reconstructed from the index without decryption.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        inside_q1 = dated_transaction(
            provider_id="row-q1",
            filing_date=date(_PAGE_YEAR - 2, 2, 10),
            amount=Decimal("10.00"),
            description="Q1 expense",
        )
        outside_q2 = dated_transaction(
            provider_id="row-q2",
            filing_date=date(_PAGE_YEAR - 2, 4, 1),
            amount=Decimal("30.00"),
            description="Q2 expense",
        )
        repo.save(
            TransactionCatalogue.from_transactions([inside_q1, outside_q2], authority=authority_operation),
            operation=authority_operation,
        )

        partition = TransactionCatalogueRepository(bucket_id=profile.bucket_id).partition_by_date_range(
            date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
        )

    assert partition.index_complete is True
    assert set(partition.in_window.transactions) == {inside_q1.transaction_id}
    assert partition.in_window.transactions[inside_q1.transaction_id] == inside_q1
    assert len(partition.out_of_window) == 1
    out_of_window_projection = partition.out_of_window[0]
    assert out_of_window_projection.transaction_id == outside_q2.transaction_id
    assert out_of_window_projection.filing_date == date(_PAGE_YEAR - 2, 4, 1)
    assert partition.out_of_window_summary is not None
    assert partition.out_of_window_summary.count == 1
    assert partition.out_of_window_summary.min_filing_date == date(_PAGE_YEAR - 2, 4, 1)
    assert partition.out_of_window_summary.max_filing_date == date(_PAGE_YEAR - 2, 4, 1)


def test_partition_by_date_range_uses_one_targeted_secure_object_batch(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """The complete-index partition uses one batch read for in-window secure rows."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        inside_jan = dated_transaction(
            provider_id="row-batch-jan",
            filing_date=date(_PAGE_YEAR - 2, 1, 10),
            amount=Decimal("10.00"),
            description="batch jan",
        )
        inside_mar = dated_transaction(
            provider_id="row-batch-mar",
            filing_date=date(_PAGE_YEAR - 2, 3, 31),
            amount=Decimal("20.00"),
            description="batch mar",
        )
        outside_apr = dated_transaction(
            provider_id="row-batch-apr",
            filing_date=date(_PAGE_YEAR - 2, 4, 1),
            amount=Decimal("30.00"),
            description="batch apr",
        )
        outside_dec = dated_transaction(
            provider_id="row-batch-dec",
            filing_date=date(_PAGE_YEAR - 2, 12, 20),
            amount=Decimal("40.00"),
            description="batch dec",
        )
        repo.save(
            TransactionCatalogue.from_transactions(
                [inside_jan, inside_mar, outside_apr, outside_dec], authority=authority_operation
            ),
            operation=authority_operation,
        )

        statements: list[str] = []

        def collect_statement(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            statements.append(_normalise_sql(statement))

        engine = profile.repository.engine
        event.listen(engine, "before_cursor_execute", collect_statement)
        try:
            partition = TransactionCatalogueRepository(bucket_id=profile.bucket_id).partition_by_date_range(
                date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
            )
        finally:
            event.remove(engine, "before_cursor_execute", collect_statement)

    expected_in_window = {inside_jan.transaction_id, inside_mar.transaction_id}
    expected_out_of_window = {outside_apr.transaction_id, outside_dec.transaction_id}
    assert partition.index_complete is True
    assert set(partition.in_window.transactions) == expected_in_window
    assert partition.in_window.transactions[inside_jan.transaction_id] == inside_jan
    assert partition.in_window.transactions[inside_mar.transaction_id] == inside_mar
    assert {row.transaction_id for row in partition.out_of_window} == expected_out_of_window
    assert {row.filing_date for row in partition.out_of_window} == {
        date(_PAGE_YEAR - 2, 4, 1),
        date(_PAGE_YEAR - 2, 12, 20),
    }
    assert partition.out_of_window_summary is not None
    assert partition.out_of_window_summary.count == 2
    assert partition.out_of_window_summary.min_filing_date == date(_PAGE_YEAR - 2, 4, 1)
    assert partition.out_of_window_summary.max_filing_date == date(_PAGE_YEAR - 2, 12, 20)

    secure_object_selects = [
        statement for statement in statements if "from secure_objects" in statement and statement.startswith("select")
    ]
    batch_selects = [statement for statement in secure_object_selects if "object_key in" in statement]
    point_key_selects = [statement for statement in secure_object_selects if "object_key =" in statement]

    assert len(batch_selects) == 1, "schema cutover and payload integrity must share one addressed snapshot"
    assert point_key_selects == [], "membership is the index: no membership object is read"
    assert not any(
        "from secure_objects" in statement and "object_key in" not in statement and "object_key =" not in statement
        for statement in secure_object_selects
    ), "targeted partition reads must never scan the secure-object namespace"


def test_partition_by_date_range_matches_full_load_filtered_in_memory(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Aggregation-identity proof: the partition's two halves cover every row exactly once."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        rows = [
            dated_transaction(
                provider_id=f"row-{i}",
                filing_date=date(2022 + (i % 4), (i % 12) + 1, 15),
                amount=Decimal("5.00") * i,
                description=f"txn {i}",
            )
            for i in range(1, 13)
        ]
        repo.save(
            TransactionCatalogue.from_transactions(rows, authority=authority_operation), operation=authority_operation
        )

        start, end = date(2023, 1, 1), date(_PAGE_YEAR - 2, 12, 31)
        partition = TransactionCatalogueRepository(bucket_id=profile.bucket_id).partition_by_date_range(
            start, end, operation=authority_operation
        )
        full = every_transaction(
            TransactionCatalogueRepository(bucket_id=profile.bucket_id), operation=authority_operation
        )

    expected_in_window = {
        transaction_id
        for transaction_id, transaction in full.transactions.items()
        if start <= (transaction.raw.value_date or transaction.raw.booked_date) <= end
    }
    expected_out_of_window = set(full.transactions) - expected_in_window

    assert set(partition.in_window.transactions) == expected_in_window
    assert {projection.transaction_id for projection in partition.out_of_window} == expected_out_of_window
    out_of_window_dates = tuple(projection.filing_date for projection in partition.out_of_window)
    assert partition.out_of_window_summary is not None
    assert partition.out_of_window_summary.count == len(expected_out_of_window)
    assert partition.out_of_window_summary.min_filing_date == min(out_of_window_dates)
    assert partition.out_of_window_summary.max_filing_date == max(out_of_window_dates)
    # Every out-of-window projection's filing date matches the real decrypted date.
    for out_of_window_projection in partition.out_of_window:
        real_transaction = full.transactions[out_of_window_projection.transaction_id]
        real_filing_date = real_transaction.raw.value_date or real_transaction.raw.booked_date
        assert out_of_window_projection.filing_date == real_filing_date


def test_a_failed_index_write_stores_no_transaction_row(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Anti-staleness proof (mandatory): a row and its index entry are stored together or not at all.

    The index is the ledger's membership, so a row committed without its index
    entry would be a transaction no read ever returns. The index write is
    failed at the cursor, inside the transaction that has already written the
    encrypted rows, and the store must then hold neither.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        kept = dated_transaction(
            provider_id="row-kept", filing_date=date(_PAGE_YEAR - 2, 2, 1), amount=Decimal("9.00"), description="kept"
        )
        refused = dated_transaction(
            provider_id="row-refused",
            filing_date=date(_PAGE_YEAR - 2, 6, 1),
            amount=Decimal("11.00"),
            description="refused",
        )
        repo.save(
            TransactionCatalogue.from_transactions([kept], authority=authority_operation), operation=authority_operation
        )
        engine = profile.repository.engine
        row_writes: list[str] = []

        def fail_index_write(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            if statement.startswith("INSERT INTO secure_objects"):
                row_writes.append(statement)
            if statement.startswith("INSERT INTO ledger_transaction_index"):
                raise RuntimeError("injected index write failure")

        event.listen(engine, "before_cursor_execute", fail_index_write)
        try:
            with pytest.raises(RuntimeError, match="injected index write failure"):
                repo.insert_with_secure_object_writes((refused,), (), operation=authority_operation)
        finally:
            event.remove(engine, "before_cursor_execute", fail_index_write)

        reopened = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        stored = every_transaction(reopened, operation=authority_operation)
        with session_scope(engine) as session:
            stored_rows = session.execute(
                select(func.count())
                .select_from(secure_objects_table)
                .where(secure_objects_table.c.namespace == TRANSACTION_CATALOGUE_NAMESPACE.namespace)
            ).scalar_one()
        partition = reopened.partition_by_date_range(
            date(_PAGE_YEAR - 2, 1, 1), date(_PAGE_YEAR - 2, 3, 31), operation=authority_operation
        )

    assert row_writes, "the encrypted row was written before the index write failed, or this proves nothing"
    assert set(stored.transactions) == {kept.transaction_id}
    assert stored_rows == 1
    assert set(partition.in_window.transactions) == {kept.transaction_id}
    assert partition.out_of_window == ()


def test_date_index_removes_row_for_deleted_transaction(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Removing a transaction from the catalogue removes its index row too."""

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        keep = dated_transaction(
            provider_id="row-keep", filing_date=date(_PAGE_YEAR - 2, 3, 1), amount=Decimal("1.00"), description="keep"
        )
        drop = dated_transaction(
            provider_id="row-drop", filing_date=date(_PAGE_YEAR - 2, 3, 2), amount=Decimal("2.00"), description="drop"
        )
        repo.save(
            TransactionCatalogue.from_transactions([keep, drop], authority=authority_operation),
            operation=authority_operation,
        )
        repo.save(
            TransactionCatalogue.from_transactions([keep], authority=authority_operation), operation=authority_operation
        )

        engine = profile.repository.engine
        with session_scope(engine) as session:
            remaining_ids = (
                session.execute(
                    select(ledger_transaction_index_table.c.transaction_id).where(
                        ledger_transaction_index_table.c.bucket_id == profile.bucket_id,
                    ),
                )
                .scalars()
                .all()
            )

    assert set(remaining_ids) == {keep.transaction_id}


def test_eligible_span_equals_filing_date_for_a_row_without_a_timing_override(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A plain ledger row's indexed span collapses to its filing date.

    Guards the fast path: widening the partition to span overlap must not
    widen the candidate set for the overwhelming majority of rows, which
    carry no tax-timing override.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        plain = dated_transaction(
            provider_id="row-plain",
            filing_date=date(2026, 4, 15),
            amount=Decimal("100.00"),
            description="plain expense",
        )
        repo.save(
            TransactionCatalogue.from_transactions([plain], authority=authority_operation),
            operation=authority_operation,
        )

        engine = profile.repository.engine
        with session_scope(engine) as session:
            row = session.execute(
                select(
                    ledger_transaction_index_table.c.filing_date,
                    ledger_transaction_index_table.c.eligible_from,
                    ledger_transaction_index_table.c.eligible_to,
                ).where(ledger_transaction_index_table.c.bucket_id == profile.bucket_id),
            ).one()

    filing_date, eligible_from, eligible_to = row
    assert filing_date == date(2026, 4, 15)
    assert eligible_from == date(2026, 4, 15)
    assert eligible_to == date(2026, 4, 15)


def test_partition_keeps_a_cash_accounting_row_whose_devengo_precedes_its_filing_date(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A Q2-booked criterio-de-caja row with a Q1 devengo stays a Q1 candidate.

    Under LIVA art. 163 *decies* the art. 75 devengo date is independent of
    the ledger filing date, so partitioning on the filing date alone reports
    the row out-of-window undecrypted and silently drops its Q1 cuota
    devengada. The partition must select on the eligible-date span instead.
    Asserts BOTH an index written with the row and one rebuilt from the
    stored rows, because the rebuild derives the span a second time.
    """

    q1_start, q1_end = date(2026, 1, 1), date(2026, 3, 31)

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        cash_sale = _cash_accounting_transaction(
            provider_id="row-cash",
            filing_date=date(2026, 4, 15),
            operation_date=date(2026, 3, 20),
            payment_date=date(2026, 4, 15),
        )
        repo.save(
            TransactionCatalogue.from_transactions([cash_sale], authority=authority_operation),
            operation=authority_operation,
        )

        indexed = TransactionCatalogueRepository(bucket_id=profile.bucket_id).partition_by_date_range(
            q1_start, q1_end, operation=authority_operation
        )

        lose_ledger_index(profile.repository, profile.bucket_id)
        reopened = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        reopened.adopt_stored_layout(operation=authority_operation)
        rebuilt = reopened.partition_by_date_range(q1_start, q1_end, operation=authority_operation)

    assert indexed.index_complete is True
    assert set(indexed.in_window.transactions) == {cash_sale.transaction_id}
    assert indexed.out_of_window == ()

    assert set(rebuilt.in_window.transactions) == {cash_sale.transaction_id}
    assert rebuilt.out_of_window == ()


def test_partition_excludes_a_cash_accounting_row_with_no_date_in_the_window(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Anti-tautology: the widened span still excludes a genuinely absent row.

    Proves the cash-accounting selection above is not simply "always
    in-window": a criterio-de-caja row whose devengo, collection, and
    statutory fallback dates all fall after the window is still reported
    out-of-window without decryption.
    """

    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        cash_sale = _cash_accounting_transaction(
            provider_id="row-cash-late",
            filing_date=date(2026, 4, 15),
            operation_date=date(2026, 3, 20),
            payment_date=date(2026, 4, 15),
        )
        repo.save(
            TransactionCatalogue.from_transactions([cash_sale], authority=authority_operation),
            operation=authority_operation,
        )

        partition = TransactionCatalogueRepository(bucket_id=profile.bucket_id).partition_by_date_range(
            date(2025, 1, 1), date(2025, 12, 31), operation=authority_operation
        )

    assert partition.index_complete is True
    assert partition.in_window.transactions == {}
    assert {projection.transaction_id for projection in partition.out_of_window} == {cash_sale.transaction_id}
