"""Pure classification coverage for counterparty/category routing.

The persistence-backed mismatch and diagnostic scenarios live with the profile
persistence adapter.  This inward test keeps the structural rule that a
category with no reachable declaration casilla cannot be reported as a
counterparty mismatch.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from ....core.aggregation import IntracomOperationType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.ledger_iva_bindings import structurally_unroutable_iva_base_categories
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ...exchange_rate_provider import exchange_rate_provider
from ...invoices.catalogue_creation import build_catalogue_invoice

_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]


def _pinned_operation() -> PinnedAuthorityOperation:
    """The session lease this module scopes every test to."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


_BUCKET_ID = "e5cd70fc-3d46-4768-a775-f9443282596d"
_YEAR = _YEAR
_PERIOD = "1T"
_BASE = Decimal("4500.00")


def test_the_predicate_narrows_to_categories_that_had_a_casilla_to_reach() -> None:
    """A domestic exemption is withheld too, and reporting it would be wrong.

    ``domestic_exempt`` routes nowhere on Modelo 303 whatever its counterparty
    is, so it was never going to reach a casilla and nothing was taken from the
    operator by the counterparty check. Only a category with a base-only
    casilla behind it represents a real loss worth telling them about.
    """
    # A record stored before a Modelo 349 clave needed a counterparty in the Union: it is
    # admitted for a German acquirer and then read back as the Swiss one it was stored as,
    # which a hydrating read still accepts so the record can be corrected.
    with bundled_indexed_authority().operation() as operation:
        admitted = build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Muenchen Handel GmbH",
            counterparty_tax_id="DE123456789",
            counterparty_country="DE",
            invoice_number="FAC-PREDICATE-IC",
            issued_at=date(_YEAR, 2, 14),
            taxable_base=_BASE,
            iva_rate=Decimal("0"),
            currency="EUR",
            iva_category=IvaCategory("intra_community_supply"),
            # Clave E: an ordinary entrega intracomunitaria. Stated because the
            # category alone cannot separate E from the exempt-importation claves.
            operation_type=IntracomOperationType.E,
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )
    contradicted = Invoice.model_validate(
        admitted.model_dump(exclude={"invoice_id"})
        | {
            "counterparty_name": "Zuerich Handel AG",
            "counterparty_tax_id": "CHE116281838",
            "counterparty_country": "CH",
            "counterparty_identification_state": None,
        }
    )
    with bundled_indexed_authority().operation() as operation:
        domestic = build_catalogue_invoice(
            bucket_id=_BUCKET_ID,
            kind=InvoiceKind.ISSUED,
            counterparty_name="Clinica Madrid SL",
            counterparty_tax_id="B00010181",
            counterparty_country="ES",
            invoice_number="FAC-PREDICATE-EXEMPT",
            issued_at=date(_YEAR, 2, 14),
            taxable_base=_BASE,
            iva_rate=Decimal("0"),
            currency="EUR",
            iva_category=IvaCategory("domestic_exempt"),
            rate_provider=exchange_rate_provider(),
            operation=operation,
        )

    revision = published_snapshot("303", filing_year=_YEAR, period=_PERIOD).revision
    unroutable = frozenset(structurally_unroutable_iva_base_categories(revision, authority=_pinned_operation()))
    assert contradicted.iva_category not in unroutable
    assert domestic.iva_category in unroutable
