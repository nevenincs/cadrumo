"""Real-behaviour sort-stability suite for ``aeat app ledger list`` (D5).

Exercises the ledger-interface-contract D5 sort through the canonical list
query and ``project_ledger_list`` over a real encrypted
``TransactionCatalogueRepository`` (no CLI runner, no mocks). The load-bearing contract under test is: the sort is
stable, an optional missing key always sorts last under both orders, and
equal-key rows fall back to the content-addressed ``transaction_id`` so the
order is fixed across runs.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ....adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from ....application.ledger.list_operation import ledger_list_rows
from ....application.ledger.list_query import (
    LedgerTransactionListQuery,
    query_ledger_transaction_list,
)
from ....application.ledger.models import ManualLedgerTransactionResult
from ....application.review.filter import LedgerReviewFilterSpec
from ....core.ledger_sort import LedgerSortField, LedgerSortOrder
from ....core.output_rendering import render_command_output
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import BucketTransactionRef, Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ...ledger_action_composition import compose_ledger_action_ports
from ..ledger_list import project_ledger_list

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_BOOKED = date(2024, 4, 10)
#: A listing sorted on any axis but the filing date reads one period's rows, so every listing names the booked year.
_PERIOD_SPEC = LedgerReviewFilterSpec.from_strings(["period=0A", f"year={_BOOKED.year}"])


def _transaction(
    *,
    provider_id: str,
    amount: Decimal,
    description: str,
    created_at: datetime,
    value_date: date | None = _BOOKED,
) -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=_BOOKED,
        value_date=value_date,
        amount=amount,
        currency="EUR",
        counterparty="Supplier SL",
        description=description,
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(2024, 4, 14, 9, 30, tzinfo=UTC),
            provider_name="test",
        ),
        raw_fields={"Concepto": description},
    )
    payload: dict[str, object] = {
        "raw": raw,
        "direction": TransactionDirection.OUTGOING,
        "business_classification": BusinessClassification.NOT_YET_PROCESSED,
        "source_jurisdiction": "ES",
        "group_label": None,
    }
    payload["created_at"] = created_at
    payload["modified_at"] = created_at
    return Transaction.model_validate(payload)


def _result(transaction: Transaction) -> ManualLedgerTransactionResult:
    return ManualLedgerTransactionResult(
        ref=BucketTransactionRef(bucket_id="b", transaction_id=transaction.transaction_id),
        transaction=transaction,
    )


def _ordered(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    rows: tuple[ManualLedgerTransactionResult, ...],
    *orders: tuple[LedgerSortField, LedgerSortOrder],
) -> list[tuple[ManualLedgerTransactionResult, ...]]:
    """Store ``rows`` in real encrypted storage and list them once per order through the canonical query."""
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="65853d4f-9e30-443f-9f91-b048ef4d292e") as profile:
        TransactionCatalogueRepository(bucket_id=profile.bucket_id).save(
            TransactionCatalogue.from_transactions([row.transaction for row in rows], authority=operation),
            operation=operation,
        )
        ports = compose_ledger_action_ports(bucket_id=profile.bucket_id, operation=operation)
        return [
            query_ledger_transaction_list(
                LedgerTransactionListQuery(spec=_PERIOD_SPEC, sort_by=sort_by, sort_order=sort_order),
                bucket_id=profile.bucket_id,
                ports=ports,
                operation=operation,
            ).results
            for sort_by, sort_order in orders
        ]


def test_sort_by_equal_key_falls_back_to_transaction_id_ascending(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Rows sharing an equal sort key keep a fixed transaction_id tie-break order.

    Three rows share an identical ``description`` sort key. Under both ascending
    and descending order the primary key is equal for all three, so the
    deterministic final tie-break on the content-addressed ``transaction_id``
    must fix their order — and that tie-break is ALWAYS ascending, independent
    of the primary sort order.
    """
    rows = tuple(
        _result(
            _transaction(
                provider_id=f"row-{n}",
                amount=Decimal("10.00"),
                description="same description",
                created_at=datetime(2024, 1, 1, tzinfo=UTC),
            ),
        )
        for n in range(3)
    )
    ascending_tids = sorted(r.transaction.transaction_id for r in rows)

    asc, desc = _ordered(
        tmp_path,
        authority_operation,
        rows,
        (LedgerSortField.DESCRIPTION, LedgerSortOrder.ASC),
        (LedgerSortField.DESCRIPTION, LedgerSortOrder.DESC),
    )

    # Equal primary key -> identical tie-break order under both directions.
    assert [r.transaction.transaction_id for r in asc] == ascending_tids
    assert [r.transaction.transaction_id for r in desc] == ascending_tids


