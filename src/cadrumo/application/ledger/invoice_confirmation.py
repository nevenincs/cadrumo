"""Confirming a reviewed invoice draft into a persisted catalogue record.

The non-interactive CONFIRM step that closes the review loop: it re-runs the
on-host extraction through
:func:`~application.ledger.invoice_draft_extraction.extract_invoice_draft_from_evidence`,
applies any operator-supplied field overrides (extraction is best-effort, so
every field may be corrected), and delegates the actual write to
:func:`~application.invoices.catalogue_creation.create_catalogue_invoice` -- the sole sanctioned
:class:`~domain.invoices.models.Invoice` writer (``aeat-architecture-boundaries``).
This module never writes the :class:`InvoiceCatalogue` itself.

The confirm runs in three stages, each a function of its own so the guards
cannot be reordered by accident:

**Prepare.** Re-read the document, stamp a direction contradiction as an
ordinary resolvable finding, resolve the review gate's blockers, and resolve
both parties' establishment. **Build.** Resolve every persisted field from the
operator's statement layered over the reading, through the guards in
:mod:`~application.ledger.confirm_party_identity` and the resolvers in
:mod:`~application.ledger.confirmed_field_resolution`. **Persist.** Apply the
idempotency guards, link the evidence, and write the confirmation record.

Idempotent-guarded (``aeat-cli-contract``). Two distinct identities are checked,
in that order, and the order matters: DOCUMENT identity first -- the attachment
address is the SHA-256 of the bytes, so it answers "has this document already
been turned into a record" exactly -- then invoice identity, which folds only
the six resolved fields and therefore cannot answer it. A retry resolving every
compared field identically returns the existing invoice unchanged; a re-confirm
of one document that DIFFERS refuses, naming the divergent fields, rather than
minting a second catalogue record that would aggregate twice into Modelo 303,
347 and 390.

Confirming also auto-links the source evidence to the resulting invoice:
:func:`~domain.attachments.service.link_attachment_invoice` appends the invoice's id
to the backing :class:`~domain.attachments.models.Attachment`'s
:attr:`~domain.attachments.models.Attachment.linked_invoice_ids`, closing the
provenance loop in both directions. The link is re-asserted on a guarded no-op
confirm too, so a re-confirm never regresses a provenance link that was never
wired for older evidence, and the append itself is idempotent.

See Also:
    :func:`~application.ledger.invoice_draft_extraction.extract_invoice_draft_from_evidence`
        The reading stage this confirm re-runs.
    :func:`~application.ledger.evidence_draft.printed_total_discrepancy`
        The printed-versus-recorded cross-check carried on every result.
    :class:`~application.ledger.confirmation_record.InvoiceConfirmationRecord`
        The durable account of who confirmed what, written by every confirm.
    :func:`~application.invoices.catalogue_creation.create_catalogue_invoice`
        Sole sanctioned writer for the resulting catalogue invoice.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal, NamedTuple, NoReturn

from pydantic import BaseModel, ValidationError

from ...core.aggregation import IntracomOperationType
from ...core.config import Settings, load_settings
from ...core.draft_discrepancy import DraftDiscrepancyKind, DraftFindingWording
from ...core.hashing import canonical_json_bytes, sha256_hex
from ...core.hex import Hex16Str
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.dates import parse_iso8601_date
from ...domain.attachments.errors import AttachmentNotFoundError
from ...domain.attachments.protocols import AttachmentStoreProtocol
from ...domain.attachments.service import link_attachment_invoice
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.invoice_legal_classification import resolve_invoice_legal_classification_catalogue
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.duplicates import likely_duplicate_invoice
from ...domain.invoices.enums import InvoiceClass
from ...domain.invoices.errors import InvoiceRetentionFigureError, InvoiceValidationError
from ...domain.invoices.models import Invoice
from ...domain.iva.schema import EUMemberState, InvoiceKind, IvaCategory
from ...domain.iva.supply_nature import SupplyNature
from ..invoices.catalogue_creation import build_catalogue_invoice, create_catalogue_invoice
from ..invoices.catalogue_creation_ports import CatalogueCreationPorts
from .confirm_establishment import ConfirmedEstablishment, resolve_confirmed_establishment
from .confirm_party_identity import (
    agreed_counterparty_tax_id,
    refuse_a_counterparty_that_is_the_filer,
    refuse_an_issued_document_the_filer_did_not_issue,
)
from .confirmed_field_resolution import (
    confirmed_counterparty_name,
    confirmed_currency,
    confirmed_lines_from_the_document,
    confirmed_retention,
    operator_restated_the_amounts,
    operator_value_or_reading,
    rate_tier_the_document_charged,
    refuse_an_absent_confirmed_field,
    resolve_confirmed_invoice_date,
    resolve_invoice_class,
)
from .counterparty_establishment_ports import CounterpartyEstablishmentRepositoryProtocol
from .evidence import PurchaseInvoiceEvidencePatch, PurchaseInvoiceEvidenceService
from .evidence_draft import (
    PrintedTotalDiscrepancy,
    RetentionReadingDiscrepancy,
    counterparty_draft_side,
    printed_total_discrepancy,
    retention_reading_discrepancy,
)
from .evidence_ports import LedgerEvidencePorts
from .evidence_reference import find_bytes_bearing_evidence_record, refuse_reference_without_document_bytes
from .invoice_confirmation_ports import InvoiceConfirmationPorts
from .invoice_draft_extraction import extract_invoice_draft_from_evidence
from .invoice_draft_extraction_ports import InvoiceDraftExtractionPorts
from .invoice_draft_records import DraftDiscrepancyFinding, FieldProvenance, FindingWords, InvoiceDraft

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.iva.regime_legend import RegimeLegend
    from .confirmation_gate import ConfirmationBlocker, FindingResolution
    from .confirmation_record import InvoiceConfirmationRecord

__all__ = [
    "InvoiceConfirmationResult",
    "InvoiceEvidenceReviewChangedError",
    "PreparedInvoiceConfirmation",
    "invoice_draft_review_sha256",
    "persist_prepared_invoice_confirmation",
    "prepare_invoice_confirmation_from_evidence",
]


class InvoiceEvidenceReviewChangedError(InvoiceValidationError):
    """The raw source or complete draft differs from the operator's review."""

    def __init__(self, part: Literal["source", "draft"]) -> None:
        """Retain the changed part while directing a fresh extract and review."""
        self.part = part
        super().__init__(
            "The evidence bytes changed since review; extract and review the current document before confirming"
            if part == "source"
            else "The invoice reading changed since review; extract and review the current draft before confirming"
        )


