from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Literal, override

from cadrumo.domain.calculations.registry.tests.published_authority import (
    PublishedGovernedFactSource,
)

from ....core.casilla_id import CasillaId, validated_casilla_id
from ....core.modelo import Modelo
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.tests.authored_editions import newest_authored_editions
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.transactions.date_partition import (
    LedgerDatePartition,
    OutOfWindowTransactionIndexEntry,
    OutOfWindowTransactionSummary,
)
from ....domain.transactions.dates import transaction_eligible_date_span, transaction_filing_date
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.irpf_categories import has_activity_irpf_category, has_employment_irpf_category
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.tests.in_memory_ledger_reads import InMemoryLedgerReads
from ...invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts

_YEAR = newest_authored_editions("100", 2)[0]


class _InvoiceCatalogueReader:
    """Inward fake for the application invoice projection capability."""

    def __init__(self, catalogue: InvoiceCatalogue) -> None:
        self._catalogue = catalogue

    def load(self, *, operation: PinnedAuthorityOperation) -> InvoiceCatalogue:
        return self._catalogue


class _TransactionCatalogueReader(InMemoryLedgerReads):
    """Inward fake for the application transaction projection capability."""

    def __init__(self, catalogue: TransactionCatalogue) -> None:
        self._catalogue = catalogue

    @override
    def load(self, *, operation: PinnedAuthorityOperation) -> TransactionCatalogue:
        return self._catalogue

    def load_by_ids(
        self, transaction_ids: Iterable[str], *, operation: PinnedAuthorityOperation
    ) -> TransactionCatalogue:
        named = set(transaction_ids)
        return TransactionCatalogue.from_transactions(
            (
                transaction
                for transaction in self.load(operation=operation).values()
                if transaction.transaction_id in named
            ),
            authority=operation,
        )

    def partition_by_date_range(
        self, start: date, end: date, *, operation: PinnedAuthorityOperation
    ) -> LedgerDatePartition:
        """Mirror the public date-partition contract over an in-memory catalogue."""
        in_window: list[Transaction] = []
        out_of_window: list[OutOfWindowTransactionIndexEntry] = []
        for transaction in self._catalogue.values():
            earliest, latest = transaction_eligible_date_span(transaction, authority=operation)
            if earliest <= end and latest >= start:
                in_window.append(transaction)
                continue
            out_of_window.append(
                OutOfWindowTransactionIndexEntry(
                    transaction_id=transaction.transaction_id,
                    filing_date=transaction_filing_date(transaction),
                ),
            )
        return LedgerDatePartition(
            in_window=TransactionCatalogue.from_transactions(in_window, authority=operation),
            out_of_window=tuple(out_of_window),
            out_of_window_summary=OutOfWindowTransactionSummary.from_index_entries(out_of_window),
            index_complete=False,
        )


def catalogue_read_ports(
    *,
    invoices: InvoiceCatalogue,
    transactions: TransactionCatalogue,
) -> InvoiceCatalogueReadPorts:
    """Compose inward fakes for repository-backed aggregation tests."""
    return InvoiceCatalogueReadPorts(
        invoice_reader=_InvoiceCatalogueReader(invoices),
        transaction_reader=_TransactionCatalogueReader(transactions),
    )


def renta_income_aggregation_period(year: int, code: str) -> Period:
    return Period.from_year_and_code(year, code)


ANNUAL_2024 = renta_income_aggregation_period(_YEAR, "0A")
Q1_2024 = renta_income_aggregation_period(_YEAR, "1T")
Q2_2024 = renta_income_aggregation_period(_YEAR, "2T")


M130_INGRESOS_CASILLA: CasillaId = validated_casilla_id("01")
M130_GASTOS_CASILLA: CasillaId = validated_casilla_id("02")
M130_RETENCIONES_CASILLA: CasillaId = validated_casilla_id("06")
M100_ACTIVIDAD_ECONOMICA_INGRESOS_CASILLA: CasillaId = validated_casilla_id("0171")
M130_RETENCIONES_BINDING = "modelo-130-actividad-economica-retenciones-cumulative"
M130_MODELO: str = Modelo("130").value
M130_ACCEPT_ACTIVITY_MARKER: bool = True


