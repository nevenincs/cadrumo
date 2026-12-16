"""Real ledger rows and an in-memory ledger port for activity-asset acquisition tests."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from cadrumo.application.ledger.recent_movements import RECENT_MOVEMENT_WINDOW
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.transactions.dates import transaction_filing_date
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat

_YEAR = filing_year_envelope().horizon

HELD_EVIDENCE_ID = "invoice-1"
"""The purchase evidence a default acquisition row holds."""
HELD_EVIDENCE = {HELD_EVIDENCE_ID: "b" * 64}
"""The stored digest of each purchase evidence a :class:`MemoryLedger` holds by default."""


def acquisition_transaction(
    *,
    provider_id: str = "acquisition-1",
    amount: Decimal = Decimal("2420.00"),
    taxable_base: Decimal | None = Decimal("2000.00"),
    iva_amount: Decimal | None = Decimal("420.00"),
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    currency: str = "EUR",
    value_in_eur: Decimal | None = None,
    booked_date: date = date(_YEAR, 1, 10),
    description: str | None = None,
    input_classification: str | None = None,
    purchase_invoice_evidence_id: str | None = HELD_EVIDENCE_ID,
) -> Transaction:
    """Build one valid ledger row whose content-derived id an asset revision can name."""
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=booked_date,
        value_date=booked_date,
        amount=amount,
        currency=currency,
        counterparty="Proveedor",
        description=f"acquisition {provider_id}" if description is None else description,
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="e" * 64,
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=datetime(_YEAR, 1, 11, 12, 0, tzinfo=UTC),
            provider_name="manual-ledger",
        ),
        raw_fields={"source_kind": "ledger_transaction"},
    )
    converted: dict[str, object] = {}
    if value_in_eur is not None:
        converted = {"fx_rate": value_in_eur / amount, "value_in_eur": value_in_eur}
    # Row validation resolves governed IVA vocabulary, so it runs inside one leased authority generation.
    with bundled_indexed_authority().operation():
        return Transaction.model_validate(
            {
                "raw": raw,
                "direction": direction,
                "business_classification": BusinessClassification.BUSINESS,
                "source_jurisdiction": "ES",
                "group_label": None,
                "category_id": "material_oficina",
                "taxable_base": taxable_base,
                "iva_rate": Decimal("0.21") if iva_amount is not None else None,
                "iva_amount": iva_amount,
                "classified_at": datetime(_YEAR, 1, 11, 13, 0, tzinfo=UTC),
                "classified_by": "manual",
                "input_classification": input_classification,
                "purchase_invoice_evidence_id": purchase_invoice_evidence_id,
                **converted,
            },
        )


class MemoryLedger:
    """Serve the supplied rows, and the stored digest of the purchase evidence they hold, through the ledger port."""

    def __init__(self, *transactions: Transaction, evidence: Mapping[str, str] = HELD_EVIDENCE) -> None:
        """Hold the rows by their content-derived identifiers and the evidence digests by evidence id."""
        self._transactions = {item.transaction_id: item for item in transactions}
        self._evidence: dict[str, str] = dict(evidence)

    def load_newest_outgoing(self) -> TransactionCatalogue:
        """Return the newest held outgoing rows, by filing date then id, as the direction index pages them."""
        outgoing = sorted(
            (row for row in self._transactions.values() if row.direction is TransactionDirection.OUTGOING),
            key=lambda row: row.transaction_id,
        )
        outgoing.sort(key=transaction_filing_date, reverse=True)
        return self.load_by_ids(row.transaction_id for row in outgoing[:RECENT_MOVEMENT_WINDOW])

    def load_by_ids(self, transaction_ids: Iterable[str]) -> TransactionCatalogue:
        """Return the held rows addressed by ``transaction_ids``."""
        with bundled_indexed_authority().operation() as operation:
            return TransactionCatalogue.from_transactions(
                [self._transactions[item] for item in transaction_ids if item in self._transactions],
                authority=operation,
            )

    def attach(self, transaction_id: str, evidence_id: str, fingerprint: str) -> None:
        """Hold another purchase evidence on a row, as attaching a different invoice to it does."""
        row = self._transactions[transaction_id]
        self._transactions[transaction_id] = row.model_copy(update={"purchase_invoice_evidence_id": evidence_id})
        self._evidence[evidence_id] = fingerprint

    def purchase_evidence_fingerprints(self, evidence_ids: Iterable[str]) -> Mapping[str, str]:
        """Return the held digest of each addressed evidence id; an unheld id is omitted."""
        return {item: self._evidence[item] for item in evidence_ids if item in self._evidence}