class InvoiceConfirmationResult(BaseModel):
    """Outcome of confirming a reviewed :class:`InvoiceDraft` into an :class:`Invoice`.

    Attributes:
        invoice: The persisted (or already-existing, on a guarded no-op)
            :class:`~domain.invoices.models.Invoice`.
        draft: The re-run on-host extraction the confirmation was based on
            (before overrides were applied), kept so the operator can see what
            was actually read from the document versus what they overrode.
        created: ``True`` when this call minted a new catalogue row;
            ``False`` when an invoice with the identical derived identity
            already existed and this call returned it unchanged (the guarded
            idempotent-retry no-op).
        retention_discrepancy: Set when the document reads a withheld figure the
            invoice on record does not hold, which re-confirming an invoice confirmed
            before retention was read reports rather than writes.
        likely_duplicate_invoice_id: Another stored invoice this one may already
            be, by the rule ``ledger.invoice.duplicate`` answers. Reported and never
            refused: the person may have chosen to confirm anyway.
        total_discrepancy: Set when the document's printed total disagrees with
            the derived total now on record -- see
            :class:`PrintedTotalDiscrepancy` for why that is always worth
            surfacing. ``None`` when they agree or no total was readable. The
            field rides the RESULT rather than being recomputed by each caller
            so a consumer cannot silently omit the check.
        confirmation_id: Derived address of the persisted
            :class:`~application.ledger.confirmation_record.InvoiceConfirmationRecord` this confirm
            wrote -- who confirmed, when, which fields they asserted values for
            with the prior value and origin retained, which findings they
            answered and how, and the evidence and transcription content
            addresses it was taken against. The id rather than the record
            itself: the record is the durable answer and lives in the encrypted
            store, and a copy riding a transient result is a second account of
            one decision that can disagree with the first.
        establishment: Both parties' IVA territories as this confirm resolved
            them -- the counterparty's through the evidence ladder, the filer's
            own from their profile -- beside the classification criteria they
            were carried into and every territorial question left open. ``None``
            only where the resolution was not attempted. A resolved territory
            rides the RESULT rather than being recomputed per consumer for the
            same reason the printed-total discrepancy does: a second derivation
            is a second answer, and the two can disagree about a filing.
        confirmed_provenance: The draft's envelopes with every operator-asserted
            field re-stamped :attr:`~core.field_origin.FieldOrigin.OPERATOR`. Carried BESIDE
            ``draft`` rather than replacing its envelopes, because a correction
            is an assertion and not an edit: ``draft.provenance`` stays the
            document's own account of itself, this is the confirmed view, and
            the confirmation record holds the pairing of the two.
    """

    model_config = STRICT_FROZEN_CONFIG

    invoice: Invoice
    draft: InvoiceDraft
    created: bool
    total_discrepancy: PrintedTotalDiscrepancy | None = None
    retention_discrepancy: RetentionReadingDiscrepancy | None = None
    likely_duplicate_invoice_id: str | None = None
    confirmation_id: Hex16Str | None = None
    confirmed_provenance: tuple[FieldProvenance, ...] = ()
    establishment: ConfirmedEstablishment | None = None


def with_direction_contradiction(draft: InvoiceDraft, *, kind: InvoiceKind) -> InvoiceDraft:
    """Return *draft* carrying a finding when the document contradicts *kind*.

    The consuming half of :func:`derive_invoice_kind_from_filer_role`. The
    reading stage asks which party's block prints the filer's own identifier and
    stamps the answer as a SUGGESTION; the operator states the direction on the
    confirm verb. Only here are both in hand, which is why the comparison lives
    at this boundary rather than on the reading path.

    Stamped as an ordinary :class:`DraftDiscrepancyFinding` rather than raised,
    and that is the ruling rather than an implementation convenience. Every
    discrepancy kind maps to a
    :class:`~core.confirmation_gate.ConfirmationBlockReason`, so the disagreement becomes a
    resolvable blocker the operator answers per-document with a stated reason --
    which is the right shape for a conflict between two honest readings. A
    refusal would leave an operator who is RIGHT, and a document whose layout
    misleads the derivation, with no way through at all.

    Silent when the document settled nothing. A derivation that reports
    ``None`` did not disagree with the operator; it declined to answer, and
    treating that as agreement or as conflict would both be inventions.

    Args:
        draft: The re-read draft, carrying the derivation's suggestion.
        kind: The direction the operator stated on the verb.

    Returns:
        The draft unchanged when the document settled nothing or agrees, or a
        copy carrying one additional
        :attr:`~core.draft_discrepancy.DraftDiscrepancyKind.DIRECTION_CONTRADICTED` finding.
    """
    suggested = draft.suggested_kind
    if suggested is None or suggested is kind:
        return draft
    return draft.model_copy(
        update={
            "discrepancies": (
                *draft.discrepancies,
                DraftDiscrepancyFinding(
                    kind=DraftDiscrepancyKind.DIRECTION_CONTRADICTED,
                    field="suggested_kind",
                    words=FindingWords.of(
                        DraftFindingWording.DOCUMENT_ISSUED_CONFIRMED_RECEIVED
                        if suggested is InvoiceKind.ISSUED
                        else DraftFindingWording.DOCUMENT_RECEIVED_CONFIRMED_ISSUED
                    ),
                ),
            ),
        },
    )


