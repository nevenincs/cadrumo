"""A synthetic ledger holding what a kept month of row outcomes cannot answer for on its own.

Beside a sale and a purchase in every month of two years, it holds a
cash-accounting purchase whose devengo falls in another quarter than its
filing month, an issued row whose box turns on the one-stop-shop statement,
the parts of a split payment, a bien de inversión and its register record, a
movement an invoice names, a movement an unlinked invoice already declares, a
refused deduction whose finding is worded in the output language, and rows no
return takes. The repository keeps its months in a store that records every
month derived again.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import override

from sqlalchemy import select, update

from .....application.aggregation.tests.iva_cash_accounting_support import cash_accounting_transaction
from .....application.aggregation.tests.ledger_transaction_support import iva_transaction
from .....application.ledger.month_results import keep_month_result, month_span
from .....core.iva_deduction_fact import IvaDeductionFactKind
from .....core.period import Period
from .....domain.bienes_inversion.register import BienesInversionIvaRegister, BienInversionIvaRecord
from .....domain.bienes_inversion.vocabulary import BienInversionKind
from .....domain.calculations.registry.authority import PinnedAuthorityOperation
from .....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.invoices.models import Invoice
from .....domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from .....domain.transactions.classification_effects import fields_refused_by_classification
from .....domain.transactions.enums import BusinessClassification, SplitRole, TransactionDirection
from .....domain.transactions.lineage_models import SplitLineage
from .....domain.transactions.models import Transaction
from ...storage.crypto.encrypted_columns import secure_object_key_digest
from ...storage.secure_object_namespaces import LEDGER_MONTH_TOTALS_NAMESPACE, LEDGER_READINESS_REPORT_NAMESPACE
from ...storage.sql.engine import get_engine
from ...storage.sql.secure_object_records import SecureObjectDeletion
from ...storage.sql.secure_objects import SecureObjectRepository
from ...storage.sql.session import session_scope
from ...storage.sql.tables import secure_objects_table
from ..ledger_month_results import LedgerMonthResultStore, month_result_object_key
from ..ledger_month_totals import held_object_key
from ..transactions import TransactionCatalogueRepository
from .ledger_action_persistence_support import BUCKET_ID, purchase_invoice

ASSET_ID = "BI-TORNO-CNC"


def newest_year() -> int:
    support = published_supported_filing_years()
    assert support is not None
    return support.horizon


def row_with(transaction: Transaction, **fields: object) -> Transaction:
    return Transaction.model_validate({**transaction.model_dump(mode="python"), **fields})


def monthly_purchase(year: int, month: int) -> Transaction:
    # May's purchase settles for exactly what the synthetic received invoice does.
    base = Decimal("100.00") + (month - 5) * 10
    cuota = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    return iva_transaction(
        f"compra-{year}-{month:02d}",
        direction=TransactionDirection.OUTGOING,
        amount=base + cuota,
        taxable_base=base,
        iva_amount=cuota,
        booked_date=date(year, month, 9),
    )


def monthly_sale(year: int, month: int) -> Transaction:
    return iva_transaction(
        f"venta-{year}-{month:02d}",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("1210.00"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
        booked_date=date(year, month, 14),
    )


def cash_accounting_purchase(year: int) -> Transaction:
    # Filed in April, accrued in March: the first quarter's window holds a row none of its months files.
    return cash_accounting_transaction(
        f"criterio-caja-{year}",
        direction=TransactionDirection.OUTGOING,
        booked_date=date(year, 4, 15),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
        cash_accounting_treatment=IvaCashAccountingTreatment("supplier_regime"),
        operation_date=date(year, 3, 20),
        cash_accounting_payment_evidence=(
            IvaCashAccountingPaymentEvidence(
                payment_date=date(year, 4, 15), taxable_base=Decimal("1000.00"), iva_amount=Decimal("210.00")
            ),
        ),
    )


def one_stop_shop_sale(year: int) -> Transaction:
    sale = iva_transaction(
        f"venta-no-sujeta-{year}",
        direction=TransactionDirection.INCOMING,
        amount=Decimal("500.00"),
        taxable_base=Decimal("500.00"),
        iva_amount=Decimal("0.00"),
        booked_date=date(year, 8, 3),
        iva_category=IvaCategory("operacion_no_sujeta"),
        counterparty_country="FR",
    )
    return row_with(sale, iva_rate=Decimal("0"))


def split_parts(year: int) -> tuple[Transaction, Transaction]:
    premium = row_with(
        iva_transaction(
            f"prima-{year}",
            direction=TransactionDirection.OUTGOING,
            amount=Decimal("440.00"),
            taxable_base=Decimal("440.00"),
            iva_amount=Decimal("0.00"),
            booked_date=date(year, 10, 6),
            iva_category=IvaCategory("domestic_exempt"),
        ),
        category_id="seguros_responsabilidad_civil",
        iva_rate=None,
        iva_amount=None,
        deduction_fact_kind=None,
        deduction_provenance=None,
    )
    surcharges = row_with(
        iva_transaction(
            f"recargos-{year}",
            direction=TransactionDirection.OUTGOING,
            amount=Decimal("40.00"),
            taxable_base=Decimal("40.00"),
            iva_amount=Decimal("0.00"),
            booked_date=date(year, 10, 6),
            iva_category=IvaCategory("domestic_not_subject"),
        ),
        category_id="seguros_responsabilidad_civil",
        iva_rate=None,
        iva_amount=None,
        deduction_fact_kind=None,
        deduction_provenance=None,
    )
    parts = (premium, surcharges)
    first, second = (
        row_with(
            part,
            split_lineage=SplitLineage(
                split_group_id="a" * 64,
                role=SplitRole.CHILD,
                sibling_transaction_ids=tuple(
                    other.transaction_id for other in parts if other.transaction_id != part.transaction_id
                ),
            ),
        )
        for part in parts
    )
    return first, second


def investment_purchase(year: int) -> Transaction:
    return row_with(
        iva_transaction(
            f"torno-{year}",
            direction=TransactionDirection.OUTGOING,
            amount=Decimal("4840.00"),
            taxable_base=Decimal("4000.00"),
            iva_amount=Decimal("840.00"),
            booked_date=date(year, 5, 20),
        ),
        deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_investment"),
        investment_asset_id=ASSET_ID,
    )


def refused_deduction(year: int) -> Transaction:
    # An exempt purchase claiming a deduction: refused with a finding whose words are the output language's.
    return row_with(
        iva_transaction(
            f"deduccion-rechazada-{year}",
            direction=TransactionDirection.OUTGOING,
            amount=Decimal("75.00"),
            taxable_base=Decimal("75.00"),
            iva_amount=Decimal("0.00"),
            booked_date=date(year, 2, 18),
            iva_category=IvaCategory("domestic_exempt"),
        ),
        iva_rate=Decimal("0"),
    )


def unclassified_row(year: int, classification: BusinessClassification) -> Transaction:
    row = iva_transaction(
        f"sin-clasificar-{classification.value}-{year}",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("60.50"),
        taxable_base=Decimal("50.00"),
        iva_amount=Decimal("10.50"),
        booked_date=date(year, 2, 2),
    )
    return row_with(
        row, business_classification=classification, **dict.fromkeys(fields_refused_by_classification(classification))
    )


def synthetic_ledger(year: int) -> tuple[Transaction, ...]:
    monthly = tuple(
        row
        for each in (year - 1, year)
        for month in range(1, 13)
        for row in (monthly_sale(each, month), monthly_purchase(each, month))
    )
    return (
        *monthly,
        cash_accounting_purchase(year),
        one_stop_shop_sale(year),
        *split_parts(year),
        investment_purchase(year),
        second_purchase(year),
        refused_deduction(year),
        unclassified_row(year, BusinessClassification.PERSONAL),
        unclassified_row(year, BusinessClassification.NOT_YET_PROCESSED),
    )


def investment_register(year: int) -> BienesInversionIvaRegister:
    return BienesInversionIvaRegister(
        records=(
            BienInversionIvaRecord(
                identifier=ASSET_ID,
                description="Torno CNC",
                acquisition_year=year,
                cuota_soportada=Decimal("840.00"),
                prorrata_inicial_pct=Decimal("100"),
                kind=BienInversionKind.from_registry("mueble"),
                acquisition_ledger_id=investment_purchase(year).transaction_id,
            ),
        )
    )


def received_invoice(number: str, *, issued: date, linked: Sequence[str] = ()) -> Invoice:
    return Invoice.model_validate(
        {
            **purchase_invoice().model_dump(exclude={"invoice_id"}),
            "invoice_number": number,
            "iva_category": "domestic_general",
            "issued_at": issued,
            "linked_transaction_ids": tuple(linked),
        }
    )


def second_purchase(year: int) -> Transaction:
    return iva_transaction(
        f"compra-segunda-{year}",
        direction=TransactionDirection.OUTGOING,
        amount=Decimal("121.00"),
        taxable_base=Decimal("100.00"),
        iva_amount=Decimal("21.00"),
        booked_date=date(year, 6, 11),
    )


def synthetic_invoices(year: int, *, also_names: Sequence[str] = ()) -> InvoiceCatalogue:
    # One invoice names May's purchase, which paid what it states and then contributes nothing of its
    # own; no movement is linked to the other, which settles for what a purchase of June paid.
    named = received_invoice(
        "P-NAMED", issued=date(year, 5, 9), linked=(monthly_purchase(year, 5).transaction_id, *also_names)
    )
    unlinked = received_invoice("P-UNLINKED", issued=date(year, 6, 11))
    return InvoiceCatalogue(invoices={named.invoice_id: named, unlinked.invoice_id: unlinked})


class RecordingMonthStore(LedgerMonthResultStore):
    """The real store, recording the first day of each month whose rows are read to derive it again."""

    def __init__(self, objects: SecureObjectRepository) -> None:
        super().__init__(objects, BUCKET_ID)
        self.derived: list[date] = []

    @override
    def transaction_ids_filed_in(self, start: date, end: date) -> tuple[str, ...]:
        self.derived.append(start)
        return super().transaction_ids_filed_in(start, end)


class RecordingRows(TransactionCatalogueRepository):
    """The real repository, keeping its months in a store that records what is derived."""

    def __init__(self, objects: SecureObjectRepository) -> None:
        super().__init__(bucket_id=BUCKET_ID, objects=objects)
        self.store = RecordingMonthStore(objects)

    @override
    def kept_month_results(self) -> LedgerMonthResultStore:
        return self.store


class HeldInvoices:
    """The invoices an aggregation reads, held in memory."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self.catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self.catalogue


