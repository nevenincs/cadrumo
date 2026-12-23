"""Closed invoice read snapshots for authenticated frontend disclosure."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Literal, Self

from pydantic import BaseModel, PositiveInt, model_validator

from ...core.aggregation import IntracomOperationType
from ...core.country_code import CountryCodeAlpha2
from ...core.hex import Hex64Str
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import InvoiceId
from ...core.identity.tax_id import TaxIdIdentityToken
from ...core.identity.transaction_ids import TransactionId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.parsing.codes import normalise_iso_4217_currency
from ...core.period import Period
from ...core.text_bounds import NonEmptyStr
from ...domain.attachments.enums import AttachmentSource
from ...domain.attachments.models import Attachment, normalize_media_type
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.enums import PaymentStatus
from ...domain.invoices.linked_payment import (
    LinkedPayment,
    PaymentCoverage,
    UncountedCause,
    linked_payment,
    supported_payment_status,
)
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.invoices.payment_matching import payment_date
from ...domain.invoices.service import invoice_settlement
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.models import Transaction
from ..operations.host_path_name import host_path_file_name
from ..operations.public_scalar import PublicDecimal
from .catalogue_reads_ports import InvoiceDocumentManifestReader


def _decimal(value: Decimal) -> PublicDecimal:
    return PublicDecimal(decimal=str(value))


def _optional_decimal(value: Decimal | None) -> PublicDecimal | None:
    return _decimal(value) if value is not None else None


def _displayed_period(value: Period | None) -> str | None:
    """One elected period in the canonical display form a surface renders.

    Core types: :class:`~cadrumo.core.period.Period`.
    """
    return str(value) if value is not None else None


def _bounded_decimal(value: PublicDecimal | None, *, positive: bool = False) -> bool:
    return value is None or (Decimal(value.decimal) > 0 if positive else Decimal(value.decimal) >= 0)


class InvoiceLineSnapshot(BaseModel):
    """Only the line fields emitted by the existing catalogue CLI payload."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    description: NonEmptyStr
    quantity: PublicDecimal
    unit_price: PublicDecimal
    subtotal: PublicDecimal
    iva_rate: str
    iva_amount: PublicDecimal
    spending_category_id: str | None = None
    oss_rate_kind: str | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        if (
            not self.description.strip()
            or not self.iva_rate
            or not _bounded_decimal(self.quantity, positive=True)
            or not all(_bounded_decimal(value) for value in (self.unit_price, self.subtotal, self.iva_amount))
        ):
            raise ValueError("invoice line has invalid disclosed values")
        return self

    @classmethod
    def from_line(cls, line: InvoiceLine) -> Self:
        """Copy exactly the line's existing output fields and decimal values."""
        return cls(
            description=line.description,
            quantity=_decimal(line.quantity),
            unit_price=_decimal(line.unit_price),
            subtotal=_decimal(line.subtotal),
            iva_rate=str(line.iva_rate),
            iva_amount=_decimal(line.iva_amount),
            spending_category_id=line.spending_category_id,
            oss_rate_kind=str(line.oss_rate_kind) if line.oss_rate_kind is not None else None,
        )


def _is_bare_file_name(value: str) -> bool:
    return value not in {"", ".", ".."} and "/" not in value and "\\" not in value


def _document_file_name(attachment: Attachment) -> str | None:
    # Only a document read from a local file records that file's path; any
    # other channel's reference (a message id, a URL) is not a file name.
    if attachment.source is not AttachmentSource.LOCAL_FILE:
        return None
    name = host_path_file_name(attachment.source_reference)
    return name if name is not None and _is_bare_file_name(name) else None


type InvoiceDocumentFormat = Literal["pdf", "einvoice", "image", "other"]
"""What a stored invoice document is, read from its media type: a PDF, a structured e-invoice, a picture, or other."""


def _document_format(media_type: str) -> InvoiceDocumentFormat:
    if media_type == "application/pdf":
        return "pdf"
    if media_type in {"application/xml", "text/xml"} or media_type.endswith("+xml"):
        return "einvoice"
    if media_type.startswith("image/"):
        return "image"
    return "other"