# The fields a confirm does not author. Everything else on `Invoice` is written
# from the confirm's own resolved inputs, so a re-confirm that differs on any of
# them is a different statement about the document and must not be absorbed as a
# no-op (`aeat-cli-contract`: the match compares EVERY persisted field).
#
# Each exclusion is a field some LATER verb owns: the payment lifecycle stamps
# the first three, the ledger cross-reference the fourth, and the repository the
# record stamps. Comparing them would make an ordinary paid invoice refuse its
# own re-confirm. The set is named rather than inlined, and the comparison is
# derived from `Invoice.model_fields`, so a field added to the model joins the
# match automatically instead of silently falling outside it.
_INVOICE_FIELDS_A_CONFIRM_DOES_NOT_AUTHOR: Final = frozenset(
    {
        "created_at",
        "linked_transaction_ids",
        "payment_id",
        "payment_status",
        "updated_at",
    },
)


def _fields_a_reconfirm_would_change(candidate: Invoice, stored: Invoice) -> tuple[str, ...]:
    """Return every persisted field on which *candidate* disagrees with *stored*.

    Derived from the model rather than a hand-listed field set: the failure this
    exists to prevent is a match that omits a field, and a hand-listed set is
    exactly how that omission arrives. A new :class:`~domain.invoices.models.Invoice`
    field is compared the moment it is declared.
    """
    compared = candidate.model_dump(mode="json")
    against = stored.model_dump(mode="json")
    field_names = tuple(Invoice.model_fields)

    def differs(name: str) -> bool:
        # A figure compares by value: a printed 150.00 and a stated 150 are one
        # amount, and only their serialised text differs.
        new, old = getattr(candidate, name), getattr(stored, name)
        if isinstance(new, Decimal) and isinstance(old, Decimal):
            return bool(new != old)
        return bool(compared.get(name) != against.get(name))

    return tuple(
        sorted(name for name in field_names if name not in _INVOICE_FIELDS_A_CONFIRM_DOES_NOT_AUTHOR and differs(name)),
    )


def _only_a_reading_the_record_predates(
    divergent: tuple[str, ...],
    *,
    stored: Invoice,
    overrides: Mapping[str, object | None],
) -> bool:
    """Return whether a re-confirm differs only by a retention nobody stated.

    An invoice confirmed before retention was read holds none, so re-confirming its
    document resolves a figure the record never had. That is not a different statement
    about the document, so it does not refuse, and it is not a correction either, so
    it does not write: the stored invoice comes back unchanged and the result reports
    the reading. A retention stated here still refuses, because that one is a
    correction and the catalogue update owns it.
    """
    return (
        set(divergent) <= {"retention_amount", "retention_rate"}
        and stored.retention_rate is None
        and stored.retention_amount is None
        and overrides.get("retencion_rate") is None
        and overrides.get("retencion_amount") is None
    )


def written_confirmation_record(
    *,
    bucket_id: str,
    invoice_id: str,
    evidence_id: str | None,
    attachment_id: str,
    draft: InvoiceDraft,
    confirmed_by: str,
    overrides: Mapping[str, object | None],
    blockers: tuple[ConfirmationBlocker, ...],
    resolutions: Sequence[FindingResolution],
    settings: Settings,
    evidence_ports: LedgerEvidencePorts,
) -> InvoiceConfirmationRecord:
    """Build and persist the confirmation record for one confirmed invoice.

    Shared by the minting path and the guarded idempotent retry so both record
    the same provenance. A retry that skipped this would leave the second
    operator's assertion unrecorded while the first one's stood, which is the
    provenance regression the guard exists to prevent.
    """
    from .confirmation_record import build_confirmation_record, write_confirmation_record

    return write_confirmation_record(
        record=build_confirmation_record(
            bucket_id=bucket_id,
            invoice_id=invoice_id,
            evidence_reference=evidence_id or attachment_id,
            evidence_sha256=_evidence_content_address(
                bucket_id=bucket_id,
                evidence_id=evidence_id,
                evidence_ports=evidence_ports,
            ),
            draft=draft,
            extractor=_confirmed_extractor(draft),
            confirmed_by=confirmed_by,
            overrides=overrides,
            blockers=blockers,
            resolutions=resolutions,
        ),
        settings=settings,
    )


def _confirmed_extractor(draft: InvoiceDraft) -> str:
    """Return which reading lane produced *draft*, for the confirmation record.

    Read off the origins the draft's own envelopes carry rather than passed in
    by the caller: the caller does not know which lane ran, and a lane label a
    caller supplies is a claim rather than an observation. A draft carrying no
    envelope at all names the lane honestly as unrecorded instead of guessing
    the most likely one.
    """
    origins = sorted({envelope.origin.value for envelope in draft.provenance})
    return "+".join(origins) if origins else "unrecorded"


