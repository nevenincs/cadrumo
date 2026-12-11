"""JSON-contract payloads for the ``aeat app ledger invoice`` verbs.

Each payload is a strict
:class:`OutputSchema` subclass referenced by
production-authored CommandSpec as deferred public schema targets on the shared
:class:`SchemaEnvelope` surface through
:func:`emit_envelope`.

Every verb in the group projects the canonical :class:`Invoice`
held in the :class:`InvoiceCatalogue` — the sole invoice
aggregate, carrying ``linked_transaction_ids`` and the identity
``link --invoice-id`` resolves through
:func:`link_invoice_transaction_repositories`. The
``Catalogue`` prefix on these classes names that aggregate, not a CLI
subgroup: the operator surface is the bare ``invoice`` noun, so the
graph-declared command identifiers are ``ledger.invoice.<verb>``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Self

from pydantic import Field, NonNegativeInt, model_validator

from ...application.invoices.catalogue_intake_contracts import InvoiceImportProjection
from ...core.aggregation import IntracomOperationType
from ...core.country_code import CountryCodeAlpha2
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.hex import Hex64Str
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.identity.transaction_ids import TransactionId
from ...core.json_contract import OutputSchema
from ...core.parsing.codes import IsoCurrencyCode
from ...core.text_bounds import NonEmptyList, NonEmptyStr, NonNegativeDecimal, PositiveCount, PositiveDecimal
from ...domain.invoices.enums import InvoiceClass, InvoiceOperationDateRole, IvaRate, PaymentStatus
from ...domain.invoices.validators import validate_counterparty_tax_id, validate_country_code
from ...domain.iva.schema import InvoiceKind, IvaCategory, IvaRateKind


class CatalogueInvoiceLinePayload(OutputSchema):
    """One canonical persisted invoice line in the structured CLI readback."""

    description: NonEmptyStr
    quantity: PositiveDecimal
    unit_price: NonNegativeDecimal
    subtotal: NonNegativeDecimal
    iva_rate: IvaRate
    iva_amount: NonNegativeDecimal
    spending_category_id: str | None = None
    oss_rate_kind: IvaRateKind | None = None


class CatalogueInvoiceRecordPayload(OutputSchema):
    """One rich catalogue invoice projected for the operator surface.

    Nested in
    :class:`CatalogueInvoiceCreatePayload`,
    :class:`CatalogueInvoiceViewResult`,
    :class:`CatalogueInvoiceRemovePayload`,
    and
    :class:`CatalogueInvoiceListResult`.
    Carries the content-addressed
    ``invoice_id`` (the value ``link --invoice-id`` resolves) plus the identity
    and total fields. The ``linked_transaction_ids`` list reflects the
    bidirectional links the ``link`` verb writes onto the rich
    :class:`Invoice`.
    """

    invoice_id: InvoiceId
    bucket_id: BucketId | None = None
    kind: InvoiceKind
    invoice_number: NonEmptyStr
    issued_at: date
    counterparty_name: NonEmptyStr
    counterparty_tax_id: TaxIdIdentityToken | None = None
    counterparty_country: CountryCodeAlpha2
    base_total: NonNegativeDecimal
    iva_total: NonNegativeDecimal
    grand_total: NonNegativeDecimal
    currency: IsoCurrencyCode
    payment_status: PaymentStatus
    linked_transaction_ids: list[TransactionId] = Field(default_factory=list)
    source_filename: NonEmptyStr | None = None
    source_sha256: Hex64Str | None = None
    source_row_index: PositiveCount | None = None
    notes: str = ""
    retention_rate: NonNegativeDecimal | None = None
    retention_amount: NonNegativeDecimal | None = None
    recargo_amount: NonNegativeDecimal | None = None
    operation_type: IntracomOperationType | None = None
    lines: NonEmptyList[CatalogueInvoiceLinePayload]
    invoice_class: InvoiceClass
    series: str | None = None
    operation_date: date | None = None
    operation_date_role: InvoiceOperationDateRole | None = None
    iva_category: IvaCategory | None = None
    rectifies_invoice_number: str | None = None
    # The euro conversion stamp and the euro projection of the three totals.
    # Present at parity with the evidence-confirm surface through the shared
    # field tuple both projections read. A foreign invoice whose rate could not
    # be resolved carries the stamp fields ``None`` AND the eur totals ``None``:
    # the record says, on its face, that no euro figure exists for it rather
    # than presenting the foreign face value as though it were euro.
    fx_rate: PositiveDecimal | None = None
    fx_rate_date: date | None = None
    fx_rate_source: NonEmptyStr | None = None
    base_total_eur: NonNegativeDecimal | None = None
    iva_total_eur: NonNegativeDecimal | None = None
    grand_total_eur: NonNegativeDecimal | None = None
    # The cash the invoice settles for: the total less the retención withheld at source.
    settlement_amount: Decimal

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_counterparty_identity(self) -> Self:
        """Reuse the rich invoice identity validators for the wire projection.

        ``None`` is skipped rather than validated: a factura simplificada may
        legitimately carry no counterparty tax id (RD 1619/2012 art. 6.1.d),
        and the rich :class:`~domain.invoices.models.Invoice` this payload projects
        already enforces the cases where one is mandatory.

        WHICH regime applies is the domain's answer, through
        :func:`~domain.invoices.validators.validate_counterparty_tax_id`. This surface used
        to decide it here with its own ``country == "ES"``, so the rule sat in a
        wire projection as well as in the invoice normaliser and a third regime
        would have had to reach both.
        """
        if self.counterparty_tax_id is None:
            return self
        validate_counterparty_tax_id(
            self.counterparty_tax_id,
            country=validate_country_code(self.counterparty_country),
        )
        return self


class CatalogueInvoiceCreatePayload(CatalogueInvoiceRecordPayload):
    """JSON envelope for ``aeat app ledger invoice add``.

    Mirrors the ``invoice`` inside the application-layer create result returned
    by :func:`create_catalogue_invoice`.
    """


class CatalogueInvoiceWizardResult(CatalogueInvoiceRecordPayload):
    """JSON envelope for ``aeat app ledger invoice wizard``.

    Mirrors the ``invoice`` inside the application-layer result returned by
    :func:`create_invoice_via_wizard`. ``already_existed`` reports the guarded
    idempotent no-op path: ``True`` when the same content-derived identity was
    already catalogued and nothing was written.
    """

    already_existed: bool = False


class CatalogueInvoiceViewResult(CatalogueInvoiceRecordPayload):
    """JSON envelope for ``aeat app ledger invoice view``.

    Projects the rich :class:`Invoice` resolved by
    :func:`~cadrumo.application.invoices.catalogue_lifecycle.resolve_catalogue_invoice`.
    """


class CatalogueInvoiceUpdatePayload(CatalogueInvoiceRecordPayload):
    """JSON envelope for ``aeat app ledger invoice update``.

    Projects the re-validated :class:`Invoice` returned by
    :func:`update_catalogue_invoice`. The output ``invoice_id`` identifies the
    corrected record. An authorized correction to printed figures may change
    its content-derived ID while preserving movement links and authorized
    document associations.

    ``bucket_event_ids`` contains the IDs of the emitted lifecycle events. If
    the invoice ID changes, these include the invoice correction event and an
    unlink and link event for each affected movement.
    """

    bucket_event_ids: list[str] = Field(default_factory=list)


class CatalogueInvoiceRemovePayload(CatalogueInvoiceRecordPayload):
    """JSON envelope for ``aeat app ledger invoice remove``.

    Reports the deleted rich :class:`Invoice` returned by
    :func:`remove_catalogue_invoice`; linked invoices are refused before this
    payload is emitted.
    """


class CatalogueInvoiceDocumentAttachPayload(OutputSchema):
    """JSON envelope for ``aeat app ledger invoice attach-document``.

    Names the invoice, the content address of the document now held as its
    source, and whether that document was already recorded for it.
    """

    invoice_id: Hex64Str
    attachment_id: Hex64Str
    already_linked: bool


class CatalogueInvoiceListResult(OutputSchema):
    """JSON envelope for ``aeat app ledger invoice list``.

    ``items`` holds a :class:`CatalogueInvoiceRecordPayload` for each invoice
    read from the active bucket, newest issue date first; ``next_cursor``
    continues after them and is ``None`` after the last invoice.
    """

    bucket_id: BucketId
    items: list[CatalogueInvoiceRecordPayload]
    next_cursor: str | None


class BulkInvoiceImportRowFailurePayload(OutputSchema):
    """One refused row from a bulk invoice import, naming its row and field."""

    row_number: PositiveCount
    field: NonEmptyStr
    reason: NonEmptyStr


class CatalogueInvoiceImportResult(OutputSchema):
    """JSON envelope for ``aeat app ledger invoice import``.

    Mirrors the application-layer
    :class:`~application.invoices.bulk_import.BulkInvoiceImportResult`: ``created``
    rows were persisted through
    :func:`~application.invoices.catalogue_creation.create_catalogue_invoice`;
    ``skipped_duplicate`` rows already existed under an identical
    content-derived identity (a guarded idempotent re-import no-op); ``refused``
    rows failed validation and were not persisted.
    """

    bucket_id: BucketId
    rows: NonNegativeInt
    created: NonNegativeInt
    skipped_duplicate: NonNegativeInt
    refused: list[BulkInvoiceImportRowFailurePayload] = []
    created_invoice_ids: list[InvoiceId] = Field(default_factory=list)


class CatalogueInvoiceImportStreamResult(InvoiceImportProjection, OutputSchema):
    """The correlated protected preview or explicit apply receipt."""


__all__ = [
    "BulkInvoiceImportRowFailurePayload",
    "CatalogueInvoiceCreatePayload",
    "CatalogueInvoiceDocumentAttachPayload",
    "CatalogueInvoiceImportResult",
    "CatalogueInvoiceImportStreamResult",
    "CatalogueInvoiceListResult",
    "CatalogueInvoiceRecordPayload",
    "CatalogueInvoiceRemovePayload",
    "CatalogueInvoiceUpdatePayload",
    "CatalogueInvoiceViewResult",
    "CatalogueInvoiceWizardResult",
]
