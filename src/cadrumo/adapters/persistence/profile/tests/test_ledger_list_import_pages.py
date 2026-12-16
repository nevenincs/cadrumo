"""A ledger listing kept by import or import issue, served from keyed routes over real encrypted storage."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.inbound.financial.ledger_import import build_ledger_import_ports
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.ledger_action_create_support import ledger_ports_for_test
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.application.ledger.list_query import (
    LedgerTransactionListPageV1,
    LedgerTransactionListQuery,
    query_ledger_transaction_list,
)
from cadrumo.application.ledger.models import LedgerSourceImportCommand
from cadrumo.application.operations.page_contract import PageSortKey
from cadrumo.application.review.filter import LedgerReviewFilterSpec

from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .ledger_action_persistence_support import BUCKET_ID, import_ledger_source, repositories

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_HEADER = "Date,Payee,Payment reference,Amount (EUR),Currency,Transaction ID\n"
_FIRST = (
    "2026-04-15,Client SL,First A,121.00,EUR,first-001\n"
    "2026-05-02,Vendor SL,First B,-48.40,EUR,first-002\n"
    "2026-06-16,Client SL,First C,242.00,EUR,first-003\n"
)
_SECOND = "2026-05-20,Client SL,Second A,60.50,EUR,second-001\n2026-07-01,Vendor SL,Second B,-12.10,EUR,second-002\n"


def _imported(
    secure_objects: SecureObjectRepository, tmp_path: Path, *, operation: PinnedAuthorityOperation
) -> tuple[TransactionCatalogueRepository, BucketEventHistoryRepository, str, str, str]:
    """Store two statements and the first again, as the profile worker's admitted store would hold them."""
    transaction_repository, event_repository = repositories(secure_objects, bucket_id=BUCKET_ID)
    secure_objects.adopt_row_layout()
    event_repository.adopt_stored_layout()
    transaction_repository.adopt_stored_layout(operation=operation)
    ports = build_ledger_import_ports()
    batches: list[str] = []
    for name, body in (("first.csv", _FIRST), ("second.csv", _SECOND), ("first.csv", _FIRST)):
        statement = tmp_path / name
        statement.write_text(_HEADER + body, encoding="utf-8")
        result = import_ledger_source(
            LedgerSourceImportCommand(
                bucket_id=BUCKET_ID, path=statement, provider="csv", verify=True, source=statement, actor="operator-A"
            ),
            ports=ports,
            transaction_repository=transaction_repository,
            bucket_event_repository=event_repository,
            operation=operation,
        )
        assert result.import_batch_id is not None
        batches.append(result.import_batch_id)
    first, second, again = batches
    return transaction_repository, event_repository, first, second, again


def _page(
    secure_objects: SecureObjectRepository,
    transaction_repository: TransactionCatalogueRepository,
    event_repository: BucketEventHistoryRepository,
    *filters: str,
    limit: int = 50,
    after: PageSortKey | None = None,
    operation: PinnedAuthorityOperation,
) -> LedgerTransactionListPageV1:
    with ledger_ports_for_test(
        bucket_id=BUCKET_ID,
        objects=secure_objects,
        transaction_repository=transaction_repository,
        bucket_event_repository=event_repository,
    ) as ports:
        return query_ledger_transaction_list(
            LedgerTransactionListQuery(spec=LedgerReviewFilterSpec.from_strings(filters), limit=limit, after=after),
            bucket_id=BUCKET_ID,
            ports=ports,
            operation=operation,
        )


def _descriptions(page: LedgerTransactionListPageV1) -> list[str]:
    return [result.transaction.raw.description for result in page.results]


def test_an_import_or_issue_listing_is_paged_in_date_order_without_reading_the_catalogue(
    secure_objects: SecureObjectRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction_repository, event_repository, first, second, again = _imported(
        secure_objects, tmp_path, operation=pinned_operation_for_tests()
    )
    loads: list[str] = []

    def counting_walk(name: str) -> object:
        original = getattr(TransactionCatalogueRepository, name)

        def counting(*args: object, **kwargs: object) -> object:
            loads.append(name)
            return original(*args, **kwargs)

        return counting

    for walked in ("iter_filed_pages", "_load_catalogue"):
        monkeypatch.setattr(TransactionCatalogueRepository, walked, counting_walk(walked))

    whole = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={first}",
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(whole), whole.total, whole.next_after) == (["First A", "First B", "First C"], 3, None)
    other = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={second}",
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(other), other.total) == (["Second A", "Second B"], 2)

    opening = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={first}",
        limit=2,
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(opening), opening.total) == (["First A", "First B"], 3)
    assert opening.next_after is not None
    rest = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={first}",
        limit=2,
        after=opening.next_after,
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(rest), rest.total, rest.next_after) == (["First C"], 3, None)

    # The second reading of the first statement flagged its three rows as duplicates; nothing else was.
    flagged = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        "issue=duplicate",
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(flagged), flagged.total) == (["First A", "First B", "First C"], 3)
    paired = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        "issue=duplicate",
        f"import={again}",
        operation=pinned_operation_for_tests(),
    )
    assert _descriptions(paired) == ["First A", "First B", "First C"]
    assert (
        _page(
            secure_objects,
            transaction_repository,
            event_repository,
            "issue=duplicate",
            f"import={second}",
            operation=pinned_operation_for_tests(),
        ).total
        == 0
    )

    # An import narrowed further by a keyed fact and by a period.
    received = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={first}",
        "direction=incoming",
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(received), received.total) == (["First A", "First C"], 2)
    quarter = _page(
        secure_objects,
        transaction_repository,
        event_repository,
        f"import={second}",
        "period=2T",
        "year=2026",
        operation=pinned_operation_for_tests(),
    )
    assert (_descriptions(quarter), quarter.total) == (["Second A"], 1)
    assert loads == []