def record_confirmed_summary_on_evidence(
    *,
    bucket_id: str,
    evidence_id: str | None,
    invoice: Invoice,
    preparation: InvoiceConfirmationPreparation,
    evidence_ports: LedgerEvidencePorts,
) -> None:
    """Show the confirmed figures on the evidence record they were read from.

    The record's summary fields are what ``evidence view`` and ``evidence list``
    print, and nothing else fills them for a document read by extraction. A
    confirm taken against a bare attachment id has no record to update. The
    write is skipped when the record already states these figures, so a
    re-confirm adds no second audit event.
    """
    if evidence_id is None:
        return
    service = PurchaseInvoiceEvidenceService(ports=evidence_ports)
    record = find_bytes_bearing_evidence_record(
        evidence_id, evidence_records=service.find(bucket_id=bucket_id, evidence_id=evidence_id)
    )
    if record is None:
        return
    overridden_rate = preparation.operator_overrides.get("iva_rate")
    rate = overridden_rate if isinstance(overridden_rate, Decimal) else preparation.draft.iva_rate
    patch = PurchaseInvoiceEvidencePatch(
        supplier=invoice.counterparty_name if invoice.kind is InvoiceKind.RECEIVED else None,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice.issued_at.isoformat(),
        taxable_base=invoice.base_total,
        iva_rate=rate,
        iva_amount=invoice.iva_total,
    )
    changes = {
        field: value
        for field, value in patch.model_dump().items()
        if value is not None and getattr(record, field) != value
    }
    if changes:
        service.update(
            bucket_id=bucket_id,
            evidence_id=record.evidence_id,
            patch=PurchaseInvoiceEvidencePatch.model_validate(changes),
            actor="evidence-confirm",
        )


def _evidence_content_address(
    *,
    bucket_id: str,
    evidence_id: str | None,
    evidence_ports: LedgerEvidencePorts,
) -> str | None:
    """Return the content address of the confirmed evidence bytes, when known.

    Resolved from the ``purchase_invoice_evidence`` record's own
    ``source_sha256``. A confirm taken directly against an attachment id has no
    such record, and the address stays ``None`` rather than being invented from
    the id -- an id is a name for the bytes, not a fingerprint of them, and
    recording one as the other would let a later re-derivation believe it had
    proved something it never checked.
    """
    if evidence_id is None:
        return None
    record = find_bytes_bearing_evidence_record(
        evidence_id,
        evidence_records=PurchaseInvoiceEvidenceService(ports=evidence_ports).find(
            bucket_id=bucket_id, evidence_id=evidence_id
        ),
    )
    return record.source_sha256 if record is not None else None


def _resolve_evidence_attachment_id(
    *,
    bucket_id: str,
    evidence_id: str | None,
    attachment_id: str | None,
    evidence_ports: LedgerEvidencePorts,
) -> str:
    """Return the in-store ``attachment_id`` backing one evidence reference.

    Mirrors the exactly-one-of resolution
    :func:`~application.ledger.invoice_draft_extraction.extract_invoice_draft_from_evidence` already
    enforces (that call already ran, so the invariant holds here too): when
    *attachment_id* is supplied directly it is returned unchanged; when
    *evidence_id* is supplied, the linked ``purchase_invoice_evidence`` record's own
    :attr:`~._evidence.PurchaseInvoiceEvidence.attachment_id` is looked up, which is
    a required field and so always names an in-store byte home.

    Resolves the reference through the same
    :func:`~application.ledger.evidence_reference.find_bytes_bearing_evidence_record`
    the extraction path used, so the confirm step cannot decide the id belongs to a
    different space than the extraction did.
    """
    if attachment_id is not None:
        return attachment_id
    if evidence_id is None:
        # The caller admits exactly one of attachment_id / evidence_id; reaching
        # here with neither means that guard and this resolver disagree.
        raise InvoiceValidationError(
            "evidence reference resolution requires either an attachment id or an evidence id",
        )
    record = find_bytes_bearing_evidence_record(
        evidence_id,
        evidence_records=PurchaseInvoiceEvidenceService(ports=evidence_ports).find(
            bucket_id=bucket_id, evidence_id=evidence_id
        ),
    )
    if record is None:
        raise refuse_reference_without_document_bytes(evidence_id)
    return record.attachment_id


def _prior_invoices_this_document_minted(
    store: AttachmentStoreProtocol,
    *,
    attachment_id: str,
    catalogue: InvoiceCatalogue,
    candidate_invoice_id: str,
) -> tuple[Invoice, ...]:
    """Return the catalogue records this same document already minted, bar the candidate.

    Document identity, resolved BEFORE invoice identity. The invoice id folds
    only six resolved fields, so it cannot answer "has this document already
    been turned into a record" -- a re-confirm resolving any of the six
    differently hashes to a new id and mints a duplicate that inflates every
    downstream modelo aggregation. The attachment address answers it exactly: it
    is the SHA-256 of the bytes, and the manifest already records what this
    document minted.
    """
    return tuple(
        stored
        for invoice_id in _invoice_ids_this_document_already_minted(store, attachment_id=attachment_id)
        if invoice_id != candidate_invoice_id and (stored := catalogue.get(invoice_id)) is not None
    )


def _invoice_ids_this_document_already_minted(
    store: AttachmentStoreProtocol,
    *,
    attachment_id: str,
) -> tuple[str, ...]:
    """Return the invoices already minted from the document at *attachment_id*.

    Read off the attachment manifest's ``linked_invoice_ids``, which the confirm
    path itself writes through :func:`~domain.attachments.service.link_attachment_invoice`.
    No second index is introduced: the manifest already records the link, and the
    attachment id IS the SHA-256 of the document's bytes, so the identity is
    clock-free and the same file re-attached under a fresh evidence id resolves
    to the same address.

    A manifest that is not there yet answers "none": the document has certainly
    not been confirmed from a record that does not exist.
    """
    try:
        return store.load_manifest(attachment_id).linked_invoice_ids
    except AttachmentNotFoundError:
        return ()


