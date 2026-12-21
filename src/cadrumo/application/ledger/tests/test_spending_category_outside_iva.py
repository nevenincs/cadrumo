"""A payment whose spending category is outside IVA by nature needs no IVA figures and reaches no 303 box.

A synthetic autónomo pays 250.00 EUR of RETA cuota to the Tesorería General de
la Seguridad Social and classifies it under ``cuotas_autonomos_ss`` without an
IVA category. LIVA art. 4.Uno subjects only "las entregas de bienes y
prestaciones de servicios realizadas [...] por empresarios o profesionales a
título oneroso": a Seguridad Social cuota or a tax is a compulsory levy, not the
consideration for a supply, so no IVA soportado arises and the row owes the
return no base, tipo or cuota. The registry relates the spending category to
``domestic_not_subject`` and the ledger reads that relationship at read time:
nothing is stored on the row.

So the row reads done: the 303 preflight passes, the ledger IVA source asks it
for nothing, and the listed row says why in the person's language. An IVA
category the person states always prevails, and a row stating a non-zero cuota
is read by what it states. A category the registry does not relate, such as a
health insurance premium (exempt under art. 20.Uno.16.º, not outside the tax),
is still asked for its IVA category: nothing is guessed for a row stating none.

Every case runs at every year of the registry's filing envelope.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest

from ....core.external_constants import OutputLanguage
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.iva_category_catalogue import resolve_iva_category_catalogue
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.categories.spending_category import SpendingCategory
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...aggregation.source_mesh import CalculationSourceContext
from ...aggregation.tests.ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)
from ...modelo.action_errors import ModeloLedgerPreflightBlockedError
from ..list_operation import ledger_list_rows
from ..preflight import LedgerPreflightIssueReason, issues_for_transaction
from .preflight_test_support import preflight_transaction
from .test_foreign_reverse_charge_euro_figures import _preflight, _scenario

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_RETA = "cuotas_autonomos_ss"
_OUTSIDE_BY_NATURE = (_RETA, "ibi_local_afecto", "ibi_vivienda_afecto", "tributos_fiscalmente_deducibles")
_CUOTA = Decimal("250.00")
_MISSING_FIGURES = {
    LedgerPreflightIssueReason.MISSING_TAXABLE_BASE,
    LedgerPreflightIssueReason.MISSING_IVA_RATE,
    LedgerPreflightIssueReason.MISSING_IVA_AMOUNT,
}


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _payment(
    year: int,
    category: str,
    *,
    iva_category: str | None = None,
    iva_amount: Decimal | None = None,
) -> Transaction:
    return preflight_transaction(
        f"{category}-{year}",
        amount=_CUOTA,
        booked_date=date(year, 5, 4),
        category_id=SpendingCategory.from_registry(category).value,
        taxable_base=None,
        iva_rate=None,
        iva_amount=iva_amount,
        iva_category=None if iva_category is None else IvaCategory(iva_category),
        purchase_invoice_evidence_id=None,
    )


def _issues(transaction: Transaction, operation: PinnedAuthorityOperation, year: int) -> set[str]:
    return {
        str(issue.reason)
        for issue in issues_for_transaction(
            transaction, period=Period.from_year_and_code(year, "2T"), operation=operation, linked_invoices={}
        )
    }


def _iva_source_reasons(transaction: Transaction, year: int, *, operation: PinnedAuthorityOperation) -> set[str]:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((transaction,), authority=operation), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        resolution = ledger_iva_resolver(
            transaction_repository=repository,
            invoice_repository=empty_invoice_repository(),
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "2T"),
                revision=published_snapshot("303", filing_year=year, period="2T").revision,
                operation=operation,
            ),
        )
    assert not any(value for value in resolution.binding_values.values()), resolution.binding_values
    return {str(diagnostic.reason) for diagnostic in resolution.diagnostics}


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("category", _OUTSIDE_BY_NATURE)
def test_a_payment_outside_iva_by_its_category_owes_no_iva_fact(
    year: int, category: str, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(year, category)

    assert _issues(payment, operation, year) == set()
    assert not any(reason.startswith("missing_") for reason in _iva_source_reasons(payment, year, operation=operation))


# The home's IBI also takes the home-office share from the stored usage ratios,
# which this in-memory scenario does not hold; its IVA reading is checked above.
@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("category", tuple(c for c in _OUTSIDE_BY_NATURE if c != "ibi_vivienda_afecto"))
def test_a_payment_outside_iva_by_its_category_lets_the_303_calculate(
    year: int, category: str, operation: PinnedAuthorityOperation
) -> None:
    _preflight(_scenario(_payment(year, category), operation, year), operation, year)


@pytest.mark.parametrize("year", _YEARS)
def test_the_listed_row_says_why_it_is_outside_iva(year: int, operation: PinnedAuthorityOperation) -> None:
    row = ledger_list_rows((_payment(year, _RETA),), language=OutputLanguage.ES, operation=operation)[0]

    assert row.iva_scope_words_language is OutputLanguage.ES
    assert row.iva_scope_words is not None
    assert row.iva_scope_words.startswith(
        "Fuera del IVA por su categoría: Cuotas de autónomos a la Seguridad Social (RETA)."
    ), row.iva_scope_words
    assert row.transaction.iva_category is None


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_iva_category_prevails_over_the_spending_category(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(year, _RETA, iva_category="domestic_general")

    assert _issues(payment, operation, year) >= _MISSING_FIGURES
    with pytest.raises(ModeloLedgerPreflightBlockedError):
        _preflight(_scenario(payment, operation, year), operation, year)
    assert ledger_list_rows((payment,), language=OutputLanguage.ES, operation=operation)[0].iva_scope_words is None


@pytest.mark.parametrize("year", _YEARS)
def test_a_stated_cuota_is_read_by_what_it_states(year: int, operation: PinnedAuthorityOperation) -> None:
    payment = _payment(year, _RETA, iva_amount=Decimal("52.50"))

    issues = _issues(payment, operation, year)
    assert {LedgerPreflightIssueReason.MISSING_TAXABLE_BASE, LedgerPreflightIssueReason.MISSING_IVA_RATE} <= issues
    assert ledger_list_rows((payment,), language=OutputLanguage.ES, operation=operation)[0].iva_scope_words is None


@pytest.mark.parametrize("year", _YEARS)
def test_an_exempt_spending_category_is_still_asked_for_its_iva_category(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(year, "seguros_salud_autonomo")

    assert _issues(payment, operation, year) == {LedgerPreflightIssueReason.UNCATEGORISED_IVA_MOVEMENT}
    assert ledger_list_rows((payment,), language=OutputLanguage.ES, operation=operation)[0].iva_scope_words is None


@pytest.mark.parametrize("year", _YEARS)
def test_every_related_spending_category_is_registered(year: int, operation: PinnedAuthorityOperation) -> None:
    catalogue = resolve_iva_category_catalogue(effective_date=date(year, 5, 4), authority=operation)

    assert set(catalogue.spending_category_categories) == set(_OUTSIDE_BY_NATURE)
    for category, iva_category in catalogue.spending_category_categories.items():
        assert SpendingCategory.from_registry(category).value == category
        assert iva_category in catalogue.projection("received_outside_iva_scope")