@cache
def _renta_income_category_authority() -> GovernedFactSource:
    """Pin the published registry authority used by the category matchers below."""
    return PublishedGovernedFactSource()


def m130_activity_category_matcher(transaction: Transaction) -> bool:
    """Resolve M130 activity eligibility from the registry-owned taxonomy."""
    return has_activity_irpf_category(
        transaction.irpf_category,
        direction=transaction.direction,
        authority=_renta_income_category_authority(),
    )


def m130_employment_category_matcher(transaction: Transaction) -> bool:
    """Resolve M130 employment exclusion from the registry-owned taxonomy."""
    return has_employment_irpf_category(
        transaction.irpf_category,
        direction=transaction.direction,
        authority=_renta_income_category_authority(),
    )


def raw_transaction(
    provider_id: str,
    *,
    booked_date: date,
    value_date: date | None,
    amount: Decimal = Decimal("1000.00"),
    currency: str = "EUR",
) -> RawTransaction:
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked_date,
        value_date=value_date,
        amount=amount,
        currency=currency,
        counterparty="Cliente SA",
        description=f"income row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="a" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(1980, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": provider_id},
    )


def income_transaction(
    provider_id: str,
    *,
    value_date: date,
    amount: Decimal = Decimal("1000.00"),
    taxable_base: Decimal | Literal["whole_amount"] | None = "whole_amount",
    currency: str = "EUR",
    business_classification: BusinessClassification = BusinessClassification.BUSINESS,
    business_pct: Decimal | None = None,
    lifecycle_state: TransactionLifecycleState = TransactionLifecycleState.ACTIVE,
) -> Transaction:
    """Return one receipt; it states its whole amount as base unless told otherwise, and ``None`` states none."""
    return Transaction.model_validate(
        {
            "raw": raw_transaction(
                provider_id,
                booked_date=value_date,
                value_date=value_date,
                amount=amount,
                currency=currency,
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": business_classification,
            "business_pct": business_pct,
            "purchase_invoice_evidence_id": None,
            "category_id": None,
            "taxable_base": amount if taxable_base == "whole_amount" else taxable_base,
            "iva_rate": None,
            "iva_amount": None,
            "lifecycle_state": lifecycle_state,
            "classified_at": datetime(1980, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def actividad_transaction(
    provider_id: str,
    *,
    value_date: date,
    amount: Decimal = Decimal("1000.00"),
    taxable_base: Decimal | Literal["whole_amount"] | None = "whole_amount",
    iva_rate: Decimal | None = None,
    iva_amount: Decimal | None = None,
    irpf_category: str | None = "actividad_economica",
    business_classification: BusinessClassification = BusinessClassification.NOT_YET_PROCESSED,
    business_pct: Decimal | None = None,
) -> Transaction:
    """Return one activity receipt; it states its whole amount as base unless told otherwise."""
    return Transaction.model_validate(
        {
            "raw": raw_transaction(
                provider_id,
                booked_date=value_date,
                value_date=value_date,
                amount=amount,
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": business_classification,
            "business_pct": business_pct,
            "purchase_invoice_evidence_id": None,
            "category_id": None,
            "taxable_base": amount if taxable_base == "whole_amount" else taxable_base,
            "iva_rate": iva_rate,
            "iva_amount": iva_amount,
            "irpf_category": irpf_category,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime(1980, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def actividad_transaction_with_source(
    provider_id: str,
    *,
    value_date: date,
    amount: Decimal,
    source_jurisdiction: str | None,
) -> Transaction:
    return Transaction.model_validate(
        {
            "raw": raw_transaction(
                provider_id,
                booked_date=value_date,
                value_date=value_date,
                amount=amount,
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "business_classification": BusinessClassification.BUSINESS,
            "irpf_category": "actividad_economica",
            "taxable_base": amount,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime(1980, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
            "source_jurisdiction": source_jurisdiction,
        },
    )


def csv_income_raw(provider_id: str, *, amount: Decimal, value_date: date) -> RawTransaction:
    """One CSV-sourced income row booked and valued on ``value_date``, as the income derivation suites read it."""
    return RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=value_date,
        value_date=value_date,
        amount=amount,
        currency="EUR",
        counterparty="Cliente SA",
        description=f"income row {provider_id}",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="b" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(1980, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={"Concepto": provider_id},
    )