def _refuse_a_divergent_reconfirm(
    *,
    candidate: Invoice,
    prior: Invoice,
    attachment_id: str,
) -> NoReturn:
    """Refuse a re-confirm of one document that does not match the record it made.

    Two shapes reach here and both are the same mistake. When the divergence is
    in one of the six fields the invoice id folds, the confirm would hash to a
    NEW id and mint a SECOND catalogue record from one document -- an operator
    correcting a mis-read number, a second reading lane rounding a total
    differently -- and both records then aggregate into Modelo 303, 347 and 390,
    which AEAT reconciles against the counterparty's own declaration. When the
    divergence is in any other field, the same-id guard would return the stored
    record and the correction would vanish with nothing surfaced, which is the
    worse of the two because nobody finds out.

    The refusal names the divergent fields rather than reporting a bare conflict,
    because the operator's next move depends entirely on which field moved: a
    corrected number means the stored record is wrong and should be removed, a
    different total means the two documents are not the same invoice.
    """
    divergent = _fields_a_reconfirm_would_change(candidate, prior)
    raise InvoiceValidationError(
        f"this document already confirmed invoice {prior.invoice_id} and this confirm differs on "
        f"{', '.join(divergent) or 'no compared field'}. Correct or remove the stored invoice rather "
        "than confirming the same document twice",
        translated_message="application.ledger.evidence.errors.document_already_confirmed",
        context={
            "attachment_id": attachment_id,
            "divergent_fields": ", ".join(divergent),
            "stored_invoice_id": prior.invoice_id,
        },
    )


class InvoiceConfirmationPreparation(NamedTuple):
    """Validated draft state carried from extraction to catalogue persistence."""

    settings: Settings
    draft: InvoiceDraft
    blockers: tuple[ConfirmationBlocker, ...]
    attachment_id: str
    establishment: ConfirmedEstablishment
    operator_overrides: dict[str, object | None]
    operator_restated_amounts: bool
    dispatch_member_state: EUMemberState | None = None


def prepare_invoice_confirmation(
    *,
    bucket_id: str,
    kind: InvoiceKind,
    evidence_id: str | None,
    attachment_id: str | None,
    counterparty_country: str,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    supply_nature: SupplyNature | None,
    iva_category: IvaCategory | None,
    dispatch_member_state: EUMemberState | None,
    settings: Settings | None,
    counterparty_establishment_repository: CounterpartyEstablishmentRepositoryProtocol,
    evidence_ports: LedgerEvidencePorts,
    resolutions: Sequence[FindingResolution],
    counterparty_tax_id: str | None,
    counterparty_name: str | None,
    invoice_number: str | None,
    invoice_date: date | None,
    currency: str | None,
    retention_rate: Decimal | None,
    retention_amount: Decimal | None,
    recargo_amount: Decimal | None,
    extraction_ports: InvoiceDraftExtractionPorts,
    operation: PinnedAuthorityOperation,
    legends: tuple[RegimeLegend, ...],
    operation_date: date | None = None,
    distance_sale_to_consumer: bool = False,
) -> InvoiceConfirmationPreparation:
    """Extract, gate, and resolve the document-side confirmation authorities."""
    from .confirmation_gate import resolved_blockers

    resolved_settings = settings or load_settings()
    draft = extract_invoice_draft_from_evidence(
        bucket_id=bucket_id,
        evidence_id=evidence_id,
        attachment_id=attachment_id,
        settings=resolved_settings,
        ports=extraction_ports,
        operation=operation,
        legends=legends,
    )
    # A contradiction is a normal blocker, so it must be stamped before the gate.
    draft = with_direction_contradiction(draft, kind=kind)
    blockers = resolved_blockers(draft=draft, resolutions=resolutions)
    resolved_attachment_id = _resolve_evidence_attachment_id(
        bucket_id=bucket_id,
        evidence_id=evidence_id,
        attachment_id=attachment_id,
        evidence_ports=evidence_ports,
    )
    counterparty_side = counterparty_draft_side(draft, kind=kind)
    operator_restated_amounts = operator_restated_the_amounts(
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
    )
    classification_date = operation_date or invoice_date or parse_iso8601_date(draft.invoice_date)
    establishment = resolve_confirmed_establishment(
        bucket_id=bucket_id,
        legends=legends,
        operation=operation,
        draft=draft,
        kind=kind,
        invoice_date=classification_date,
        rate_tier=rate_tier_the_document_charged(
            draft,
            invoice_date=classification_date,
            operator_restated_amounts=operator_restated_amounts,
            operation=operation,
        ),
        supply_nature=supply_nature,
        operator_category=iva_category,
        dispatch_member_state=dispatch_member_state,
        distance_sale_to_consumer=distance_sale_to_consumer,
        repository=counterparty_establishment_repository,
    )
    operator_overrides: dict[str, object | None] = {
        counterparty_side.tax_id_field: counterparty_tax_id,
        counterparty_side.name_field: counterparty_name,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "taxable_base": taxable_base,
        "iva_rate": iva_rate,
        "iva_amount": iva_amount,
        "currency": currency,
        "recargo_amount": recargo_amount,
        "retencion_rate": retention_rate,
        "retencion_amount": retention_amount,
        "dispatch_member_state": dispatch_member_state,
        "distance_sale_to_consumer": True if distance_sale_to_consumer else None,
    }
    return InvoiceConfirmationPreparation(
        settings=resolved_settings,
        draft=draft,
        blockers=blockers,
        attachment_id=resolved_attachment_id,
        establishment=establishment,
        operator_overrides=operator_overrides,
        operator_restated_amounts=operator_restated_amounts,
        dispatch_member_state=dispatch_member_state,
    )