class InvoiceDocumentSnapshot(BaseModel):
    """One stored document kept as an invoice's source: its file name alone, what it is, and when it was stored."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    attachment_id: Hex64Str
    #: The name of the file the document was read from, without its folder;
    #: absent when the document did not come from a local file.
    name: NonEmptyStr | None
    media_type: NonEmptyStr
    #: What the document is, read from ``media_type``.
    format: InvoiceDocumentFormat
    #: When the document was stored, as an aware instant.
    added_at: datetime

    @model_validator(mode="after")
    def _bare_name(self) -> Self:
        if self.name is not None and not _is_bare_file_name(self.name):
            raise ValueError("an invoice document is named by its file name alone")
        return self

    @classmethod
    def from_attachment(cls, attachment: Attachment) -> Self:
        """Copy the document's identity, file name and media type from its manifest."""
        media_type = normalize_media_type(attachment.mime_type)
        return cls(
            attachment_id=attachment.attachment_id,
            name=_document_file_name(attachment),
            media_type=media_type,
            format=_document_format(media_type),
            added_at=attachment.captured_at,
        )


class InvoiceDocumentIndex:
    """Each invoice's stored documents, gathered from the manifests in one pass."""

    __slots__ = ("_documents",)

    def __init__(self, documents: Mapping[str, tuple[InvoiceDocumentSnapshot, ...]]) -> None:
        """Hold an already ordered invoice-to-documents mapping."""
        self._documents: Mapping[str, tuple[InvoiceDocumentSnapshot, ...]] = MappingProxyType(dict(documents))

    @classmethod
    def from_manifests(cls, manifests: Iterable[Attachment]) -> Self:
        """Index every manifest by each invoice it records, ordered by attachment id."""
        gathered: dict[str, list[InvoiceDocumentSnapshot]] = {}
        for manifest in manifests:
            if not manifest.linked_invoice_ids:
                continue
            document = InvoiceDocumentSnapshot.from_attachment(manifest)
            for invoice_id in manifest.linked_invoice_ids:
                gathered.setdefault(invoice_id, []).append(document)
        return cls(
            {
                invoice_id: tuple(sorted(documents, key=lambda document: document.attachment_id))
                for invoice_id, documents in gathered.items()
            }
        )

    @classmethod
    def read(cls, reader: InvoiceDocumentManifestReader, invoice_ids: Collection[str]) -> Self:
        """Read by key the manifests recording ``invoice_ids`` and index them for those invoices alone."""
        wanted = frozenset(invoice_ids)
        if not wanted:
            return cls({})
        gathered = cls.from_manifests(reader.manifests_linked_to(wanted))._documents
        return cls({invoice_id: documents for invoice_id, documents in gathered.items() if invoice_id in wanted})

    def of(self, invoice_id: str) -> tuple[InvoiceDocumentSnapshot, ...]:
        """The documents kept for ``invoice_id``; empty when the records hold none."""
        return self._documents.get(invoice_id, ())

    def with_corrected_invoice(self, old_id: str, new_id: str) -> InvoiceDocumentIndex:
        """Project the additional document anchors a guarded correction will commit."""
        if old_id == new_id:
            return self
        by_digest = {item.attachment_id: item for item in (*self.of(old_id), *self.of(new_id))}
        return InvoiceDocumentIndex(
            {**self._documents, new_id: tuple(by_digest[digest] for digest in sorted(by_digest))}
        )


