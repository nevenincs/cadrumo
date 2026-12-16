"""A pending movement dated before the supported filing years still reads its public-payee offer.

Listing "All periods" asks every pending movement for the offer its payee
names. A movement older than the support floor is read as a backward
projection, the way its own validation reads it, so the list shows it instead
of refusing the whole read. The years come from the registry's own envelope.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.errors import RegistryValidationError
from ....domain.categories.public_payee import DatedPublicPayees, recognised_public_payee
from ....domain.transactions.dates import transaction_operation_date
from ....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....domain.transactions.models import Transaction
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..public_payee_classification import public_payee_classification

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PAYEE = "Tesoreria General de la Seguridad Social"


def _pending(on: date) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=f"payee-{on.isoformat()}",
                booked_date=on,
                value_date=on,
                amount=Decimal("294.00"),
                currency="EUR",
                counterparty=_PAYEE,
                description="cuota",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="d" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.CSV,
                    ingested_at=datetime(on.year, on.month, on.day, 9, 0, tzinfo=UTC),
                    provider_name="payee check provider",
                ),
                raw_fields={"Concepto": "cuota"},
            ),
            "direction": TransactionDirection.OUTGOING,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": "ES",
            "group_label": None,
        },
    )


def test_a_movement_below_the_floor_reads_its_offer_without_refusing(operation: PinnedAuthorityOperation) -> None:
    envelope = operation.supported_filing_years()
    below = _pending(date(envelope.floor - 1, 6, 30))

    # The domain read alone refuses a date below the floor; the offer reads it
    # as the backward projection.
    with pytest.raises(RegistryValidationError):
        recognised_public_payee(
            _PAYEE,
            below.direction,
            effective_date=transaction_operation_date(below),
            payees=DatedPublicPayees(operation),
        )
    public_payee_classification(below, payees=DatedPublicPayees(operation))


def test_a_supported_year_still_offers_the_payee(operation: PinnedAuthorityOperation) -> None:
    offer = public_payee_classification(
        _pending(date(operation.supported_filing_years().horizon, 6, 30)), payees=DatedPublicPayees(operation)
    )

    assert offer is not None
    assert offer.offered in BusinessClassification
