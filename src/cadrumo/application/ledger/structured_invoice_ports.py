"""Application-owned contract for deterministic structured-invoice reads.

The inbound e-invoice parser owns syntax, XML handling, and format-specific
vocabularies.  The ledger use case needs only the values a structured record
states, so an outer binding translates the parser's result into these
syntax-neutral in-memory records before it crosses into the application.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol

from ...core.document_shape import DocumentShape
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource


class StructuredInvoiceClassificationKind(StrEnum):
    """Application-relevant class of a structured invoice document."""

    ORDINARY = "ordinary"
    CORRECTIVE = "corrective"
    SUMMARY = "summary"


@dataclass(frozen=True, slots=True)
class StructuredInvoiceClassification:
    """A document class translated from a syntax-specific source code."""

    source_code: str
    kind: StructuredInvoiceClassificationKind


@dataclass(frozen=True, slots=True)
class StructuredInvoiceLine:
    """One syntax-neutral line read from a structured invoice."""

    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    taxable_base: Decimal | None
    iva_rate: Decimal | None
    iva_amount: Decimal | None


#: The location report of a reader whose fields all sit where the format fixes
#: them. Read-only so one shared default cannot be mutated into another record's
#: report.
_NO_ELEMENT_PATHS: Final[Mapping[str, str]] = MappingProxyType[str, str]({})


@dataclass(frozen=True, slots=True)
class StructuredWithheldTax:
    """One withholding a structured record states, and whether it names IRPF."""

    stated_type: str | None
    is_irpf: bool
    rate: Decimal | None
    base: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class StructuredInvoiceRecord:
    """The structured-record facts consumed by ledger extraction."""

    shape: DocumentShape
    supplier_tax_id: str | None
    customer_tax_id: str | None
    supplier_name: str | None
    customer_name: str | None
    supplier_postal_code: str | None
    customer_postal_code: str | None
    supplier_country_code: str | None
    customer_country_code: str | None
    invoice_number: str | None
    invoice_series: str | None
    invoice_classification: StructuredInvoiceClassification | None
    rectifies_invoice_number: str | None
    invoice_date: str | None
    #: The issue date ``invoice_date`` states, when a date can be read from it.
    issued_on: date | None
    currency: str | None
    taxable_base: Decimal | None
    iva_amount: Decimal | None
    grand_total: Decimal | None
    recargo_amount: Decimal | None
    retencion_amount: Decimal | None
    suplidos_amount: Decimal | None
    #: The UNTDID 5305 tax-category code the record states, stripped and
    #: upper-cased. The IVA category it names is resolved under the reading
    #: operation on ``issued_on``.
    iva_category_code: str | None
    regime_legend: str | None
    record_text: str
    lines: tuple[StructuredInvoiceLine, ...]
    iva_breakdown: tuple[tuple[Decimal | None, Decimal | None, Decimal | None], ...]
    #: Where a field was read from, keyed by field name, for the fields whose
    #: location the document shape alone does not settle. A reader supplies an
    #: entry only when the format offers alternative elements for the same fact;
    #: provenance falls back to the per-shape location otherwise. An absent entry
    #: therefore means "the usual place", never "unknown".
    element_paths: Mapping[str, str] = _NO_ELEMENT_PATHS
    #: In points, as the record prints it, and only where one rate on the invoice's
    #: own base describes the withholding.
    retencion_rate: Decimal | None = None
    #: Everything the record states as withheld, read as a retencion or not.
    withheld_taxes: tuple[StructuredWithheldTax, ...] = ()
    #: The record's own stated total of what was withheld.
    withheld_total: Decimal | None = None


class StructuredInvoiceReader(Protocol):
    """Required capability for reading one structured invoice from bytes."""

    def __call__(self, data: bytes, *, authority: GovernedFactSource) -> StructuredInvoiceRecord:
        """Return application-owned facts or raise the application read error."""
        ...


__all__ = [
    "StructuredInvoiceClassification",
    "StructuredInvoiceClassificationKind",
    "StructuredInvoiceLine",
    "StructuredInvoiceReader",
    "StructuredInvoiceRecord",
    "StructuredWithheldTax",
]