class InvoiceLinkedMovementSnapshot(BaseModel):
    """One movement linked to an invoice: its day, concept and amount, and whether it counts as payment."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: TransactionId
    #: The day the movement counts for: its value date, else the day it was booked.
    date: date
    description: str
    #: The movement's amount, a magnitude; its flow is ``direction``.
    amount: PublicDecimal
    currency: str
    direction: TransactionDirection
    #: Why the movement adds nothing to what the links pay; ``None`` when it counts.
    uncounted: UncountedCause | None


class InvoiceLinkedPaymentSnapshot(BaseModel):
    """What the movements linked to an invoice pay of it, beside the payment status the person stored.

    The invoice's served ``payment_status`` already states what the coverage
    supports. ``offer`` is the status it supports and the invoice does not
    state, which is left to the person for an invoice whose devengo rests on
    its collection; a surface offers it as an explicit correction, written
    through the invoice update with its event.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    #: The invoice's share of the counted movements: in its own currency, or in EUR when ``in_eur``.
    covered: PublicDecimal
    coverage: PaymentCoverage
    offer: PaymentStatus | None
    #: Every linked movement found, oldest first.
    movements: tuple[InvoiceLinkedMovementSnapshot, ...]
    #: Linked ids no stored movement carries.
    missing: tuple[TransactionId, ...]
    #: Whether ``covered`` is stated in EUR because a movement is in another currency than its invoice.
    in_eur: bool = False
    #: Across currencies, a whole coverage's EUR difference between the movements and
    #: the invoice at its stamped rate: an exchange gain when positive, a loss when negative.
    exchange_difference_eur: PublicDecimal | None = None
    #: The other invoices a linked movement also pays; the payment is shared among
    #: them, oldest invoice first, so it is not counted whole against each.
    shared_with: tuple[InvoiceId, ...] = ()

    @classmethod
    def from_linked_payment(cls, found: LinkedPayment, *, status: PaymentStatus) -> Self:
        """Copy the domain reading beside the served ``status``, each movement by its day, concept and amount."""
        return cls(
            covered=_decimal(found.covered),
            coverage=found.coverage,
            offer=None if found.offer is status else found.offer,
            movements=tuple(
                InvoiceLinkedMovementSnapshot(
                    transaction_id=each.transaction.transaction_id,
                    date=payment_date(each.transaction),
                    description=each.transaction.raw.description,
                    amount=_decimal(each.transaction.raw.amount),
                    currency=each.transaction.raw.currency,
                    direction=each.transaction.direction,
                    uncounted=each.uncounted,
                )
                for each in found.movements
            ),
            missing=found.missing,
            in_eur=found.in_eur,
            exchange_difference_eur=_optional_decimal(found.exchange_difference_eur),
            shared_with=found.shared_with,
        )


type PaymentReferenceState = Literal["found", "missing", "unread"]
"""Whether the movement a payment reference names was found among the profile's movements.

``missing``: no stored movement carries the id any longer. ``unread``: the
snapshot was built without the movements, as a write's readback is.
"""


class InvoiceReferencedMovementSnapshot(BaseModel):
    """The movement an invoice's payment reference names: its day, concept and amount."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    #: The day the movement counts for: its value date, else the day it was booked.
    date: date
    description: str
    #: The movement's amount, a magnitude; its flow is ``direction``.
    amount: PublicDecimal
    currency: str
    direction: TransactionDirection


class InvoicePaymentReferenceSnapshot(BaseModel):
    """The movement the person named as the one that paid the invoice.

    ``transaction_id`` is the stored reference, served so a surface can send it
    back unchanged or compare a choice with it; a surface shows the movement in
    words, never the id. ``movement`` is set exactly when ``state`` is ``found``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    transaction_id: TransactionId
    state: PaymentReferenceState
    movement: InvoiceReferencedMovementSnapshot | None

    @model_validator(mode="after")
    def _movement_when_found(self) -> Self:
        if (self.state == "found") != (self.movement is not None):
            raise ValueError("a payment reference carries its movement exactly when it was found")
        return self

    @classmethod
    def resolve(cls, payment_id: str, transactions: Mapping[str, Transaction] | None) -> Self:
        """Name the movement ``payment_id`` refers to among ``transactions``; ``None`` means they were not read."""
        if transactions is None:
            return cls(transaction_id=payment_id, state="unread", movement=None)
        found = transactions.get(payment_id)
        if found is None:
            return cls(transaction_id=payment_id, state="missing", movement=None)
        return cls(
            transaction_id=payment_id,
            state="found",
            movement=InvoiceReferencedMovementSnapshot(
                date=payment_date(found),
                description=found.raw.description,
                amount=_decimal(found.raw.amount),
                currency=found.raw.currency,
                direction=found.direction,
            ),
        )


