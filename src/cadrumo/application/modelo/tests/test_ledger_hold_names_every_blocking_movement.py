"""A calculation held by its ledger names every movement that blocks the period, not only the first.

The refusal is raised by the real readiness check over an in-memory ledger and
read as the error detail a frontend receives, so the count of entries left out
is the detail's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import IvaCategory
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.usage_ratios.model import UsageRatioProfile
from ...aggregation.tests.ledger_source_mesh_support import (
    InMemoryInvoiceCatalogueRepository,
    ledger_source_mesh_invoice,
)
from ...ledger.tests.preflight_test_support import preflight_transaction
from ...operations.error_detail import (
    MAX_OPERATION_ERROR_CONTEXT_ENTRIES,
    OperationErrorDetailV1,
    build_operation_error_detail,
)
from ...tests.ledger_partition_support import CatalogueTransactionRepository
from ..action_errors import ModeloLedgerPreflightBlockedError
from ..calculation_preparation import raise_if_ledger_preflight_blocks_calculation

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEAR = filing_year_envelope().horizon
_PERIOD = Period.from_year_and_code(_YEAR, "1T")
_BUCKET_ID = "30300000-0000-4000-8000-000000000305"
_REVIEW_PREFIX = "review_transaction_"
#: The entries the refusal's own sentence is worded from, with its reason code.
_SENTENCE_KEYS = {"movement_amount", "movement_date", "movement_description", "need", "period", "reason"}


def _work_unit() -> WorkUnit:
    modelo = ModeloCode("303")
    revision_id = str(revision_serving_period("303", _YEAR, "1T").id)
    created_at = datetime(_YEAR, 1, 10, 10, 0, tzinfo=UTC)
    return WorkUnit(
        work_unit_id=derive_work_unit_id(
            bucket_id=_BUCKET_ID, modelo=modelo, filing_year=_YEAR, period=_PERIOD, revision_id=revision_id
        ),
        bucket_id=_BUCKET_ID,
        modelo=modelo,
        filing_year=_YEAR,
        period=_PERIOD,
        revision_id=revision_id,
        name=f"m303-{_YEAR}-1T",
        created_at=created_at,
        updated_at=created_at,
        state=WorkUnitState.BORRADOR,
    )


def _movement(name: str, *, taxable_base: Decimal | None = Decimal("800.00")) -> Transaction:
    """A sale abroad whose box waits on a one-stop-shop fact only the profile can state."""
    return preflight_transaction(
        name,
        direction=TransactionDirection.INCOMING,
        amount=Decimal("800.00"),
        category_id=None,
        taxable_base=taxable_base,
        iva_rate=Decimal("0"),
        iva_amount=Decimal("0"),
        iva_category=IvaCategory("operacion_no_sujeta"),
        counterparty_country="GB",
        booked_date=date(_YEAR, 2, 10),
    )


def _incomplete(name: str) -> Transaction:
    """A categorised purchase with no base: left out and named by the calculation, so it holds nothing."""
    return preflight_transaction(
        name,
        taxable_base=None,
        iva_category=IvaCategory("domestic_general"),
        booked_date=date(_YEAR, 2, 10),
        deduction_stated=True,
    )


def _refusal_detail(
    movements: Sequence[Transaction], operation: PinnedAuthorityOperation, *, invoices: Sequence[Invoice] = ()
) -> OperationErrorDetailV1:
    invoice_reader = InMemoryInvoiceCatalogueRepository()
    invoice_reader.save(
        InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}), operation=operation
    )

    def no_usage_ratios(*, bucket_id: str, operation: PinnedAuthorityOperation) -> UsageRatioProfile:
        del bucket_id, operation
        return UsageRatioProfile()

    with pytest.raises(ModeloLedgerPreflightBlockedError) as refused:
        raise_if_ledger_preflight_blocks_calculation(
            work_unit=_work_unit(),
            revision=published_snapshot("303", filing_year=_YEAR, period="1T").revision,
            transaction_repository=CatalogueTransactionRepository(
                bucket_id=_BUCKET_ID,
                catalogue=TransactionCatalogue.from_transactions(movements, authority=operation),
            ),
            invoice_reader=invoice_reader,
            usage_ratio_profile_loader=no_usage_ratios,
            operation=operation,
            profile_values={"iva.regime": "GENERAL"},
        )
    detail = build_operation_error_detail(refused.value)
    assert detail is not None
    assert detail.error_code == "REFUSED_MODELO_LEDGER_PREFLIGHT_BLOCKED"
    assert detail.message_key == "application.modelo.errors.ledger_preflight_blocked_movement"
    return detail


def _named(detail: OperationErrorDetailV1) -> dict[str, str]:
    return {
        key.removeprefix(_REVIEW_PREFIX): value
        for key, value in detail.context_mapping().items()
        if key.startswith(_REVIEW_PREFIX)
    }


def test_each_blocking_movement_is_named_once_and_an_incomplete_one_is_not(operation: PinnedAuthorityOperation) -> None:
    blocking = [_movement("sale-1"), _movement("sale-2"), _movement("sale-no-base", taxable_base=None)]

    detail = _refusal_detail([*blocking, _incomplete("no-base")], operation)

    named = _named(detail)
    assert set(named) == {movement.transaction_id for movement in blocking}
    assert detail.context_entries_omitted == 0
    for movement in blocking:
        assert movement.raw.description in named[movement.transaction_id]


def test_movements_past_the_detail_cap_are_counted_and_the_sentence_is_kept(
    operation: PinnedAuthorityOperation,
) -> None:
    blocking = [_movement(f"sale-{index}") for index in range(MAX_OPERATION_ERROR_CONTEXT_ENTRIES + 5)]

    detail = _refusal_detail(blocking, operation)

    named = _named(detail)
    assert len(detail.context) == MAX_OPERATION_ERROR_CONTEXT_ENTRIES
    assert set(detail.context_mapping()) >= _SENTENCE_KEYS
    assert len(named) == MAX_OPERATION_ERROR_CONTEXT_ENTRIES - len(_SENTENCE_KEYS)
    assert detail.context_entries_omitted == len(blocking) - len(named)
    descriptions = {movement.transaction_id: movement.raw.description for movement in blocking}
    assert all(descriptions[transaction_id] in words for transaction_id, words in named.items())
    assert detail.context_mapping()["movement_description"] in (detail.refusal_words or "")


def test_an_invoice_put_right_on_its_own_record_is_named_beside_the_movements(
    operation: PinnedAuthorityOperation,
) -> None:
    movement = _movement("sale")
    invoice = ledger_source_mesh_invoice("e" * 64, bucket_id=_BUCKET_ID).model_copy(
        update={"issued_at": date(_YEAR, 2, 12), "iva_category": None, "linked_transaction_ids": ()}
    )

    detail = _refusal_detail([movement], operation, invoices=[invoice])

    assert set(_named(detail)) == {movement.transaction_id}
    assert invoice.invoice_number in detail.context_mapping()[f"review_invoice_{invoice.invoice_id}"]
    assert detail.context_entries_omitted == 0
