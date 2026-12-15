"""A Modelo 349 clave de operación needs a counterparty the record places in another Member State.

Every clave is a letter of the declaración recapitulativa, which RIVA art. 79
confines to intra-community operations with operators of another Member State,
and each operator row carries the "NIF OPERADOR COMUNITARIO". LIVA art. 25 exempts an entrega intracomunitaria on the
acquirer's identification in another Member State, and art. 69 brings a service
to the 349 through a business recipient established in the Union. So a clave on
an invoice whose counterparty is neither identified by nor established in a
Member State reports to VIES an operation no Member State can match.

The two typed facts are the identification the printed IVA number states and
the country of establishment, both read against fact 0131. An identification in
another Member State answers on its own, and a Spanish one never does; an
address in another Member State answers when no identification is stated. Spain
is never another Member State. Neither fact is guessed from the other.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from ....core.aggregation import IntracomOperationType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.enums import IvaRate, PaymentStatus
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import INVOICE_WRITE_ADMISSION, Invoice, InvoiceLine, derive_invoice_id
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode
from ....domain.iva.schema import InvoiceKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().horizon
_ISSUED_AT = date(_YEAR, 3, 10)
_BASE = Decimal("1000.00")


@pytest.fixture(autouse=True)
def _authority_operation() -> Iterator[PinnedAuthorityOperation]:
    """Validate invoices under the generation-pinned authority production uses."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


def _payload(*, country: str, tax_id: str | None, clave: IntracomOperationType | None) -> dict[str, object]:
    """One synthetic exempt invoice differing only in the counterparty and the clave."""
    kind = InvoiceKind.ISSUED
    return {
        "invoice_id": derive_invoice_id(
            kind=kind,
            invoice_number="F-349-UE",
            issued_at=_ISSUED_AT,
            counterparty_tax_id=tax_id,
            currency="EUR",
            grand_total=_BASE,
        ),
        "kind": kind,
        "invoice_number": "F-349-UE",
        "issued_at": _ISSUED_AT,
        "counterparty_name": "Synthetic Counterparty Ltd",
        "counterparty_tax_id": tax_id,
        "counterparty_country": country,
        "base_total": _BASE,
        "iva_total": Decimal("0"),
        "grand_total": _BASE,
        "currency": "EUR",
        "lines": (
            InvoiceLine(
                description="Operación sintética",
                quantity=Decimal("1"),
                unit_price=_BASE,
                subtotal=_BASE,
                iva_rate=IvaRate.from_registry("EXEMPT"),
                iva_amount=Decimal("0"),
            ),
        ),
        "payment_status": PaymentStatus.PENDING,
        "operation_type": clave,
    }


def _written(*, country: str, tax_id: str | None, clave: IntracomOperationType | None) -> Invoice:
    return Invoice.model_validate(
        _payload(country=country, tax_id=tax_id, clave=clave), context=INVOICE_WRITE_ADMISSION
    )


def _finding(refusal: ValidationError) -> InvoiceValidationError:
    findings = [
        raised.__cause__
        for error in refusal.errors()
        if isinstance(ctx := error.get("ctx"), Mapping) and isinstance(raised := ctx.get("error"), BaseException)
        if isinstance(raised.__cause__, InvoiceValidationError)
    ]
    assert findings, f"the refusal carried no registered invoice rule failure: {refusal}"
    return findings[0]


@pytest.mark.parametrize("clave", tuple(IntracomOperationType))
def test_every_clave_is_refused_for_a_third_country_counterparty(clave: IntracomOperationType) -> None:
    """A British company with a British IVA number is neither identified nor established in the Union."""
    with pytest.raises(ValidationError) as refusal:
        _written(country="GB", tax_id="GB123456789", clave=clave)

    context = _finding(refusal.value).context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE.value
    assert context["fields"] == ("operation_type", "counterparty_tax_id", "counterparty_country")


def test_a_third_country_number_establishes_no_identification_so_the_clave_is_refused_not_assumed() -> None:
    """A British number identifies the party in no Member State, and that unknown never admits the clave."""
    stored = Invoice.model_validate(_payload(country="GB", tax_id="GB123456789", clave=None))
    assert stored.counterparty_identification_state is None

    with pytest.raises(ValidationError, match="clave"):
        _written(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)


