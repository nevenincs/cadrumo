"""The annual IVA summary's box 230, "Adquisiciones interiores exentas", worked by hand from synthetic records.

The Modelo 390 instructions put in the box "el importe de las adquisiciones
interiores de bienes y servicios exentas del Impuesto sobre el Valor Añadido
según lo dispuesto en el artículo 20"; from the 2024 exercise they read
"exentas o a tipo cero". An autónomo pays, in one year:

- 440.00 of premium for a liability insurance, exempt under art. 20.Uno.16.º;
- 120.00 of interest on a business loan, exempt under art. 20.Uno.18.º;
- 300.00 of premium for a car used at 50 % in the activity, exempt likewise.

The box takes 440.00 + 120.00 + 300.00 x 50 % = 710.00. A 50.00 purchase at 0 %
makes it 760.00 where the edition's instructions name purchases "a tipo cero".
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import date
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.categories.spending_category import SpendingCategory
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import IvaRate
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.enums import BusinessClassification, SplitRole, TransactionDirection
from ....domain.transactions.lineage_models import SplitLineage
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...ledger.tests.preflight_test_support import preflight_transaction
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    domestic_iva_invoice,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_BOX = "modelo-390-especificas-adquisiciones-interiores-exentas-base"
_PREMIUM_NOTE = "insurance_premium_declared"
_ANOTHER_CATEGORY_NOTE = "exempt_purchase_under_another_category"
_ZERO_RATE_NOTE = "zero_rate_purchase_without_box"
_NO_BOX_BLOCKER = "unrouted_declarable_quantity"


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _payment(
    name: str,
    base: str,
    *,
    year: int,
    spending: str,
    iva_category: str = "domestic_exempt",
    amount: str | None = None,
    classification: BusinessClassification = BusinessClassification.BUSINESS,
    business_pct: str | None = None,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    invoiced: bool = False,
) -> Transaction:
    return preflight_transaction(
        name,
        direction=direction,
        amount=Decimal(amount or base),
        booked_date=date(year, 5, 4),
        category_id=SpendingCategory.from_registry(spending).value,
        taxable_base=Decimal(base),
        iva_rate=Decimal("0"),
        iva_amount=Decimal("0"),
        iva_category=IvaCategory(iva_category),
        business_classification=classification,
        business_pct=None if business_pct is None else Decimal(business_pct),
        purchase_invoice_evidence_id=f"held-{name}" if invoiced else None,
        deduction_stated=invoiced,
    )


def _worked_example(year: int) -> tuple[Transaction, ...]:
    return (
        _payment("liability", "440.00", year=year, spending="seguros_responsabilidad_civil"),
        _payment("interest", "120.00", year=year, spending="gastos_financieros"),
        _payment(
            "car",
            "300.00",
            year=year,
            spending="vehiculo_seguro",
            classification=BusinessClassification.MIXED,
            business_pct="0.50",
        ),
    )


def _resolve(
    rows: Sequence[Transaction],
    year: int,
    operation: PinnedAuthorityOperation,
    *,
    invoices: Sequence[Invoice] = (),
    declaration: tuple[str, str] = ("390", "0A"),
) -> CalculationSourceResolution:
    modelo, code = declaration
    ledger = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    ledger.save(TransactionCatalogue.from_transactions(tuple(rows), authority=operation), operation=operation)
    invoice_repository = empty_invoice_repository()
    if invoices:
        invoice_repository.save(
            InvoiceCatalogue(invoices={item.invoice_id: item for item in invoices}), operation=operation
        )
    return ledger_iva_resolver(
        transaction_repository=ledger,
        invoice_repository=invoice_repository,
        prorrata_register_repository=empty_prorrata_repository(),
    ).resolve(
        CalculationSourceContext(
            bucket_id=BUCKET_ID,
            modelo=modelo,
            filing_year=year,
            period=Period.from_year_and_code(year, code),
            revision=published_snapshot(modelo, filing_year=year, period=code).revision,
            operation=operation,
        ),
    )


def _box(resolution: CalculationSourceResolution) -> Decimal:
    return next(value for key, value in resolution.binding_values.items() if str(key) == _BOX)


def _noted(resolution: CalculationSourceResolution, reason: str) -> set[str]:
    return {str(item.source_ref) for item in resolution.diagnostics if item.reason == reason}


def _instructions_name_zero_rate_purchases(year: int) -> bool:
    """Whether the official wording the edition quotes for the box covers purchases "a tipo cero"."""
    binding = next(
        item
        for item in published_snapshot("390", filing_year=year, period="0A").revision.bindings
        if str(item.id) == _BOX
    )
    return any("a tipo cero" in text for citation in binding.source_citations for text in citation.required_text)


def _invoice_without_cuota(
    year: int, base: str, *linked: str, iva_category: str = "domestic_exempt", slot: str = "EXEMPT"
) -> Invoice:
    taxed = domestic_iva_invoice(
        "F-1",
        kind=InvoiceKind.RECEIVED,
        issued_at=date(year, 5, 4),
        taxable_base=Decimal(base),
        iva_amount=Decimal("0"),
        linked_transaction_ids=linked,
    )
    line = taxed.lines[0].model_copy(update={"iva_rate": IvaRate.from_registry(slot)})
    return Invoice.model_validate(
        {**taxed.model_dump(exclude={"invoice_id"}), "iva_category": iva_category, "lines": (line,)}
    )


@pytest.mark.parametrize("year", _YEARS)
def test_the_box_takes_the_activity_share_of_each_exempt_purchase(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    rows = _worked_example(year)

    resolution = _resolve(rows, year, operation)

    assert _box(resolution) == Decimal("710.00")
    assert _noted(resolution, _NO_BOX_BLOCKER) == set()
    assert _noted(resolution, _PREMIUM_NOTE) == {
        f"transaction:{rows[0].transaction_id}",
        f"transaction:{rows[2].transaction_id}",
    }


@pytest.mark.parametrize("year", _YEARS)
def test_a_zero_rate_purchase_counts_only_where_the_instructions_name_it(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    zero = _payment(
        "zero", "50.00", year=year, spending="material_oficina", iva_category="domestic_zero", invoiced=True
    )

    resolution = _resolve((*_worked_example(year), zero), year, operation)

    assert _noted(resolution, _NO_BOX_BLOCKER) == set()
    if _instructions_name_zero_rate_purchases(year):
        assert _box(resolution) == Decimal("760.00")
        assert _noted(resolution, _ZERO_RATE_NOTE) == set()
    else:
        assert _box(resolution) == Decimal("710.00")
        assert _noted(resolution, _ZERO_RATE_NOTE) == {f"transaction:{zero.transaction_id}"}


def test_the_editions_differ_on_zero_rate_purchases() -> None:
    assert {_instructions_name_zero_rate_purchases(year) for year in _YEARS} == {True, False}


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(
    ("iva_category", "classification", "direction"),
    [
        pytest.param(
            "domestic_not_subject", BusinessClassification.BUSINESS, TransactionDirection.OUTGOING, id="not-subject"
        ),
        pytest.param(
            "domestic_exempt", BusinessClassification.BUSINESS, TransactionDirection.INCOMING, id="own-exempt-sale"
        ),
    ],
)
def test_what_is_no_exempt_purchase_of_the_activity_stays_out(
    iva_category: str,
    classification: BusinessClassification,
    direction: TransactionDirection,
    year: int,
    operation: PinnedAuthorityOperation,
) -> None:
    other = _payment(
        "other",
        "90.00",
        year=year,
        spending="gastos_bancarios",
        iva_category=iva_category,
        classification=classification,
        direction=direction,
    )

    assert _box(_resolve((*_worked_example(year), other), year, operation)) == Decimal("710.00")


@pytest.mark.parametrize("year", _YEARS)
def test_a_usually_exempt_purchase_under_another_category_is_named_and_not_moved(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    fee = _payment("fee", "12.00", year=year, spending="gastos_bancarios", iva_category="domestic_not_subject")

    resolution = _resolve((fee,), year, operation)

    assert _box(resolution) == Decimal("0")
    assert _noted(resolution, _ANOTHER_CATEGORY_NOTE) == {f"transaction:{fee.transaction_id}"}


@pytest.mark.parametrize("year", _YEARS)
def test_the_quarter_has_no_such_box_and_says_nothing(year: int, operation: PinnedAuthorityOperation) -> None:
    resolution = _resolve(_worked_example(year), year, operation, declaration=("303", "2T"))

    assert not any(resolution.binding_values.values())
    for reason in (_PREMIUM_NOTE, _ANOTHER_CATEGORY_NOTE, _ZERO_RATE_NOTE, _NO_BOX_BLOCKER):
        assert _noted(resolution, reason) == set()


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize(("share", "declared"), [(None, "300.00"), ("0.50", "150.00")])
def test_an_exempt_invoice_replaces_the_payment_linked_to_it_and_is_declared_once(
    share: str | None, declared: str, year: int, operation: PinnedAuthorityOperation
) -> None:
    payment = _payment(
        "paid",
        "300.00",
        year=year,
        spending="vehiculo_seguro",
        classification=BusinessClassification.BUSINESS if share is None else BusinessClassification.MIXED,
        business_pct=share,
    )
    invoice = _invoice_without_cuota(year, "300.00", payment.transaction_id)

    resolution = _resolve((payment,), year, operation, invoices=(invoice,))

    assert _box(resolution) == Decimal(declared)
    assert _noted(resolution, _PREMIUM_NOTE) == {f"transaction:{payment.transaction_id}"}


@pytest.mark.parametrize("year", _YEARS)
def test_an_exempt_invoice_nothing_pays_yet_is_wholly_the_activity_s(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    resolution = _resolve((), year, operation, invoices=(_invoice_without_cuota(year, "300.00"),))

    assert _box(resolution) == Decimal("300.00")


@pytest.mark.parametrize("year", _YEARS)
def test_a_zero_rate_invoice_counts_only_where_the_instructions_name_it(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice_without_cuota(year, "50.00", iva_category="domestic_zero", slot="RATE_0")

    resolution = _resolve((), year, operation, invoices=(invoice,))

    named = _instructions_name_zero_rate_purchases(year)
    assert _box(resolution) == (Decimal("50.00") if named else Decimal("0"))
    assert _noted(resolution, _ZERO_RATE_NOTE) == (set() if named else {f"invoice:{invoice.invoice_id}"})
    assert _noted(resolution, _NO_BOX_BLOCKER) == set()


@pytest.mark.parametrize("year", _YEARS)
def test_a_reverse_charge_invoice_printing_no_iva_is_no_exempt_purchase(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    invoice = _invoice_without_cuota(year, "300.00", iva_category="domestic_reverse_charge")

    assert _box(_resolve((), year, operation, invoices=(invoice,))) == Decimal("0")


@pytest.mark.parametrize("year", _YEARS)
def test_a_receipt_counts_by_its_premium_once_its_surcharges_are_a_line_not_subject_to_iva(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """A receipt of 480.00 holds 440.00 of premium and 40.00 of insurance tax and surcharges."""
    payment = _payment("receipt", "480.00", year=year, spending="seguros_responsabilidad_civil")
    premium = _invoice_without_cuota(year, "440.00", payment.transaction_id)
    surcharges = premium.lines[0].model_copy(
        update={
            "unit_price": Decimal("40.00"),
            "subtotal": Decimal("40.00"),
            "iva_rate": IvaRate.from_registry("NOT_SUBJECT"),
        }
    )
    receipt = Invoice.model_validate(
        {
            **premium.model_dump(exclude={"invoice_id"}),
            "lines": (premium.lines[0], surcharges),
            "base_total": Decimal("480.00"),
            "grand_total": Decimal("480.00"),
        }
    )

    resolution = _resolve((payment,), year, operation, invoices=(receipt,))

    assert _box(resolution) == Decimal("440.00")
    assert _noted(resolution, _PREMIUM_NOTE) == set()


def _parts_of_one_payment(*parts: Transaction) -> tuple[Transaction, ...]:
    return tuple(
        part.model_copy(
            update={
                "split_lineage": SplitLineage(
                    split_group_id="a" * 64,
                    role=SplitRole.CHILD,
                    sibling_transaction_ids=tuple(
                        other.transaction_id for other in parts if other.transaction_id != part.transaction_id
                    ),
                )
            }
        )
        for part in parts
    )


@pytest.mark.parametrize("year", _YEARS)
def test_a_payment_split_by_hand_into_premium_and_surcharges_counts_by_its_premium_and_needs_no_note(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """The 480.00 receipt again, as two parts of its payment: 440.00 of premium and 40.00 not subject to IVA."""
    insurance = "seguros_responsabilidad_civil"
    parts = _parts_of_one_payment(
        _payment("premium", "440.00", year=year, spending=insurance),
        _payment("surcharges", "40.00", year=year, spending=insurance, iva_category="domestic_not_subject"),
    )

    resolution = _resolve(parts, year, operation)

    assert _box(resolution) == Decimal("440.00")
    assert _noted(resolution, _PREMIUM_NOTE) == set()
    assert _noted(resolution, _ANOTHER_CATEGORY_NOTE) == set()


@pytest.mark.parametrize("year", _YEARS)
def test_a_payment_split_for_another_reason_still_says_its_surcharges_are_not_apart(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    parts = _parts_of_one_payment(
        _payment("first", "240.00", year=year, spending="seguros_responsabilidad_civil"),
        _payment("second", "240.00", year=year, spending="vehiculo_seguro"),
    )

    resolution = _resolve(parts, year, operation)

    assert _box(resolution) == Decimal("480.00")
    assert _noted(resolution, _PREMIUM_NOTE) == {f"transaction:{part.transaction_id}" for part in parts}