def build_confirmed_invoice_candidate(
    *,
    bucket_id: str,
    kind: InvoiceKind,
    counterparty_country: str,
    counterparty_tax_id: str | None,
    counterparty_name: str | None,
    invoice_number: str | None,
    invoice_date: date | None,
    taxable_base: Decimal | None,
    iva_rate: Decimal | None,
    iva_amount: Decimal | None,
    currency: str | None,
    iva_category: IvaCategory | None,
    operation_type: IntracomOperationType | None,
    operation_date: date | None,
    retention_rate: Decimal | None,
    retention_amount: Decimal | None,
    recargo_amount: Decimal | None,
    invoice_class: InvoiceClass | None,
    supply_nature: SupplyNature | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    notes: str,
    catalogue_creation_ports: CatalogueCreationPorts,
    preparation: InvoiceConfirmationPreparation,
    operation: PinnedAuthorityOperation,
) -> Invoice:
    """Resolve operator/document fields and build the exact catalogue candidate."""
    draft = preparation.draft
    # This document-side contradiction is conclusive and needs only the
    # supplier identity.  It must run before resolving the counterparty side:
    # an issued confirmation selects the customer field, which a received
    # supplier invoice may legitimately omit.  Reporting that omission first
    # would hide the document's positive evidence that somebody else issued it.
    refuse_an_issued_document_the_filer_did_not_issue(
        kind=kind, extracted_supplier_tax_id=draft.supplier_tax_id, operation=operation
    )
    counterparty_side = counterparty_draft_side(draft, kind=kind)
    resolved_counterparty_tax_id = agreed_counterparty_tax_id(
        supplied=counterparty_tax_id,
        extracted=counterparty_side.tax_id,
        counterparty_country=counterparty_country,
    )
    if resolved_counterparty_tax_id is None:
        refuse_an_absent_confirmed_field(field="counterparty_tax_id")
    refuse_a_counterparty_that_is_the_filer(resolved_counterparty_tax_id, operation=operation)
    resolved_invoice_number = operator_value_or_reading(invoice_number, draft.invoice_number)
    if resolved_invoice_number is None:
        refuse_an_absent_confirmed_field(field="invoice_number")
    resolved_invoice_date = resolve_confirmed_invoice_date(invoice_date, draft)
    resolved_taxable_base = operator_value_or_reading(taxable_base, draft.taxable_base)
    if resolved_taxable_base is None:
        refuse_an_absent_confirmed_field(field="taxable_base")
    resolved_iva_rate = operator_value_or_reading(iva_rate, draft.iva_rate)
    resolved_currency = confirmed_currency(currency, draft.currency)
    resolved_counterparty_name = confirmed_counterparty_name(counterparty_name, counterparty_side.name)
    confirmed_lines = confirmed_lines_from_the_document(
        draft=draft,
        invoice_number=resolved_invoice_number,
        devengo_date=operation_date or resolved_invoice_date,
        taxable_base=resolved_taxable_base,
        iva_rate=resolved_iva_rate,
        iva_amount=iva_amount,
        operator_overrode_the_amounts=preparation.operator_restated_amounts,
        authority=operation,
    )
    resolved_recargo_amount = (
        recargo_amount
        if preparation.operator_restated_amounts
        else operator_value_or_reading(recargo_amount, draft.recargo_amount)
    )
    resolved_retention_rate, resolved_retention_amount = confirmed_retention(
        draft,
        stated_rate=retention_rate,
        stated_amount=retention_amount,
    )
    resolved_iva_category = operator_value_or_reading(iva_category, preparation.establishment.category.category)
    resolved_rectifies = operator_value_or_reading(rectifies_invoice_number, draft.rectifies_invoice_number)
    resolved_series = operator_value_or_reading(series, draft.invoice_series)
    resolved_invoice_class = resolve_invoice_class(
        draft,
        invoice_class=invoice_class,
        rectifies_invoice_number=resolved_rectifies,
        authority=operation,
    )
    try:
        return build_catalogue_invoice(
            bucket_id=bucket_id,
            kind=kind,
            counterparty_name=resolved_counterparty_name,
            counterparty_tax_id=resolved_counterparty_tax_id,
            counterparty_country=counterparty_country,
            invoice_number=resolved_invoice_number,
            issued_at=resolved_invoice_date,
            taxable_base=resolved_taxable_base if confirmed_lines is None else None,
            iva_rate=resolved_iva_rate if confirmed_lines is None else None,
            currency=resolved_currency,
            notes=notes,
            iva_category=resolved_iva_category,
            dispatch_member_state=preparation.dispatch_member_state,
            operation_type=operation_type,
            operation_date=operation_date,
            retention_rate=resolved_retention_rate,
            retention_amount=resolved_retention_amount,
            invoice_class=resolved_invoice_class,
            series=resolved_series,
            rectifies_invoice_number=resolved_rectifies,
            recargo_amount=resolved_recargo_amount,
            suplido_amount=draft.suplidos_amount,
            lines=confirmed_lines,
            rate_provider=catalogue_creation_ports.rate_provider,
            operation=operation,
        )
    except ValidationError as error:
        refusal = _retention_figure_refusal(error)
        if refusal is None:
            raise
        raise refusal from error


def _retention_figure_refusal(error: ValidationError) -> InvoiceRetentionFigureError | None:
    """Return the retention refusal an invoice's own validation raised, if that is what failed.

    The invoice validates inside a model, so the typed refusal reaches here wrapped
    in the validation error pydantic builds around it.
    """
    for detail in error.errors(include_url=False):
        cause = (detail.get("ctx") or {}).get("error")
        while isinstance(cause, BaseException):
            if isinstance(cause, InvoiceRetentionFigureError):
                return cause
            cause = cause.__cause__
    return None