@pytest.mark.parametrize("state", ("fr", "xi"))
def test_an_identification_in_a_member_state_admits_the_clave_whatever_the_address(state: str) -> None:
    """LIVA art. 25 keys on the identification, so a British address does not refuse an EU-identified acquirer."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = state

    invoice = Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION)

    assert invoice.counterparty_identification_state == state
    assert invoice.operation_type is IntracomOperationType.E


def test_a_spanish_identification_does_not_place_a_third_country_party_in_the_union() -> None:
    """Spain is a Member State, but not another one: a Spanish number cannot make the operation intra-community."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)
    payload["counterparty_identification_state"] = "es"

    with pytest.raises(ValidationError, match="clave"):
        Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION)


def test_an_establishment_in_a_member_state_admits_the_clave() -> None:
    """Positive control: an ordinary German operator stays recordable with its clave."""
    invoice = _written(country="DE", tax_id="DE123456789", clave=IntracomOperationType.S)

    assert invoice.operation_type is IntracomOperationType.S


def test_no_clave_is_never_refused_by_this_rule() -> None:
    """An export to a third country carries no clave and is not the recapitulativa's concern."""
    assert _written(country="GB", tax_id="GB123456789", clave=None).operation_type is None


def test_a_stored_third_country_record_with_a_clave_still_hydrates() -> None:
    """A record stored before the rule stays readable so it can be corrected."""
    invoice = Invoice.model_validate(_payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S))

    assert invoice.operation_type is IntracomOperationType.S


@pytest.mark.parametrize("clave", (IntracomOperationType.E, IntracomOperationType.S, IntracomOperationType.A))
def test_a_spanish_counterparty_is_refused_because_the_349_lists_operators_of_another_member_state(
    clave: IntracomOperationType,
) -> None:
    """RIVA art. 79: a Spanish-established party with a Spanish NIF is a domestic operator."""
    with pytest.raises(ValidationError) as refusal:
        _written(country="ES", tax_id="B00010157", clave=clave)

    context = _finding(refusal.value).context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE.value


def test_a_spanish_identification_is_refused_even_at_an_address_in_another_member_state() -> None:
    """A party purchasing under a Spanish IVA number is not the other-Member-State operator the row names."""
    payload = _payload(country="FR", tax_id="FR40303265045", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = "es"

    with pytest.raises(ValidationError, match="clave"):
        Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION)


def test_another_member_states_identification_admits_a_spanish_established_party() -> None:
    """LIVA art. 25 keys on identification: a Spanish address with a French number is an intra-community acquirer."""
    payload = _payload(country="ES", tax_id="B00010157", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = "fr"

    invoice = Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION)

    assert invoice.operation_type is IntracomOperationType.E


@pytest.mark.parametrize("clave", (IntracomOperationType.S, IntracomOperationType.ADQUISICION_SERVICIOS))
def test_a_northern_ireland_identification_is_refused_for_a_service_clave(clave: IntracomOperationType) -> None:
    """Protocolo sobre Irlanda/Irlanda del Norte art. 8 reaches goods only, so ``XI`` reports no service."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=clave)
    payload["counterparty_identification_state"] = "xi"

    with pytest.raises(ValidationError) as refusal:
        Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION)

    context = _finding(refusal.value).context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_SERVICE_CLAVE_GOODS_ONLY_IDENTIFICATION.value
    assert context["fields"] == ("operation_type", "counterparty_tax_id")


@pytest.mark.parametrize("clave", (IntracomOperationType.E, IntracomOperationType.A, IntracomOperationType.T))
def test_a_northern_ireland_identification_admits_a_goods_clave(clave: IntracomOperationType) -> None:
    """The protocol keeps goods to and from Northern Ireland intra-community, so the goods claves report them."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=clave)
    payload["counterparty_identification_state"] = "xi"

    assert Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION).operation_type is clave


def test_another_member_states_identification_admits_a_service_clave() -> None:
    """Only the goods-only identification is narrowed: a French number still reports a service."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)
    payload["counterparty_identification_state"] = "fr"

    assert Invoice.model_validate(payload, context=INVOICE_WRITE_ADMISSION).operation_type is IntracomOperationType.S
