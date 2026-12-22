"""A movement stating no IVA treatment is left out of the IVA return and named, never guessed or silently counted.

The IVA treatment of a movement (its category, base, tipo and cuota) decides
whether and where it counts on Modelo 303. A business expense that states none
is not part of the return: the quarter calculates without it, the IVA source
names it with a warning and it reaches no box. Once categorised with its
figures it is counted. A categorised movement missing its base is incomplete:
it is left out too, and named with what it lacks. Neither holds Modelo 100.

Oracle, at every supported year: the real ledger readiness hold, the real IVA
source resolver and the published 303 and 100 revisions of the year. No mocks,
stubs, skips or xfail.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_selected_for
from ....domain.iva.schema import IvaCategory
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.usage_ratios.model import UsageRatioProfile
from ...aggregation.source_mesh import CalculationSourceContext, CalculationSourceResolution
from ...aggregation.tests.ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)
from ...ledger.tests.preflight_test_support import preflight_transaction
from ...tests.ledger_partition_support import CatalogueTransactionRepository
from ..calculation_preparation import raise_if_ledger_preflight_blocks_calculation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_MARKER = "iva_movement_uncategorised"


def _uncategorised(year: int) -> Transaction:
    """A business cloud fee that states no IVA category and no figure."""
    return preflight_transaction(
        "cloud-fee",
        amount=Decimal("0.05"),
        taxable_base=None,
        iva_rate=None,
        iva_amount=None,
        booked_date=date(year, 2, 10),
    )


def _categorised(year: int) -> Transaction:
    """The same movement once given its IVA category and figures."""
    return preflight_transaction(
        "cloud-fee",
        amount=Decimal("121.00"),
        taxable_base=Decimal("100.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("21.00"),
        iva_category=IvaCategory("domestic_general"),
        booked_date=date(year, 2, 10),
        deduction_stated=True,
    )


def _categorised_without_base(year: int) -> Transaction:
    return preflight_transaction(
        "cloud-fee",
        taxable_base=None,
        iva_rate=None,
        iva_amount=None,
        iva_category=IvaCategory("domestic_general"),
        booked_date=date(year, 2, 10),
    )


def _work_unit(modelo: str, year: int, code: str) -> WorkUnit:
    period = Period.from_year_and_code(year, code)
    revision = revision_selected_for(modelo, year, code)
    revision_id = str(revision.id)
    created_at = datetime(year, 1, 10, 10, 0, tzinfo=UTC)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=BUCKET_ID, modelo=ModeloCode(modelo), filing_year=year, period=period, revision_id=revision_id
        ),
        bucket_id=BUCKET_ID,
        modelo=ModeloCode(modelo),
        filing_year=year,
        period=period,
        revision_id=revision_id,
        name=f"m{modelo}-{year}-{code}",
        created_at=created_at,
        updated_at=created_at,
        state=WorkUnitState.BORRADOR,
    )


def _hold(modelo: str, year: int, code: str, row: Transaction, operation: PinnedAuthorityOperation) -> None:
    def no_usage_ratios(*, bucket_id: str, operation: PinnedAuthorityOperation) -> UsageRatioProfile:
        del bucket_id, operation
        return UsageRatioProfile()

    raise_if_ledger_preflight_blocks_calculation(
        work_unit=_work_unit(modelo, year, code),
        revision=revision_selected_for(modelo, year, code),
        transaction_repository=CatalogueTransactionRepository(
            bucket_id=BUCKET_ID,
            catalogue=TransactionCatalogue.from_transactions((row,), authority=operation),
        ),
        invoice_reader=empty_invoice_repository(),
        usage_ratio_profile_loader=no_usage_ratios,
        operation=operation,
        profile_values={"iva.regime": "GENERAL"},
    )


def _resolve(year: int, row: Transaction, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
    return ledger_iva_resolver(
        transaction_repository=repository,
        invoice_repository=empty_invoice_repository(),
        prorrata_register_repository=empty_prorrata_repository(),
    ).resolve(
        CalculationSourceContext(
            bucket_id=BUCKET_ID,
            modelo="303",
            filing_year=year,
            period=Period.from_year_and_code(year, "1T"),
            revision=revision_selected_for("303", year, "1T"),
            operation=operation,
        ),
    )


def _row_markers(resolution: CalculationSourceResolution, row: Transaction) -> set[str]:
    return {
        diagnostic.reason
        for diagnostic in resolution.diagnostics
        if diagnostic.source_ref == f"transaction:{row.transaction_id}"
    }


@pytest.mark.parametrize("year", _YEARS)
def test_an_uncategorised_expense_does_not_hold_the_quarter_and_is_named_without_counting(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    row = _uncategorised(year)

    _hold("303", year, "1T", row, operation)
    resolution = _resolve(year, row, operation)

    assert _row_markers(resolution, row) == {_MARKER}, resolution.diagnostics
    assert row.transaction_id not in resolution.source_transaction_ids
    assert all(value == 0 for value in resolution.binding_values.values()), resolution.binding_values


@pytest.mark.parametrize("year", _YEARS)
def test_the_movement_once_categorised_with_its_figures_is_counted(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    row = _categorised(year)

    _hold("303", year, "1T", row, operation)
    resolution = _resolve(year, row, operation)

    assert _MARKER not in _row_markers(resolution, row)
    assert row.transaction_id in resolution.source_transaction_ids
    assert Decimal("21.00") in resolution.binding_values.values(), resolution.binding_values


@pytest.mark.parametrize("year", _YEARS)
def test_a_categorised_movement_without_its_base_is_left_out_and_named(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    row = _categorised_without_base(year)

    _hold("303", year, "1T", row, operation)
    resolution = _resolve(year, row, operation)

    (named,) = (d for d in resolution.diagnostics if d.source_ref == f"transaction:{row.transaction_id}")
    assert named.reason == "ledger_movement_incomplete"
    assert named.fact is not None
    values = dict(named.fact.values)
    assert values == {
        "row_date": date(year, 2, 10).isoformat(),
        "row_description": row.raw.description,
        # Money out reads as a negative amount.
        "row_amount": "-121.00",
        "row_currency": "EUR",
        "movement_gap": "missing_taxable_base",
    }, values
    assert row.transaction_id not in resolution.source_transaction_ids
    assert all(value == 0 for value in resolution.binding_values.values()), resolution.binding_values


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("incomplete", [_uncategorised, _categorised_without_base])
def test_an_incomplete_expense_does_not_hold_the_renta(
    year: int, incomplete: Callable[[int], Transaction], operation: PinnedAuthorityOperation
) -> None:
    _hold("100", year, "0A", incomplete(year), operation)