def persist_confirmed_invoice(
    *,
    candidate: Invoice,
    preparation: InvoiceConfirmationPreparation,
    bucket_id: str,
    evidence_id: str | None,
    confirmed_by: str,
    resolutions: Sequence[FindingResolution],
    catalogue_creation_ports: CatalogueCreationPorts,
    invoice_confirmation_ports: InvoiceConfirmationPorts,
    evidence_ports: LedgerEvidencePorts,
) -> InvoiceConfirmationResult:
    """Apply idempotency, link evidence, and persist the confirmation record."""
    from .confirmation_record import re_stamped_provenance

    repository = catalogue_creation_ports.invoice_repository
    attachment_store = invoice_confirmation_ports.attachment_store

    def associate_document(invoice_id: str) -> None:
        associate = catalogue_creation_ports.associate_document
        if associate is None:
            link_attachment_invoice(attachment_store, attachment_id=preparation.attachment_id, invoice_id=invoice_id)
        else:
            associate(preparation.attachment_id, invoice_id)

    catalogue = repository.load()
    already_minted = _prior_invoices_this_document_minted(
        attachment_store,
        attachment_id=preparation.attachment_id,
        catalogue=catalogue,
        candidate_invoice_id=candidate.invoice_id,
    )
    if already_minted:
        _refuse_a_divergent_reconfirm(
            candidate=candidate,
            prior=already_minted[0],
            attachment_id=preparation.attachment_id,
        )
    # Asked before the candidate is stored, so a record is never its own duplicate.
    likely = likely_duplicate_invoice(
        (invoice for invoice_id, invoice in sorted(catalogue.invoices.items()) if invoice_id != candidate.invoice_id),
        kind=candidate.kind,
        invoice_number=candidate.invoice_number,
        counterparty_tax_id=candidate.counterparty_tax_id,
        invoice_date=candidate.issued_at,
        grand_total=candidate.grand_total,
    )
    likely_id = likely.invoice_id if likely is not None else None
    existing = catalogue.get(candidate.invoice_id)
    if existing is not None:
        divergent = _fields_a_reconfirm_would_change(candidate, existing)
        if divergent and not _only_a_reading_the_record_predates(
            divergent,
            stored=existing,
            overrides=preparation.operator_overrides,
        ):
            _refuse_a_divergent_reconfirm(
                candidate=candidate,
                prior=existing,
                attachment_id=preparation.attachment_id,
            )
        associate_document(existing.invoice_id)
        record_confirmed_summary_on_evidence(
            bucket_id=bucket_id,
            evidence_id=evidence_id,
            invoice=existing,
            preparation=preparation,
            evidence_ports=evidence_ports,
        )
        existing_record = written_confirmation_record(
            bucket_id=bucket_id,
            invoice_id=existing.invoice_id,
            evidence_id=evidence_id,
            attachment_id=preparation.attachment_id,
            draft=preparation.draft,
            confirmed_by=confirmed_by,
            overrides=preparation.operator_overrides,
            blockers=preparation.blockers,
            resolutions=resolutions,
            settings=preparation.settings,
            evidence_ports=evidence_ports,
        )
        return InvoiceConfirmationResult(
            invoice=existing,
            draft=preparation.draft,
            created=False,
            confirmation_id=existing_record.confirmation_id,
            confirmed_provenance=re_stamped_provenance(
                draft=preparation.draft,
                assertions=existing_record.assertions,
            ),
            total_discrepancy=printed_total_discrepancy(draft=preparation.draft, invoice=existing),
            retention_discrepancy=retention_reading_discrepancy(draft=preparation.draft, invoice=existing),
            likely_duplicate_invoice_id=likely_id,
            establishment=preparation.establishment,
        )
    result = create_catalogue_invoice(invoice=candidate, ports=catalogue_creation_ports)
    associate_document(result.invoice.invoice_id)
    record_confirmed_summary_on_evidence(
        bucket_id=bucket_id,
        evidence_id=evidence_id,
        invoice=result.invoice,
        preparation=preparation,
        evidence_ports=evidence_ports,
    )
    confirmation_record = written_confirmation_record(
        bucket_id=bucket_id,
        invoice_id=result.invoice.invoice_id,
        evidence_id=evidence_id,
        attachment_id=preparation.attachment_id,
        draft=preparation.draft,
        confirmed_by=confirmed_by,
        overrides=preparation.operator_overrides,
        blockers=preparation.blockers,
        resolutions=resolutions,
        settings=preparation.settings,
        evidence_ports=evidence_ports,
    )
    return InvoiceConfirmationResult(
        invoice=result.invoice,
        draft=preparation.draft,
        created=True,
        total_discrepancy=printed_total_discrepancy(draft=preparation.draft, invoice=result.invoice),
        retention_discrepancy=retention_reading_discrepancy(draft=preparation.draft, invoice=result.invoice),
        likely_duplicate_invoice_id=likely_id,
        confirmation_id=confirmation_record.confirmation_id,
        confirmed_provenance=re_stamped_provenance(
            draft=preparation.draft,
            assertions=confirmation_record.assertions,
        ),
        establishment=preparation.establishment,
    )


class PreparedInvoiceConfirmation(NamedTuple):
    """Validated in-memory confirmation, ready for the first durable write.

    The preparation is intentionally transient. A runtime worker can finish the
    potentially slow document read, check the reviewed source and draft, then
    enter write custody immediately before calling the persistence function.
    """

    candidate: Invoice
    preparation: InvoiceConfirmationPreparation
    bucket_id: str
    evidence_id: str | None
    resolutions: tuple[FindingResolution, ...]

    @property
    def draft(self) -> InvoiceDraft:
        """Return the actual re-read draft that will be recorded on confirm."""
        return self.preparation.draft

    @property
    def source_sha256(self) -> str:
        """Return the secure attachment's verified raw-byte content address."""
        return self.preparation.attachment_id


