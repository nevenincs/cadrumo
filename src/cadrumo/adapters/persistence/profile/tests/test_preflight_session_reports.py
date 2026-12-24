"""A session's kept ledger preflight reports, read through a real bucket store and its content epoch."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.profile.usage_ratios import load_usage_ratios
from cadrumo.adapters.persistence.storage.secure_object_namespaces import LEDGER_READINESS_REPORT_NAMESPACE
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger import preflight as preflight_module
from cadrumo.application.ledger.preflight import LedgerPreflightReport, preflight_ledger_tax_readiness
from cadrumo.application.ledger.preflight_memo import (
    HeldLedgerPreflight,
    LedgerPreflightMemoKey,
    LedgerPreflightReports,
)
from cadrumo.core.period import Period, PeriodKind
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from cadrumo.domain.transactions.models import TransactionCatalogue

from .preflight_transaction_support import preflight_transaction

_BUCKET_ID = "24242424-2424-4424-8424-242424242424"
# The quarter the shared preflight row is booked in, and the day after it closes.
_QUARTER = Period.containing(
    preflight_transaction("period-probe", purchase_invoice_evidence_id=None).raw.booked_date, PeriodKind.QUARTERLY
)
_CHECKED_ON = _QUARTER.end_date + timedelta(days=1)

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter]


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET_ID) as profile:
        yield profile.repository


@pytest.fixture
def authority() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _store_epoch(objects: SecureObjectRepository) -> Callable[[], str]:
    """The epoch a session holds its reads under: what reads keep of their own derivations is left out of it."""
    return partial(objects.content_epoch, excluding=frozenset({LEDGER_READINESS_REPORT_NAMESPACE.namespace}))


def _save(objects: SecureObjectRepository, operation: PinnedAuthorityOperation, *row_ids: str) -> None:
    TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects).save(
        TransactionCatalogue.from_transactions(
            tuple(preflight_transaction(row_id) for row_id in row_ids), authority=operation
        ),
        operation=operation,
    )


def _preflight(
    objects: SecureObjectRepository, operation: PinnedAuthorityOperation, held: HeldLedgerPreflight
) -> LedgerPreflightReport:
    return preflight_ledger_tax_readiness(
        bucket_id=_BUCKET_ID,
        period=_QUARTER,
        usage_ratio_profile_loader=load_usage_ratios,
        transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
        invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET_ID, objects=objects),
        operation=operation,
        held=held,
    )


def test_a_preflight_of_an_unchanged_store_is_served_again_and_a_write_reads_it_afresh(
    secure_objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> None:
    _save(secure_objects, authority, "row-one")
    held = HeldLedgerPreflight(reports=LedgerPreflightReports(), store_epoch=_store_epoch(secure_objects))

    first = _preflight(secure_objects, authority, held)
    again = _preflight(secure_objects, authority, held)
    assert first.checked_transaction_count == 1
    assert again is first

    _save(secure_objects, authority, "row-one", "row-two")
    after_write = _preflight(secure_objects, authority, held)
    assert after_write.checked_transaction_count == 2


def test_a_report_kept_yesterday_is_not_served_today(
    secure_objects: SecureObjectRepository, authority: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(secure_objects, authority, "row-one")
    held = HeldLedgerPreflight(reports=LedgerPreflightReports(), store_epoch=_store_epoch(secure_objects))
    monkeypatch.setattr(preflight_module, "today_madrid", lambda: _CHECKED_ON)
    yesterday = _preflight(secure_objects, authority, held)
    monkeypatch.setattr(preflight_module, "today_madrid", lambda: _CHECKED_ON + timedelta(days=1))
    today = _preflight(secure_objects, authority, held)
    assert today is not yesterday
    assert today == yesterday


def test_a_report_built_while_the_store_moved_or_after_the_session_closed_is_not_kept(
    secure_objects: SecureObjectRepository, authority: PinnedAuthorityOperation
) -> None:
    _save(secure_objects, authority, "row-one")
    reports = LedgerPreflightReports()
    store_epoch = _store_epoch(secure_objects)
    epoch = store_epoch()
    key = LedgerPreflightMemoKey(
        bucket_id=_BUCKET_ID,
        period=_QUARTER,
        raw_afectacion_ratio=None,
        logical_generation=authority.generation.logical_generation,
        checked_on=_CHECKED_ON,
        store_epoch=epoch,
    )
    held = HeldLedgerPreflight(reports=reports, store_epoch=store_epoch)
    built: list[LedgerPreflightReport] = []

    def build_while_writing() -> LedgerPreflightReport:
        report = _preflight(secure_objects, authority, HeldLedgerPreflight(LedgerPreflightReports(), lambda: "x"))
        _save(secure_objects, authority, "row-one", "row-two")
        built.append(report)
        return report

    reports.report(key, build_while_writing, store_epoch=held.store_epoch)
    assert store_epoch() != epoch
    second = reports.report(key, build_while_writing, store_epoch=held.store_epoch)
    assert len(built) == 2
    assert second is built[1]

    reports.close()
    closed_key = LedgerPreflightMemoKey(
        bucket_id=key.bucket_id,
        period=key.period,
        raw_afectacion_ratio=None,
        logical_generation=key.logical_generation,
        checked_on=key.checked_on,
        store_epoch=store_epoch(),
    )
    reports.report(closed_key, lambda: built[0], store_epoch=held.store_epoch)
    assert reports.report(closed_key, lambda: built[1], store_epoch=held.store_epoch) is built[1]
