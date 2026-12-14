"""The persisted counterparty country must stay required, and why.

The ledger transaction's ``counterparty_country`` is optional, so absence is a
real value elsewhere in the tree. It must not become a real value HERE, because
every consumer that branches on this field branches two ways -- domestic versus
not -- and none can express "the question was not asked". An absent country
would take one of those two branches silently.

The payload normaliser is the specific dependency: when the country is not a
string it forwards the tax id WITHOUT validating it, because it has no country
to validate against. That is safe only while the model then refuses the record
outright. These tests pin both halves together, since the first is harmless
only because of the second.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.invoices.enums import resolve_iva_rate_token

from ....core.identity.documents import IdentityError
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...iva.schema import InvoiceKind
from ..enums import PaymentStatus
from ..errors import InvoiceValidationError
from ..models import InvoiceLine, load_invoice
from ..normalization import normalise_invoice_counterparty

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().horizon


@pytest.fixture
def operation() -> Iterator[GovernedFactSource]:
    """Validate invoices under the generation-pinned authority production uses."""
    with bundled_indexed_authority().operation() as active:
        yield active


def _valid_payload(authority: GovernedFactSource) -> dict[str, object]:
    """A payload the model accepts, so a refusal below can only be the country."""
    line = InvoiceLine.model_validate(
        {
            "description": "Servicios",
            "quantity": Decimal("1"),
            "unit_price": Decimal("100.00"),
            "subtotal": Decimal("100.00"),
            "iva_rate": resolve_iva_rate_token("RATE_21", date.today(), authority=authority),
            "iva_amount": Decimal("21.00"),
        },
    )
    return {
        "kind": InvoiceKind.RECEIVED,
        "invoice_number": "COUNTRY-REQUIRED-001",
        "issued_at": date(_YEAR, 5, 1),
        "counterparty_name": "Papeleria Sol SL",
        "counterparty_tax_id": "B00010157",
        "counterparty_country": "ES",
        "base_total": Decimal("100.00"),
        "iva_total": Decimal("21.00"),
        "grand_total": Decimal("121.00"),
        "currency": "EUR",
        "lines": [line],
        "payment_status": PaymentStatus.PENDING,
    }


def test_the_unmodified_payload_validates(operation: GovernedFactSource) -> None:
    """Anti-tautology control: without it the refusals below prove nothing."""
    assert load_invoice(_valid_payload(authority=operation), authority=operation).counterparty_country == "ES"


def test_an_absent_counterparty_country_is_refused_on_that_field(operation: GovernedFactSource) -> None:
    """Absence must refuse, and refuse for the country rather than incidentally."""
    payload = _valid_payload(authority=operation)
    payload["counterparty_country"] = None

    with pytest.raises(ValidationError) as caught:
        load_invoice(payload, authority=operation)

    failing_fields = {str(error["loc"][0]) for error in caught.value.errors() if error.get("loc")}
    assert "counterparty_country" in failing_fields, caught.value.errors()


def test_the_normaliser_forwards_an_unvalidated_tax_id_when_no_country_is_stated(operation: GovernedFactSource) -> None:
    """Documents the gap the required field closes, so a later reader sees the coupling.

    This is not a defect today. It becomes one the moment the country is
    allowed to be absent on the persisted record, because the tax id would then
    reach storage having been checked against nothing.
    """
    normalised = normalise_invoice_counterparty(
        {"counterparty_country": None, "counterparty_tax_id": " notavalidnif "},
        authority=operation,
    )

    assert normalised["counterparty_tax_id"] == "NOTAVALIDNIF"

    # And with a country stated, the same input is held to that country's rules.
    with pytest.raises(IdentityError):  # identity errors vary by country, but all derive from IdentityError
        normalise_invoice_counterparty(
            {"counterparty_country": "ES", "counterparty_tax_id": " notavalidnif "},
            authority=operation,
        )


# ── which field, not merely which value ────────────────────────────────────


def test_a_refused_country_names_the_field_it_judged(operation: GovernedFactSource) -> None:
    """The half of the projection row the projection could not deliver.

    The normaliser runs inside a model-level before-mode validator, so pydantic
    has no field location to attach and the error surfaces at ``root`` with the
    exception class and nothing else. The operator-facing projection reports
    that faithfully -- it cannot invent a location the raise site never
    provided. So the fix belongs here, at the one place that still knows which
    field it is judging.
    """
    with pytest.raises(InvoiceValidationError, match="counterparty_country"):
        normalise_invoice_counterparty({"counterparty_country": "ZZ9"}, authority=operation)


def test_a_refused_tax_id_names_the_field_it_judged(operation: GovernedFactSource) -> None:
    """Both identity arms, because they raise from two different hierarchies."""
    with pytest.raises(IdentityError, match="counterparty_tax_id"):
        normalise_invoice_counterparty(
            {"counterparty_country": "ES", "counterparty_tax_id": "BADID"}, authority=operation
        )

    with pytest.raises(InvoiceValidationError, match="counterparty_tax_id"):
        normalise_invoice_counterparty({"counterparty_country": "FR", "counterparty_tax_id": "XX"}, authority=operation)


def test_naming_the_field_keeps_everything_else_the_error_carried(operation: GovernedFactSource) -> None:
    """The annotation must not cost the structure, which rebuilding it did.

    Rebuilding the exception as ``type(error)(text)`` looks equivalent and is
    not: these errors carry attributes their constructor does not take -- a
    locale key among them -- so a rebuilt instance arrives with a better
    message and no translation key. A shipped assertion on that key caught it,
    which is exactly why the assertion exists, and it is pinned again here so
    the next author reaching for a rebuild is stopped at this file rather than
    two packages away.
    """
    with pytest.raises(IdentityError) as caught:
        normalise_invoice_counterparty(
            {"counterparty_country": "ES", "counterparty_tax_id": "BADID"}, authority=operation
        )

    assert "must be exactly 9 characters" in str(caught.value), "the value-level reasoning was lost"
    assert caught.value.translated_message == "errors.identity.tax_id_invalid_length", (
        "the translation key did not survive; the exception was rebuilt rather than annotated"
    )
    assert caught.value.context == {"candidate": "BADID", "length": 5}, "the structured context did not survive either"


def test_a_valid_counterparty_passes_through_unwrapped(operation: GovernedFactSource) -> None:
    """Precision: the wrapper must not touch the path that does not refuse."""
    normalised = normalise_invoice_counterparty(
        {"counterparty_country": "es", "counterparty_tax_id": "b00015016"},
        authority=operation,
    )

    assert normalised["counterparty_country"] == "ES"
    assert normalised["counterparty_tax_id"] == "B00015016"