def invoice_draft_review_sha256(draft: InvoiceDraft) -> str:
    """Bind a review to every public draft fact, including structured class.

    The shared projection includes the structured invoice class kept in a
    private draft attribute. Hashing ``InvoiceDraft.model_dump`` directly would
    miss that fact and could accept a different document-class reading.
    """
    from .invoice_evidence_operation_dtos import InvoiceDraftProjectionV1

    projection = InvoiceDraftProjectionV1.from_draft(draft)
    return sha256_hex(canonical_json_bytes(projection.model_dump(mode="json")))


def prepare_invoice_confirmation_from_evidence(
    *,
    bucket_id: str,
    kind: InvoiceKind,
    counterparty_country: str,
    evidence_id: str | None = None,
    attachment_id: str | None = None,
    counterparty_tax_id: str | None = None,
    counterparty_name: str | None = None,
    invoice_number: str | None = None,
    invoice_date: date | None = None,
    taxable_base: Decimal | None = None,
    iva_rate: Decimal | None = None,
    currency: str | None = None,
    iva_amount: Decimal | None = None,
    iva_category: IvaCategory | None = None,
    operation_type: IntracomOperationType | None = None,
    operation_date: date | None = None,
    retention_rate: Decimal | None = None,
    retention_amount: Decimal | None = None,
    recargo_amount: Decimal | None = None,
    invoice_class: InvoiceClass | None = None,
    invoice_class_token: str | None = None,
    supply_nature: SupplyNature | None = None,
    dispatch_member_state: EUMemberState | None = None,
    distance_sale_to_consumer: bool = False,
    series: str | None = None,
    rectifies_invoice_number: str | None = None,
    notes: str = "",
    resolutions: Sequence[FindingResolution] = (),
    expected_source_sha256: str | None = None,
    expected_draft_review_sha256: str | None = None,
    settings: Settings | None = None,
    catalogue_creation_ports: CatalogueCreationPorts,
    counterparty_establishment_repository: CounterpartyEstablishmentRepositoryProtocol,
    evidence_ports: LedgerEvidencePorts,
    extraction_ports: InvoiceDraftExtractionPorts,
    operation: PinnedAuthorityOperation,
    legends: tuple[RegimeLegend, ...],
) -> PreparedInvoiceConfirmation:
    """Re-read, resolve and validate an invoice without a durable write."""
    preparation = prepare_invoice_confirmation(
        bucket_id=bucket_id,
        kind=kind,
        evidence_id=evidence_id,
        attachment_id=attachment_id,
        counterparty_country=counterparty_country,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        supply_nature=supply_nature,
        iva_category=iva_category,
        dispatch_member_state=dispatch_member_state,
        settings=settings,
        counterparty_establishment_repository=counterparty_establishment_repository,
        evidence_ports=evidence_ports,
        resolutions=resolutions,
        counterparty_tax_id=counterparty_tax_id,
        counterparty_name=counterparty_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        currency=currency,
        retention_rate=retention_rate,
        retention_amount=retention_amount,
        recargo_amount=recargo_amount,
        extraction_ports=extraction_ports,
        operation=operation,
        legends=legends,
        operation_date=operation_date,
        distance_sale_to_consumer=distance_sale_to_consumer,
    )
    if expected_source_sha256 is not None and preparation.attachment_id != expected_source_sha256:
        raise InvoiceEvidenceReviewChangedError("source")
    if (
        expected_draft_review_sha256 is not None
        and invoice_draft_review_sha256(preparation.draft) != expected_draft_review_sha256
    ):
        raise InvoiceEvidenceReviewChangedError("draft")
    if invoice_class_token is not None:
        if invoice_class is not None:
            raise InvoiceValidationError("invoice class was supplied through two inputs")
        classification_date = resolve_confirmed_invoice_date(invoice_date, preparation.draft)
        with validating_governed_facts(operation):
            invoice_class = resolve_invoice_legal_classification_catalogue(
                effective_date=classification_date, authority=operation
            ).require_invoice_class(invoice_class_token)
    candidate = build_confirmed_invoice_candidate(
        bucket_id=bucket_id,
        kind=kind,
        counterparty_country=counterparty_country,
        counterparty_tax_id=counterparty_tax_id,
        counterparty_name=counterparty_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        currency=currency,
        iva_category=iva_category,
        operation_type=operation_type,
        operation_date=operation_date,
        retention_rate=retention_rate,
        retention_amount=retention_amount,
        recargo_amount=recargo_amount,
        invoice_class=invoice_class,
        supply_nature=supply_nature,
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        notes=notes,
        catalogue_creation_ports=catalogue_creation_ports,
        preparation=preparation,
        operation=operation,
    )
    return PreparedInvoiceConfirmation(
        candidate=candidate,
        preparation=preparation,
        bucket_id=bucket_id,
        evidence_id=evidence_id,
        resolutions=tuple(resolutions),
    )


def persist_prepared_invoice_confirmation(
    prepared: PreparedInvoiceConfirmation,
    *,
    confirmed_by: str,
    catalogue_creation_ports: CatalogueCreationPorts,
    invoice_confirmation_ports: InvoiceConfirmationPorts,
    evidence_ports: LedgerEvidencePorts,
) -> InvoiceConfirmationResult:
    """Apply the canonical catalogue, link, summary and audit writes.

    Every successful call writes a confirmation audit record, including a
    guarded catalogue replay. Runtime callers therefore report UPDATED even
    when the returned ``created`` flag is false.
    """
    return persist_confirmed_invoice(
        candidate=prepared.candidate,
        preparation=prepared.preparation,
        bucket_id=prepared.bucket_id,
        evidence_id=prepared.evidence_id,
        confirmed_by=confirmed_by,
        resolutions=prepared.resolutions,
        catalogue_creation_ports=catalogue_creation_ports,
        invoice_confirmation_ports=invoice_confirmation_ports,
        evidence_ports=evidence_ports,
    )
