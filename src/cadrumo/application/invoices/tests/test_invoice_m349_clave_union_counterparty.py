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

from datetime import date
from decimal import Decimal

import pytest

from ....core.aggregation import IntracomOperationType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_boundary import authority_context
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.enums import IvaRate, PaymentStatus
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id, validate_invoice
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode
from ....domain.iva.schema import InvoiceKind

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_YEAR = filing_year_envelope().horizon
_ISSUED_AT = date(_YEAR, 3, 10)
_BASE = Decimal("1000.00")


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


def _stored(payload: dict[str, object], operation: PinnedAuthorityOperation) -> Invoice:
    """Hydrate the payload as a stored read does: built under the authority, no write rule asked."""
    return Invoice.model_validate(payload, context=authority_context(operation))


def _admitted(payload: dict[str, object], operation: PinnedAuthorityOperation) -> Invoice:
    """Admit the payload as a write does: the governed write rules run under the authority."""
    return validate_invoice(_stored(payload, operation), authority=operation, write_admission=True)


def _written(
    operation: PinnedAuthorityOperation,
    *,
    country: str,
    tax_id: str | None,
    clave: IntracomOperationType | None,
) -> Invoice:
    return _admitted(_payload(country=country, tax_id=tax_id, clave=clave), operation)


@pytest.mark.parametrize("clave", tuple(IntracomOperationType))
def test_every_clave_is_refused_for_a_third_country_counterparty(
    clave: IntracomOperationType, operation: PinnedAuthorityOperation
) -> None:
    """A British company with a British IVA number is neither identified nor established in the Union."""
    with pytest.raises(InvoiceValidationError) as refusal:
        _written(operation, country="GB", tax_id="GB123456789", clave=clave)

    context = refusal.value.context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE.value
    assert context["fields"] == ("operation_type", "counterparty_tax_id", "counterparty_country")


def test_a_third_country_number_establishes_no_identification_so_the_clave_is_refused_not_assumed(
    operation: PinnedAuthorityOperation,
) -> None:
    """A British number identifies the party in no Member State, and that unknown never admits the clave."""
    stored = _stored(_payload(country="GB", tax_id="GB123456789", clave=None), operation)
    assert stored.counterparty_identification_state is None

    with pytest.raises(InvoiceValidationError, match="clave"):
        _written(operation, country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)


@pytest.mark.parametrize("state", ("fr", "xi"))
def test_an_identification_in_a_member_state_admits_the_clave_whatever_the_address(
    state: str, operation: PinnedAuthorityOperation
) -> None:
    """LIVA art. 25 keys on the identification, so a British address does not refuse an EU-identified acquirer."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = state

    invoice = _admitted(payload, operation)

    assert invoice.counterparty_identification_state == state
    assert invoice.operation_type is IntracomOperationType.E


def test_a_spanish_identification_does_not_place_a_third_country_party_in_the_union(
    operation: PinnedAuthorityOperation,
) -> None:
    """Spain is a Member State, but not another one: a Spanish number cannot make the operation intra-community."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)
    payload["counterparty_identification_state"] = "es"

    with pytest.raises(InvoiceValidationError, match="clave"):
        _admitted(payload, operation)


def test_an_establishment_in_a_member_state_admits_the_clave(operation: PinnedAuthorityOperation) -> None:
    """Positive control: an ordinary German operator stays recordable with its clave."""
    invoice = _written(operation, country="DE", tax_id="DE123456789", clave=IntracomOperationType.S)

    assert invoice.operation_type is IntracomOperationType.S


def test_no_clave_is_never_refused_by_this_rule(operation: PinnedAuthorityOperation) -> None:
    """An export to a third country carries no clave and is not the recapitulativa's concern."""
    assert _written(operation, country="GB", tax_id="GB123456789", clave=None).operation_type is None


def test_a_stored_third_country_record_with_a_clave_still_hydrates(operation: PinnedAuthorityOperation) -> None:
    """A record stored before the rule stays readable so it can be corrected."""
    invoice = _stored(_payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S), operation)

    assert invoice.operation_type is IntracomOperationType.S


@pytest.mark.parametrize("clave", (IntracomOperationType.E, IntracomOperationType.S, IntracomOperationType.A))
def test_a_spanish_counterparty_is_refused_because_the_349_lists_operators_of_another_member_state(
    clave: IntracomOperationType,
    operation: PinnedAuthorityOperation,
) -> None:
    """RIVA art. 79: a Spanish-established party with a Spanish NIF is a domestic operator."""
    with pytest.raises(InvoiceValidationError) as refusal:
        _written(operation, country="ES", tax_id="B00010157", clave=clave)

    context = refusal.value.context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_WITHOUT_ANOTHER_MEMBER_STATE.value


def test_a_spanish_identification_is_refused_even_at_an_address_in_another_member_state(
    operation: PinnedAuthorityOperation,
) -> None:
    """A party purchasing under a Spanish IVA number is not the other-Member-State operator the row names."""
    payload = _payload(country="FR", tax_id="FR40303265045", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = "es"

    with pytest.raises(InvoiceValidationError, match="clave"):
        _admitted(payload, operation)


def test_another_member_states_identification_admits_a_spanish_established_party(
    operation: PinnedAuthorityOperation,
) -> None:
    """LIVA art. 25 keys on identification: a Spanish address with a French number is an intra-community acquirer."""
    payload = _payload(country="ES", tax_id="B00010157", clave=IntracomOperationType.E)
    payload["counterparty_identification_state"] = "fr"

    invoice = _admitted(payload, operation)

    assert invoice.operation_type is IntracomOperationType.E


@pytest.mark.parametrize("clave", (IntracomOperationType.S, IntracomOperationType.ADQUISICION_SERVICIOS))
def test_a_northern_ireland_identification_is_refused_for_a_service_clave(
    clave: IntracomOperationType, operation: PinnedAuthorityOperation
) -> None:
    """Protocolo sobre Irlanda/Irlanda del Norte art. 8 reaches goods only, so ``XI`` reports no service."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=clave)
    payload["counterparty_identification_state"] = "xi"

    with pytest.raises(InvoiceValidationError) as refusal:
        _admitted(payload, operation)

    context = refusal.value.context
    assert context is not None
    assert context["rule_finding_code"] == InvoiceRuleFindingCode.M349_SERVICE_CLAVE_GOODS_ONLY_IDENTIFICATION.value
    assert context["fields"] == ("operation_type", "counterparty_tax_id")


@pytest.mark.parametrize("clave", (IntracomOperationType.E, IntracomOperationType.A, IntracomOperationType.T))
def test_a_northern_ireland_identification_admits_a_goods_clave(
    clave: IntracomOperationType, operation: PinnedAuthorityOperation
) -> None:
    """The protocol keeps goods to and from Northern Ireland intra-community, so the goods claves report them."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=clave)
    payload["counterparty_identification_state"] = "xi"

    assert _admitted(payload, operation).operation_type is clave


def test_another_member_states_identification_admits_a_service_clave(operation: PinnedAuthorityOperation) -> None:
    """Only the goods-only identification is narrowed: a French number still reports a service."""
    payload = _payload(country="GB", tax_id="GB123456789", clave=IntracomOperationType.S)
    payload["counterparty_identification_state"] = "fr"

    assert _admitted(payload, operation).operation_type is IntracomOperationType.S