def test_sort_is_stable_and_orders_distinct_keys(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> None:
    """Distinct keys order correctly and the sort is stable on the chosen axis."""
    high = _result(
        _transaction(
            provider_id="high",
            amount=Decimal("300.00"),
            description="charlie",
            created_at=datetime(2024, 3, 1, tzinfo=UTC),
        ),
    )
    mid = _result(
        _transaction(
            provider_id="mid",
            amount=Decimal("200.00"),
            description="bravo",
            created_at=datetime(2024, 2, 1, tzinfo=UTC),
        ),
    )
    low = _result(
        _transaction(
            provider_id="low",
            amount=Decimal("100.00"),
            description="alpha",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
        ),
    )
    rows = (high, mid, low)

    by_amount_asc, by_amount_desc, by_created_asc = _ordered(
        tmp_path,
        authority_operation,
        rows,
        (LedgerSortField.AMOUNT, LedgerSortOrder.ASC),
        (LedgerSortField.AMOUNT, LedgerSortOrder.DESC),
        (LedgerSortField.CREATED_AT, LedgerSortOrder.ASC),
    )
    assert [r.transaction.raw.amount for r in by_amount_asc] == [
        Decimal("100.00"),
        Decimal("200.00"),
        Decimal("300.00"),
    ]
    assert [r.transaction.raw.amount for r in by_amount_desc] == [
        Decimal("300.00"),
        Decimal("200.00"),
        Decimal("100.00"),
    ]
    assert [r.transaction.created_at for r in by_created_asc] == [
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 2, 1, tzinfo=UTC),
        datetime(2024, 3, 1, tzinfo=UTC),
    ]


