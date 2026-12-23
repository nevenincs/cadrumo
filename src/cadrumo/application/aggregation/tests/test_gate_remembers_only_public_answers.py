"""The per-row IVA gate keeps public registry answers on its authority, never a row's private values."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import latest_period_end
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..iva_transaction import iva_transaction_gate_issue

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BASE = Decimal("4817.39")
_COUNTERPARTY = "Contraparte privada 7Q"
_DESCRIPTION = "factura privada 7Q"


def _row(provider_id: str, *, rate: Decimal) -> Transaction:
    booked = latest_period_end()
    iva = (_BASE * rate).quantize(Decimal("0.01"))
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked,
        value_date=booked,
        amount=_BASE + iva,
        currency="EUR",
        counterparty=_COUNTERPARTY,
        description=_DESCRIPTION,
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="c" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime.combine(booked, time(9), tzinfo=UTC),
            provider_name="manual-ledger",
        ),
        raw_fields={"source_kind": "ledger_transaction"},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "taxable_base": _BASE,
            "iva_rate": rate,
            "iva_amount": iva,
            "iva_category": IvaCategory("domestic_general"),
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime.combine(booked, time(10), tzinfo=UTC),
            "classified_by": "manual",
        }
    )


def _leaves(value: object) -> Iterator[object]:
    if isinstance(value, tuple | frozenset):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def test_the_gate_keys_no_answer_on_a_rows_private_values(operation: PinnedAuthorityOperation) -> None:
    rows = (_row("gate-private-1", rate=Decimal("0.21")), _row("gate-private-2", rate=Decimal("0.17")))
    period = Period.from_year_and_code(latest_period_end().year, "4T")
    pinned = PinnedAuthorityOperation(operation.reader, operation.generation)
    shared = PinnedAuthorityOperation(operation.reader, operation.generation)

    verdicts = [iva_transaction_gate_issue(row, resolved_period=period, operation=pinned) for row in rows]

    assert verdicts == [iva_transaction_gate_issue(row, resolved_period=period, operation=shared) for row in rows]
    assert verdicts[0] is None
    assert verdicts[1] is not None, "an undeclared rate must still be refused"
    keys = list(pinned._answers)
    assert keys, "the gate asked the registry nothing it could keep"
    # A declared rate is asked of the public rate schedule as a rate coordinate; amounts never are.
    private = {_BASE, *(row.iva_amount for row in rows), *(row.raw.amount for row in rows)}
    for leaf in (leaf for key in keys for leaf in _leaves(key)):
        assert not isinstance(leaf, Transaction | RawTransaction), leaf
        assert leaf not in private, f"an answer is keyed on a private amount: {leaf!r}"
        if isinstance(leaf, str):
            assert _COUNTERPARTY not in leaf
            assert _DESCRIPTION not in leaf
            assert all(row.transaction_id not in leaf for row in rows)
