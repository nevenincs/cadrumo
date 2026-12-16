"""The add derives an unstated IVA category from a stated Modelo 349 clave; a stated one is kept.

The CLI submits the operator's raw ``--operation-type`` and ``--iva-category``;
the application add resolves the treatment under its pinned authority, so a
surface never reads registry facts to fill the request in.

Real-behaviour: the real add preparation over the pinned authority, for every
year of the registry envelope. No mocks.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from ....core.aggregation import IntracomOperationType
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.authority_lease_support import private_authority_lease
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.rule_findings import InvoiceRuleFindingCode
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ..catalogue_add_contracts import InvoiceAddRequest
from ..catalogue_add_operation import prepare_invoice_add
from .catalogue_creation_fakes import in_memory_catalogue_creation_ports
from .figures_preview_support import PROFILE

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with private_authority_lease() as leased:
        yield leased


def _supply(year: int, **overrides: object) -> InvoiceAddRequest:
    """An intra-community supply stated by its clave alone, as the CLI submits it."""
    values: dict[str, object] = {
        "profile_id": PROFILE,
        "kind": InvoiceKind.ISSUED,
        "counterparty_name": "Synthetic customer",
        "counterparty_tax_id": "DE123456789",
        "counterparty_country": "DE",
        "invoice_number": "SYN-001",
        "issued_at": date(year, 5, 12),
        "taxable_base": {"decimal": "1000.00"},
        "currency": "EUR",
        "operation_type": IntracomOperationType.E,
    }
    values.update(overrides)
    return InvoiceAddRequest.model_validate(values)


def _prepared_category(payload: InvoiceAddRequest, operation: PinnedAuthorityOperation) -> IvaCategory | None:
    _ports, invoice, _advisory = prepare_invoice_add(
        factory=lambda *, bucket_id, operation: in_memory_catalogue_creation_ports(),
        payload=payload,
        profile=str(PROFILE),
        authority_operation=operation,
    )
    return invoice.iva_category


@pytest.mark.parametrize("year", _YEARS)
def test_an_unstated_category_follows_the_stated_clave(year: int, operation: PinnedAuthorityOperation) -> None:
    assert _prepared_category(_supply(year), operation) == IvaCategory("intra_community_supply")


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_category_is_kept_so_a_contradicting_clave_is_refused(
    year: int,
    operation: PinnedAuthorityOperation,
) -> None:
    # Clave E declares an intra-community supply of goods; the stated service
    # category is not replaced by it, so the two treatments contradict (RIVA art. 79).
    payload = _supply(year, iva_category="intra_community_service_supply")

    with pytest.raises(InvoiceValidationError) as refused:
        _prepared_category(payload, operation)

    assert refused.value.context is not None
    assert refused.value.context["rule_finding_code"] == InvoiceRuleFindingCode.M349_CLAVE_CATEGORY_MISMATCH.value


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_category_the_clave_agrees_with_is_kept(year: int, operation: PinnedAuthorityOperation) -> None:
    payload = _supply(year, iva_category="intra_community_supply")

    assert _prepared_category(payload, operation) == IvaCategory("intra_community_supply")


@pytest.mark.parametrize("year", _YEARS)
def test_neither_a_category_nor_a_clave_is_still_refused(year: int, operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(InvoiceValidationError) as refused:
        _prepared_category(_supply(year, operation_type=None), operation)

    assert refused.value.translated_message == "application.invoices.add.errors.iva_category_required"