def test_optional_sort_key_sorts_last_under_both_orders(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """A row with a missing optional value_date sorts last in both orders."""
    with_key_early = _result(
        _transaction(
            provider_id="early",
            amount=Decimal("10.00"),
            description="x",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            value_date=date(2024, 1, 1),
        ),
    )
    with_key_late = _result(
        _transaction(
            provider_id="late",
            amount=Decimal("10.00"),
            description="x",
            created_at=datetime(2024, 6, 1, tzinfo=UTC),
            value_date=date(2024, 6, 1),
        ),
    )
    missing = _result(
        _transaction(
            provider_id="missing",
            amount=Decimal("10.00"),
            description="x",
            created_at=datetime(2024, 3, 1, tzinfo=UTC),
            value_date=None,
        ),
    )
    rows = (missing, with_key_late, with_key_early)

    asc, desc = _ordered(
        tmp_path,
        authority_operation,
        rows,
        (LedgerSortField.VALUE_DATE, LedgerSortOrder.ASC),
        (LedgerSortField.VALUE_DATE, LedgerSortOrder.DESC),
    )

    # Missing key trails in BOTH orders.
    assert asc[-1].transaction.raw.value_date is None
    assert desc[-1].transaction.raw.value_date is None
    # Present keys order correctly within their block.
    assert [r.transaction.raw.value_date for r in asc[:2]] == [date(2024, 1, 1), date(2024, 6, 1)]
    assert [r.transaction.raw.value_date for r in desc[:2]] == [date(2024, 6, 1), date(2024, 1, 1)]


def test_project_ledger_list_renders_canonical_sort_from_real_encrypted_repository(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """Query real encrypted storage under one authority, then render its canonical page.

    Persists three transactions through the real
    :class:`TransactionCatalogueRepository`, runs the registered list use case's
    canonical query with explicit pinned ledger ports, and feeds its admitted
    rows to the pure CLI renderer. The rendered rows must appear in ascending
    magnitude order.
    """
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="65853d4f-9e30-443f-9f91-b048ef4d292e") as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        txns = [
            _transaction(
                provider_id=f"row-{label}",
                amount=amount,
                description=label,
                created_at=datetime(2024, 1, 1, tzinfo=UTC),
            )
            for label, amount in (("b", Decimal("200.00")), ("c", Decimal("300.00")), ("a", Decimal("100.00")))
        ]
        repo.save(
            TransactionCatalogue.from_transactions(txns, authority=authority_operation), operation=authority_operation
        )

        ports = compose_ledger_action_ports(bucket_id=profile.bucket_id, operation=authority_operation)
        canonical_page = query_ledger_transaction_list(
            LedgerTransactionListQuery(
                spec=_PERIOD_SPEC,
                sort_by=LedgerSortField.AMOUNT,
                sort_order=LedgerSortOrder.ASC,
            ),
            bucket_id=profile.bucket_id,
            ports=ports,
            operation=authority_operation,
        )
        projection = project_ledger_list(
            ledger_list_rows(tuple(item.transaction for item in canonical_page.results), operation=authority_operation),
            bucket_id=profile.bucket_id,
            total=canonical_page.total,
            by_group=False,
            next_cursor=None,
        )

    # D2: projection.rows are typed LedgerListRowPayload objects, not bare dicts.
    # The display projection normalises the magnitude (no forced trailing cents),
    # so the assertion checks the ascending ORDER of the rendered amounts.
    amounts = [row.amount for row in projection.rows]
    assert amounts == ["100", "200", "300"]


def test_project_ledger_list_renders_imported_terminal_controls_inert(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """An imported narrative carrying terminal controls reaches text output inert.

    The description is persisted through the real encrypted repository, read
    back through the canonical list query and rendered through the central
    text renderer. The embedded newline and tab must not forge a row or a
    column, and no ESC, CR, C1 or bidi character may survive.
    """
    hostile = "Cafe\x1b[2J\x1b]52;c;cHduZWQ=\x07\rfake\nforged\trow\u202egnp.exe\x9b31m"
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id="65853d4f-9e30-443f-9f91-b048ef4d292e") as profile:
        repo = TransactionCatalogueRepository(bucket_id=profile.bucket_id)
        repo.save(
            TransactionCatalogue.from_transactions(
                [
                    _transaction(
                        provider_id="hostile",
                        amount=Decimal("10.00"),
                        description=hostile,
                        created_at=datetime(2024, 1, 1, tzinfo=UTC),
                    ),
                ],
                authority=authority_operation,
            ),
            operation=authority_operation,
        )
        ports = compose_ledger_action_ports(bucket_id=profile.bucket_id, operation=authority_operation)
        canonical_page = query_ledger_transaction_list(
            LedgerTransactionListQuery(
                spec=_PERIOD_SPEC,
                sort_by=LedgerSortField.AMOUNT,
                sort_order=LedgerSortOrder.ASC,
            ),
            bucket_id=profile.bucket_id,
            ports=ports,
            operation=authority_operation,
        )
        projection = project_ledger_list(
            ledger_list_rows(tuple(item.transaction for item in canonical_page.results), operation=authority_operation),
            bucket_id=profile.bucket_id,
            total=canonical_page.total,
            by_group=False,
            next_cursor=None,
        )

    rendered = render_command_output(format_name="text", payload=None, lines=projection.lines)
    rendered_lines = rendered.text.split("\n")
    assert len(rendered_lines) == len(projection.lines) == 3
    data_columns = rendered_lines[-1].split("\t")
    assert len(data_columns) == len(rendered_lines[1].split("\t"))
    for control in ("\x1b", "\x07", "\r", "\u202e", "\x9b"):
        assert control not in rendered.text
    assert "Cafe\\u001b[2J" in data_columns[4]
    assert "\\nforged\\trow\\u202egnp.exe" in data_columns[4]
    assert projection.rows[0].description == hostile