class CatalogueInvoiceSnapshot(BaseModel):
    """The existing catalogue readback fields, excluding full source paths."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    invoice_id: InvoiceId
    bucket_id: BucketId | None
    kind: InvoiceKind
    invoice_number: NonEmptyStr
    issued_at: date
    counterparty_name: NonEmptyStr
    counterparty_tax_id: TaxIdIdentityToken | None
    counterparty_country: CountryCodeAlpha2
    base_total: PublicDecimal
    iva_total: PublicDecimal
    grand_total: PublicDecimal
    currency: str
    payment_status: PaymentStatus
    linked_transaction_ids: tuple[TransactionId, ...]
    source_filename: NonEmptyStr | None
    source_sha256: Hex64Str | None
    source_row_index: PositiveInt | None
    notes: str
    retention_rate: PublicDecimal | None
    retention_amount: PublicDecimal | None
    recargo_amount: PublicDecimal | None
    operation_type: IntracomOperationType | None
    lines: tuple[InvoiceLineSnapshot, ...]
    invoice_class: str
    series: str | None
    operation_date: date | None
    operation_date_role: str | None
    iva_category: str | None
    dispatch_member_state: str | None = None
    rectifies_invoice_number: str | None
    #: The facts a factura rectificativa states, served as the stable tokens
    #: the registry declares. A surface renders the words for a token it is
    #: served; it holds no cause, method or direction list of its own.
    rectification_method: str | None
    rectification_cause: str | None
    rectification_direction: str | None
    document_received_on: date | None
    #: The elections and the attestation the law leaves the taxpayer, served as
    #: the stable tokens the record holds and each elected period in its
    #: canonical ``"YYYY <code>"`` display form. A surface renders what it is
    #: served; it holds no route list and no window of its own.
    issuer_increase_election: str | None
    issuer_minoracion_election: str | None
    issuer_minoracion_regularisation_period: str | None
    recipient_increase_period: str | None
    art_80_tres_obligations_attested: bool | None
    exercised_deduction_period: str | None
    fx_rate: PublicDecimal | None
    fx_rate_date: date | None
    fx_rate_source: NonEmptyStr | None
    base_total_eur: PublicDecimal | None
    iva_total_eur: PublicDecimal | None
    grand_total_eur: PublicDecimal | None
    referencia_catastral: str | None
    #: The cash the invoice settles for: its total less the retención withheld at source.
    settlement_amount: PublicDecimal
    #: The stored documents kept as this invoice's source, ordered by attachment id.
    documents: tuple[InvoiceDocumentSnapshot, ...]
    #: What the linked movements pay. Served by the catalogue reads, which read
    #: the movements; ``None`` on a write's readback, which does not.
    linked_payment: InvoiceLinkedPaymentSnapshot | None = None
    #: The movement the person named as the payment, resolved among the
    #: movements the read was given; ``None`` when no reference is stored.
    payment_reference: InvoicePaymentReferenceSnapshot | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _require_snapshot_amounts(self)
        _require_snapshot_classification_and_source(self)
        return self

    @classmethod
    def from_invoice(
        cls,
        invoice: Invoice,
        *,
        documents: InvoiceDocumentIndex,
        transactions: Mapping[str, Transaction] | None = None,
        sharing: Mapping[str, Invoice] | None = None,
        authority: GovernedFactSource,
    ) -> Self:
        """Copy the existing list/view surface and the invoice's stored documents without forwarding the aggregate.

        ``documents`` is required so that no reader serves an invoice as having
        no document merely because it did not look. ``transactions`` is the
        profile's movement catalogue; given, the snapshot says what the linked
        movements pay, and omitted it says nothing about payment by links.
        ``sharing`` holds the other invoices those movements also pay, with
        their movements among ``transactions``, so a shared payment is shared out.
        ``payment_status`` is then the status those movements support where the
        stored one says less.
        """
        provenance = invoice.provenance
        payment = (
            None
            if transactions is None
            else linked_payment(invoice, transactions, authority=authority, sharing=sharing)
        )
        status = (
            invoice.payment_status
            if payment is None
            else supported_payment_status(invoice, payment, authority=authority)
        )
        return cls(
            invoice_id=invoice.invoice_id,
            bucket_id=invoice.bucket_id,
            kind=invoice.kind,
            invoice_number=invoice.invoice_number,
            issued_at=invoice.issued_at,
            counterparty_name=invoice.counterparty_name,
            counterparty_tax_id=invoice.counterparty_tax_id,
            counterparty_country=invoice.counterparty_country,
            base_total=_decimal(invoice.base_total),
            iva_total=_decimal(invoice.iva_total),
            grand_total=_decimal(invoice.grand_total),
            currency=invoice.currency,
            payment_status=status,
            linked_transaction_ids=invoice.linked_transaction_ids,
            source_filename=provenance.source_path.name if provenance is not None else None,
            source_sha256=provenance.source_sha256 if provenance is not None else None,
            source_row_index=provenance.source_row_index if provenance is not None else None,
            notes=invoice.notes,
            retention_rate=_optional_decimal(invoice.retention_rate),
            retention_amount=_optional_decimal(invoice.retention_amount),
            recargo_amount=_optional_decimal(invoice.recargo_amount),
            operation_type=invoice.operation_type,
            lines=tuple(InvoiceLineSnapshot.from_line(line) for line in invoice.lines),
            invoice_class=str(invoice.invoice_class),
            series=invoice.series,
            operation_date=invoice.operation_date,
            operation_date_role=str(invoice.operation_date_role) if invoice.operation_date_role is not None else None,
            iva_category=str(invoice.iva_category) if invoice.iva_category is not None else None,
            dispatch_member_state=str(invoice.dispatch_member_state)
            if invoice.dispatch_member_state is not None
            else None,
            rectifies_invoice_number=invoice.rectifies_invoice_number,
            rectification_method=(
                str(invoice.rectification_method) if invoice.rectification_method is not None else None
            ),
            rectification_cause=str(invoice.rectification_cause) if invoice.rectification_cause is not None else None,
            rectification_direction=(
                str(invoice.rectification_direction) if invoice.rectification_direction is not None else None
            ),
            document_received_on=invoice.document_received_on,
            issuer_increase_election=(
                str(invoice.issuer_increase_election) if invoice.issuer_increase_election is not None else None
            ),
            issuer_minoracion_election=(
                str(invoice.issuer_minoracion_election) if invoice.issuer_minoracion_election is not None else None
            ),
            issuer_minoracion_regularisation_period=_displayed_period(
                invoice.issuer_minoracion_regularisation_period,
            ),
            recipient_increase_period=_displayed_period(invoice.recipient_increase_period),
            art_80_tres_obligations_attested=invoice.art_80_tres_obligations_attested,
            exercised_deduction_period=_displayed_period(invoice.exercised_deduction_period),
            fx_rate=_optional_decimal(invoice.fx_rate),
            fx_rate_date=invoice.fx_rate_date,
            fx_rate_source=invoice.fx_rate_source,
            base_total_eur=_optional_decimal(invoice.base_total_eur),
            iva_total_eur=_optional_decimal(invoice.iva_total_eur),
            grand_total_eur=_optional_decimal(invoice.grand_total_eur),
            referencia_catastral=(
                invoice.business_premises_lease.referencia_catastral
                if invoice.business_premises_lease is not None
                else None
            ),
            settlement_amount=_decimal(invoice_settlement(invoice, authority=authority)),
            documents=documents.of(invoice.invoice_id),
            linked_payment=(
                None if payment is None else InvoiceLinkedPaymentSnapshot.from_linked_payment(payment, status=status)
            ),
            payment_reference=(
                None
                if invoice.payment_id is None
                else InvoicePaymentReferenceSnapshot.resolve(invoice.payment_id, transactions)
            ),
        )


def _require_snapshot_amounts(snapshot: CatalogueInvoiceSnapshot) -> None:
    if not snapshot.lines or not all(
        _bounded_decimal(value)
        for value in (
            snapshot.base_total,
            snapshot.iva_total,
            snapshot.grand_total,
            snapshot.retention_rate,
            snapshot.retention_amount,
            snapshot.recargo_amount,
            snapshot.base_total_eur,
            snapshot.iva_total_eur,
            snapshot.grand_total_eur,
        )
    ):
        raise ValueError("invoice snapshot has invalid disclosed values")


def _require_snapshot_classification_and_source(snapshot: CatalogueInvoiceSnapshot) -> None:
    if (
        not _bounded_decimal(snapshot.fx_rate, positive=True)
        or not snapshot.invoice_class
        or normalise_iso_4217_currency(snapshot.currency) != snapshot.currency
        or (snapshot.source_filename is not None and not _is_bare_file_name(snapshot.source_filename))
        or len({document.attachment_id for document in snapshot.documents}) != len(snapshot.documents)
    ):
        raise ValueError("invoice snapshot has invalid disclosed values")


__all__ = [
    "CatalogueInvoiceSnapshot",
    "InvoiceDocumentFormat",
    "InvoiceDocumentIndex",
    "InvoiceDocumentSnapshot",
    "InvoiceLineSnapshot",
    "InvoiceLinkedMovementSnapshot",
    "InvoiceLinkedPaymentSnapshot",
    "InvoicePaymentReferenceSnapshot",
    "InvoiceReferencedMovementSnapshot",
    "PaymentReferenceState",
]
