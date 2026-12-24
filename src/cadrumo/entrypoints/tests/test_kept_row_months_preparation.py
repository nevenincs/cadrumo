"""The row months a session keeps ahead of the calculations of the declarations it holds."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from threading import Thread

import pytest

from ...adapters.persistence.profile.ledger_month_results import LedgerMonthResultStore
from ...adapters.persistence.profile.tests.kept_row_months_support import month_of, monthly_purchase
from ...adapters.persistence.profile.transactions import TransactionCatalogueRepository
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...application.workbench_capture_memory import WorkbenchCaptureMemoryOwner
from ...core.config import load_settings, override_settings
from ...core.external_constants import OutputLanguage
from ...domain.transactions.models import TransactionCatalogue
from ..workbench_generation_composition import compose_secure_stored_answers_refresh
from .modelo_operator_work_storage import SeededOperatorWork, seeded_operator_work

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_QUARTER_MONTHS = (1, 2, 3)
_LEDGER_MONTHS = (1, 2, 3, 4)


@pytest.fixture
def work(tmp_path: Path) -> Iterator[SeededOperatorWork]:
    """A first-quarter Modelo 303 over a ledger with a purchase in each of the year's first four months."""
    with seeded_operator_work(tmp_path, modelo="303") as seeded:
        unit = seeded.work_unit
        TransactionCatalogueRepository(bucket_id=unit.bucket_id).save(
            TransactionCatalogue.from_transactions(
                [monthly_purchase(unit.filing_year, month) for month in _LEDGER_MONTHS], authority=seeded.operation
            ),
            operation=seeded.operation,
        )
        yield seeded


def _kept(work: SeededOperatorWork) -> dict[str, list[str]]:
    """The months kept of each kind the quarter's calculation reads."""
    unit = work.work_unit
    store = LedgerMonthResultStore(secure_object_repository_for_bucket(unit.bucket_id, load_settings()), unit.bucket_id)
    months = [month_of(unit.filing_year, month) for month in _LEDGER_MONTHS]
    return {
        kind: sorted(store.kept_results(kind, months))
        for kind in (f"iva-rows-{unit.period.code}", "iva-rows-0A", f"preflight-rows-{unit.period.code}")
    }


def _refresh(work: SeededOperatorWork, owner: WorkbenchCaptureMemoryOwner) -> Thread | None:
    bucket_id = work.work_unit.bucket_id
    with override_settings(cadrumo_output_language=OutputLanguage.ES.value):
        return compose_secure_stored_answers_refresh(
            profile_id=bucket_id, operation=work.operation, capture_memory=owner.for_profile(bucket_id)
        )()


def test_the_sign_in_refresh_keeps_the_row_months_the_declaration_calculates_from(work: SeededOperatorWork) -> None:
    year = work.work_unit.filing_year
    assert _kept(work) == {kind: [] for kind in _kept(work)}
    owner = WorkbenchCaptureMemoryOwner()
    try:
        thread = _refresh(work, owner)
        assert thread is not None
        thread.join(timeout=120)
        assert not thread.is_alive()
    finally:
        owner.close()

    quarter = [month_of(year, month) for month in _QUARTER_MONTHS]
    assert _kept(work) == {
        f"iva-rows-{work.work_unit.period.code}": quarter,
        "iva-rows-0A": [month_of(year, month) for month in _LEDGER_MONTHS],
        f"preflight-rows-{work.work_unit.period.code}": quarter,
    }


def test_a_session_that_ends_while_requests_are_served_keeps_no_row_month(work: SeededOperatorWork) -> None:
    owner = WorkbenchCaptureMemoryOwner(deferred=lambda: True)
    try:
        thread = _refresh(work, owner)
        assert thread is not None
    finally:
        owner.close()
    thread.join(timeout=120)

    assert not thread.is_alive()
    assert _kept(work) == {kind: [] for kind in _kept(work)}


def test_a_process_that_only_reads_the_profile_prepares_nothing(work: SeededOperatorWork) -> None:
    owner = WorkbenchCaptureMemoryOwner(refreshes=False)
    try:
        assert _refresh(work, owner) is None
    finally:
        owner.close()

    assert _kept(work) == {kind: [] for kind in _kept(work)}