PERIOD_CODES = ("1T", "2T", "3T", "4T", "0A", "05")


def month_of(year: int, number: int) -> str:
    """Return the name a kept month goes by."""
    return f"{year:04d}-{number:02d}"


class StoredLedger:
    """The synthetic ledger in real encrypted storage, with its invoices held in memory."""

    def __init__(
        self,
        objects: SecureObjectRepository,
        operation: PinnedAuthorityOperation,
        *,
        more_rows: Sequence[Transaction] = (),
    ) -> None:
        self.objects = objects
        self.operation = operation
        self.year = newest_year()
        self.rows = RecordingRows(objects)
        self.rows.insert_with_secure_object_writes((*synthetic_ledger(self.year), *more_rows), (), operation=operation)
        self.invoices = HeldInvoices(synthetic_invoices(self.year))

    def period(self, code: str, *, year: int | None = None) -> Period:
        """Return the period ``code`` names in the newest supported year, or in ``year``."""
        return Period.from_year_and_code(self.year if year is None else year, code)

    def periods(self) -> tuple[Period, ...]:
        """Return every period the tests read, over the two years the ledger spans."""
        return tuple(self.period(code, year=year) for year in (self.year - 1, self.year) for code in PERIOD_CODES)

    def stored(self, transaction_id: str) -> Transaction:
        """Return the stored row, as a writer opens it."""
        return self.rows.load_by_ids((transaction_id,), operation=self.operation).transactions[transaction_id]

    def month_rows(self, month: str) -> tuple[Transaction, ...]:
        """Return the rows ``month`` files, without recording the read as a derivation."""
        start, end = month_span(month)
        ids = self.rows.store.transaction_ids_filed_in(start, end)
        self.rows.store.derived.clear()
        return tuple(self.rows.load_by_ids(ids, operation=self.operation).values())

    def plant(self, kind: str, month: str, payload: bytes, *, inputs: str, derivation: str) -> None:
        """Keep ``payload`` as the month's result of ``kind``, in the state the month is in now."""
        stamps = self.rows.store.month_stamps()
        assert stamps is not None
        keep_month_result(
            month, stamps[month], payload, kind=kind, inputs=inputs, store=self.rows.store, derivation=derivation
        )

    def alter_stored_bytes(self, kind: str, month: str) -> None:
        """Flip one bit of what storage holds for the month's kept result of ``kind``."""
        stored = select(secure_objects_table.c.id, secure_objects_table.c.payload).where(
            secure_objects_table.c.namespace == LEDGER_READINESS_REPORT_NAMESPACE.namespace,
            secure_objects_table.c.object_key
            == secure_object_key_digest(month_result_object_key(BUCKET_ID, kind, month)),
        )
        with session_scope(get_engine()) as session:
            row = session.execute(stored).one()
            sealed = bytearray(bytes(row.payload))
            sealed[-1] ^= 0x01
            session.execute(
                update(secure_objects_table).where(secure_objects_table.c.id == row.id).values(payload=bytes(sealed))
            )

    def stop_holding_month_totals(self) -> None:
        """Remove what says whether a month's rows moved, as a store written before it was kept has none."""
        self.objects.apply_batch(
            (),
            (
                SecureObjectDeletion(
                    namespace=LEDGER_MONTH_TOTALS_NAMESPACE.namespace,
                    hashed_object_key=secure_object_key_digest(held_object_key(BUCKET_ID)),
                ),
            ),
        )
        assert self.rows.store.month_stamps() is None
