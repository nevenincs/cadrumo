"""A refused invoice record names the field, and in a catalogue the invoice, in its error context.

A failed operation serves the context of its error and not its message, so the
context is the only place an operator can learn which record to correct.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from functools import partial
from typing import Final

import pytest

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ...iva.schema import IvaCategory
from ..catalogue import InvoiceCatalogue, refusal_naming_invoice
from ..errors import InvoiceValidationError
from ..models import load_invoice_json
from ..payload_normalisation import normalise_invoice_enum_fields, normalise_invoice_enum_fields_structural
from .invoice_catalogue_seed import SeedCase, seed_payload

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_ISSUED_AT: Final = date(_HORIZON - 1, 7, 7)


def test_a_structural_enum_refusal_names_its_field() -> None:
    with pytest.raises(InvoiceValidationError) as refused:
        normalise_invoice_enum_fields_structural({"payment_status": "not-a-status"})

    assert refused.value.context == {"field": "payment_status"}
    assert refused.value.__cause__ is not None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("iva_category", "not_a_category"),
        ("legal_mentions", ("not_a_mention",)),
        ("travel_agency_mediation", "not_a_mediation"),
    ],
)
def test_a_registry_refusal_names_its_field(field: str, value: object, operation: GovernedFactSource) -> None:
    with pytest.raises(InvoiceValidationError) as refused:
        normalise_invoice_enum_fields({field: value, "issued_at": _ISSUED_AT}, authority=operation)

    assert refused.value.context == {"field": field}
    assert refused.value.__cause__ is not None


@pytest.mark.parametrize("write_admission", [False, True], ids=["read", "write"])
def test_a_catalogue_refusal_names_the_one_invoice_that_failed(
    write_admission: bool, operation: GovernedFactSource
) -> None:
    fine, other = (
        load_invoice_json(json.dumps(seed_payload(SeedCase(index, _ISSUED_AT, ("RATE_21",)))), authority=operation)
        for index in (1, 2)
    )
    failing = other.model_copy(update={"iva_category": IvaCategory("not_a_category")})
    catalogue = InvoiceCatalogue(invoices={fine.invoice_id: fine, failing.invoice_id: failing})
    validate: Callable[[], object] = partial(
        catalogue.validate_governed_facts, operation, write_admission=write_admission
    )

    with pytest.raises(InvoiceValidationError) as refused:
        validate()

    assert refused.value.context == {"invoice_id": failing.invoice_id, "field": "iva_category"}
    assert isinstance(refused.value.__cause__, InvoiceValidationError)
    assert str(refused.value) == str(refused.value.__cause__)


def test_a_refusal_met_inside_an_invoice_names_the_invoice_and_where_it_was_met() -> None:
    stated = InvoiceValidationError("a line refusal", context={"field": "iva_rate"})
    unlocated = InvoiceValidationError("a line refusal")

    assert refusal_naming_invoice("inv-1", stated, field="lines[2]").context == {
        "invoice_id": "inv-1",
        "field": "lines[2].iva_rate",
    }
    assert refusal_naming_invoice("inv-1", unlocated, field="lines[2]").context == {
        "invoice_id": "inv-1",
        "field": "lines[2]",
    }
    assert refusal_naming_invoice("inv-1", stated).context == {"invoice_id": "inv-1", "field": "iva_rate"}


def test_a_named_refusal_named_again_keeps_its_invoice_and_field() -> None:
    inner = refusal_naming_invoice("inv-1", InvoiceValidationError("a line refusal"), field="lines[0]")

    assert refusal_naming_invoice("inv-1", inner).context == {"invoice_id": "inv-1", "field": "lines[0]"}
