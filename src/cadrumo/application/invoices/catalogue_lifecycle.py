"""Application lifecycle services for the rich catalogue :class:`Invoice`.

Reads and mutates the :class:`InvoiceCatalogue` aggregate beside the
:class:`TransactionCatalogue` it links to.

The reconciliation catalogue gained ``create`` and ``list`` operator verbs but
no way to inspect or delete a single record. Without a single-record read an
operator cannot confirm the long content-addressed ``invoice_id`` that
``aeat app ledger link --invoice-id`` resolves, nor see which transactions a
catalogue invoice already binds; without a delete a mistaken
``catalogue create`` is permanent. These two services close that CRUD gap over
the same application-owned catalogue lifecycle capabilities. These verbs are the
operator's single-record surface over the canonical aggregate; an earlier form
of this docstring justified them as "keeping the slim-vs-rich split intact",
which is a rationale the canonical-structure work removes -- the split is being
retired, and these verbs survive it as the surviving store's own CRUD.

:func:`resolve_catalogue_invoice` resolves a full id or an unambiguous prefix
to one :class:`Invoice`. :func:`remove_catalogue_invoice` deletes one record,
refusing an invoice that still carries ``linked_transaction_ids`` so the
bidirectional link recorded on the transaction side is never silently orphaned
into a one-sided inconsistency (``verify_link_consistency``).

A sealed revision is guarded the way the ledger guards its contributors: the
figures are frozen and verify, export and filing do not compare them again, so a
write that would move what a sealed revision read is refused at the write. Those
revisions stay exactly as filed. An edit that moves no fact the revision read
passes, as does recording a later collection on an invoice whose devengo does not
depend on it: LIVA art. 75.Uno does not date the cuota by the collection;
:class:`CalculationRevision`, the saved calculation revision.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Final

from pydantic import BaseModel, ValidationError, model_validator

from ...core.aggregation import IntracomOperationType
from ...core.errors.hierarchy import InternalInvariantError
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import now
from ...domain.attachments.models import Attachment
from ...domain.buckets.event import BucketEvent, BucketEventType
from ...domain.buckets.event_repository import build_bucket_event
from ...domain.calculations.registry.governed_fact_boundary import authority_context
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.invoices.catalogue import InvoiceCatalogue
from ...domain.invoices.enums import InvoiceClass, PaymentStatus, advance_payment_received_role
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.invoices.models import Invoice, validate_invoice
from ...domain.iva.schema import IvaCategory
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.work_unit import WorkUnit
from ...domain.transactions.loaded_catalogue import catalogue_from_loaded_transactions
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ..aggregation.invoice_filing_fingerprint import invoice_row_fingerprint
from ..ledger.actions_common import build_ledger_bucket_event, transaction_modelo_source_ids
from .catalogue_creation_ports import CatalogueInvoicePersistenceError
from .catalogue_lifecycle_ports import CatalogueLifecyclePorts, InvoiceCorrection, InvoiceCorrectionMovementReader
from .catalogue_read_projection import CatalogueInvoiceSnapshot, InvoiceDocumentIndex
from .catalogue_selection import select_catalogue_invoice_id, select_stored_invoice_id

_REMOVE_ATTEMPTS: Final = 4


class CatalogueInvoiceRemoveResult(BaseModel):
    """Result of deleting one rich catalogue invoice."""

    model_config = STRICT_FROZEN_CONFIG

    invoice: Invoice


def resolve_catalogue_invoice(catalogue: InvoiceCatalogue, invoice_id: str) -> Invoice:
    """Return one :class:`InvoiceCatalogue` invoice by full id or unambiguous prefix.

    A catalogue invoice carries a long content-addressed id; operators rarely
    type it in full. An exact match wins outright. Otherwise a case-sensitive
    prefix is accepted only when it is unambiguous: a prefix that matches more
    than one invoice is refused with the candidate set named, never silently
    resolved to the first hit.

    Raises:
        InvoiceLookupRefusedError: when the selector is empty, absent or ambiguous.

    Returns:
        The resolved :class:`Invoice`.
    """
    return catalogue.invoices[select_catalogue_invoice_id(catalogue.invoices.keys(), invoice_id)]


def _sealed_citations(
    invoice_id: str,
    ports: CatalogueLifecyclePorts,
) -> tuple[tuple[CalculationRevision, WorkUnit], ...]:
    """Return the sealed revisions whose stored fingerprint read this invoice."""
    return tuple(
        (revision, work_unit)
        for revision, work_unit in ports.sealed_revisions.sealed_revisions()
        if revision.invoice_fingerprint is not None
        and any(row.invoice_id == invoice_id for row in revision.invoice_fingerprint.rows)
    )


def _refuse_sealed_write(invoice_id: str, citation: tuple[CalculationRevision, WorkUnit]) -> None:
    revision, work_unit = citation
    raise InvoiceValidationError(
        translated_message="application.invoices.lifecycle.errors.sealed_invoice_refused",
        context={
            "invoice_id": invoice_id,
            "modelo": str(work_unit.modelo),
            "filing_year": str(work_unit.filing_year),
            "period": work_unit.period.registry_token,
            "revision_state": revision.state.value,
            "calculation_revision_id": revision.calculation_revision_id,
        },
    )


def _as_a_sealed_revision_read_it(existing: Invoice, corrected: Invoice, *, authority: GovernedFactSource) -> Invoice:
    """Leave out a collection recorded on an invoice whose devengo does not rest on it."""
    advance = advance_payment_received_role(authority=authority)
    if corrected.payment_status is existing.payment_status or advance in (
        existing.operation_date_role,
        corrected.operation_date_role,
    ):
        return corrected
    return corrected.model_copy(update={"payment_status": existing.payment_status})


def _require_sealed_revisions_undisturbed(
    existing: Invoice,
    corrected: Invoice,
    ports: CatalogueLifecyclePorts,
    *,
    authority: GovernedFactSource,
) -> None:
    candidate = _as_a_sealed_revision_read_it(existing, corrected, authority=authority)
    for citation in _sealed_citations(existing.invoice_id, ports):
        snapshot = citation[0].invoice_fingerprint
        version = 1 if snapshot is None else snapshot.field_set_version
        if invoice_row_fingerprint(
            candidate, field_set_version=version, authority=authority
        ) != invoice_row_fingerprint(existing, field_set_version=version, authority=authority):
            _refuse_sealed_write(existing.invoice_id, citation)


def remove_catalogue_invoice(
    *,
    bucket_id: str,
    invoice_id: str,
    ports: CatalogueLifecyclePorts,
) -> CatalogueInvoiceRemoveResult:
    """Delete one rich catalogue invoice, reading and writing only its own row.

    The id is resolved by full match or unambiguous prefix. An invoice that
    still carries ``linked_transaction_ids`` is refused: deleting it from the
    catalogue alone would leave the transaction side citing a vanished invoice
    — a one-sided link ``verify_link_consistency`` flags. The operator must
    unlink first. A sealed revision that read the invoice refuses too: its figures
    would stop matching the catalogue with nothing left to say so. The write rides
    the required application-owned mutation capability; no parallel write path is
    introduced.
    """
    repository = ports.invoice_repository
    # The removal is guarded on the invoice's row as it was read. When the row
    # changed meanwhile, the resolution and both refusals are judged again on
    # what is stored now: a prefix that was unambiguous a moment ago may not be
    # after a concurrent create, and a link may have been added.
    for _ in range(_REMOVE_ATTEMPTS):
        resolved_id = select_stored_invoice_id(repository, invoice_id)
        invoice = repository.load_by_ids((resolved_id,)).get(resolved_id)
        if invoice is None:
            continue
        for citation in _sealed_citations(invoice.invoice_id, ports):
            _refuse_sealed_write(invoice.invoice_id, citation)
        if invoice.linked_transaction_ids:
            linked = ", ".join(invoice.linked_transaction_ids)
            raise InvoiceValidationError(
                translated_message="application.invoices.lifecycle.errors.remove_linked_invoice",
                context={"invoice_id": invoice.invoice_id, "linked_transaction_ids": linked},
            )
        if repository.remove(invoice):
            return CatalogueInvoiceRemoveResult(invoice=invoice)
    raise CatalogueInvoicePersistenceError("invoice_catalogue_remove_conflict")


#: The printed figures a correction can state; any of them re-identifies the invoice.
FIGURE_CORRECTION_FIELDS: Final = ("taxable_base", "iva_amount", "total")


class CatalogueInvoicePatch(BaseModel):
    """The fields of a persisted canonical invoice an operator may correct.

    Kind, invoice number, issue date, counterparty tax id and currency are
    identity fields outside this correction surface.

    The figures a patch can state are the ones the invoice prints and were
    entered wrongly: ``taxable_base``, ``iva_amount`` (the cuota, RD 1619/2012
    art. 6.1.j) and ``total``. A stated cuota is kept as printed within a
    cent of base x rate; without one it is recomputed from the base. The totals
    can change its content-derived id. The guarded correction carries exact
    movement links and document anchors forward, and records both ids.

    ``declared_fx_rate`` is not a stored field: it is the exchange rate the
    operator states for a foreign invoice, which replaces the record's whole
    conversion stamp with an operator-declared one. It is what repairs an
    invoice left unconverted because no rate was published for it. It cannot
    be selected without a rate, since clearing a stamp would only hide the
    euro value again.
    """

    model_config = STRICT_FROZEN_CONFIG

    counterparty_name: str | None = None
    counterparty_country: str | None = None
    notes: str | None = None
    payment_status: PaymentStatus | None = None
    iva_category: IvaCategory | None = None
    operation_type: IntracomOperationType | None = None
    operation_date: date | None = None
    retention_rate: Decimal | None = None
    retention_amount: Decimal | None = None
    series: str | None = None
    invoice_class: InvoiceClass | None = None
    rectifies_invoice_number: str | None = None
    # The four facts a factura rectificativa states. They are correctable like
    # every other non-identity fact: the person records the document when it
    # reaches them and completes it as they read it, which is the whole reason
    # the record admits a rectificativa that states none of them. Setting one
    # explicitly to ``None`` clears it, as it does for every other optional
    # fact on this patch, so a cause entered in error can be withdrawn rather
    # than only replaced.
    # Carried as the stable registry tokens in text, not as projected tokens
    # like ``invoice_class`` above. The corrected record is rebuilt through
    # :class:`Invoice`, whose own deserialisation boundary projects each of
    # these three through fact 0141 on the invoice's ``issued_at`` -- the date
    # that actually governs them. Projecting here instead would have to guess
    # an effective date and an authority the patch does not carry, and would
    # date a historical invoice's vocabulary to today.
    rectification_method: str | None = None
    rectification_cause: str | None = None
    rectification_direction: str | None = None
    document_received_on: date | None = None
    # The elections and the attestation LIVA art. 89.Cinco, art. 114.Dos and
    # art. 80.Tres leave the taxpayer, correctable on the same terms: a choice
    # made in error is withdrawn by setting it back to ``None``, and the two
    # election tokens travel as text for the dating reason above. The periods
    # are typed, because a period is a year and a registry code and never a
    # calendar string.
    issuer_increase_election: str | None = None
    issuer_minoracion_election: str | None = None
    issuer_minoracion_regularisation_period: Period | None = None
    recipient_increase_period: Period | None = None
    art_80_tres_obligations_attested: bool | None = None
    exercised_deduction_period: Period | None = None
    payment_id: str | None = None
    declared_fx_rate: Decimal | None = None
    #: The base imponible the invoice states, corrected. The one line's cuota
    #: is recomputed from it at that line's own rate, so the totals, and with
    #: them the content-addressed id, follow; see :func:`_rebased_payload`.
    taxable_base: Decimal | None = None
    #: The cuota the invoice prints, corrected; kept within a cent of base x rate.
    iva_amount: Decimal | None = None
    #: The total the invoice prints, a check on the corrected figures.
    total: Decimal | None = None

    @model_validator(mode="after")
    def _declared_rate_is_stated(self) -> CatalogueInvoicePatch:
        if "declared_fx_rate" in self.model_fields_set and self.declared_fx_rate is None:
            raise ValueError("declared_fx_rate must state a rate; a conversion stamp cannot be cleared")
        for name in FIGURE_CORRECTION_FIELDS:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} must state a figure; a printed figure cannot be cleared")
        return self

    @property
    def corrects_figures(self) -> bool:
        """Whether the patch states a printed figure, which re-identifies the invoice."""
        return bool(self.model_fields_set & set(FIGURE_CORRECTION_FIELDS))


class CatalogueInvoiceUpdateResult(BaseModel):
    """Result of correcting one rich catalogue invoice."""

    model_config = STRICT_FROZEN_CONFIG

    invoice: Invoice
    catalogue: InvoiceCatalogue
    bucket_event_ids: tuple[str, ...] = ()
    #: The id corrected figures replaced; ``None`` when the invoice kept its id.
    corrected_from_invoice_id: str | None = None
    snapshot: CatalogueInvoiceSnapshot | None = None


def _registered_refusal(error: ValidationError) -> InvoiceValidationError | None:
    """The invoice refusal a validator raised, which the validation failure carries as its cause."""
    for detail in error.errors(include_url=False):
        raised = (detail.get("ctx") or {}).get("error")
        for candidate in (raised, getattr(raised, "__cause__", None)):
            if isinstance(candidate, InvoiceValidationError):
                return candidate
    return None


def _rebased_payload(
    existing: Invoice,
    payload: dict[str, object],
    *,
    taxable_base: Decimal | None,
    iva_amount: Decimal | None,
    grand_total: Decimal | None,
    devengo_date: date,
    ports: CatalogueLifecyclePorts,
    authority: GovernedFactSource,
) -> dict[str, object]:
    """Restate ``payload`` on its corrected printed figures.

    An omitted base keeps the line's own; a stated cuota is kept as printed and
    the invoice's validation screens it within a cent of base x rate, while an
    omitted one is recomputed at the line's own rate. A stated total must be the
    sum the record keeps, or it is refused by name. The figures move the totals,
    and the invoice id is content-addressed over the
    total, so the corrected record carries a new id; the update event records
    the id it replaced. A sealed revision that read the invoice refuses with
    the rectificativa remedy.
    The base is the one line's, at one rate and one unit, as an invoice entered
    with a base and a rate is kept; a recargo de equivalencia is charged on that
    base too, so an invoice carrying one is refused rather than left unbalanced.
    """
    from ...core.money.rounding import round_to_cents
    from ...domain.invoices.enums import iva_rate_percentage
    from ...domain.invoices.figures import computed_grand_total, computed_line_iva
    from .catalogue_creation import stated_total_refusal

    for citation in _sealed_citations(existing.invoice_id, ports):
        _refuse_sealed_write(existing.invoice_id, citation)
    if len(existing.lines) != 1 or existing.lines[0].quantity != Decimal(1):
        raise InvoiceValidationError(
            translated_message="application.invoices.lifecycle.errors.figure_correction_needs_one_line",
            context={"invoice_id": existing.invoice_id, "line_count": str(len(existing.lines))},
        )
    if existing.recargo_amount is not None:
        raise InvoiceValidationError(
            translated_message="application.invoices.lifecycle.errors.figure_correction_with_recargo",
            context={"invoice_id": existing.invoice_id},
        )
    (line,) = existing.lines
    base_total = line.subtotal if taxable_base is None else round_to_cents(taxable_base)
    if iva_amount is None:
        iva_amount = computed_line_iva(
            base_total, iva_rate_percentage(line.iva_rate, devengo_date, authority=authority)
        )
    total = computed_grand_total(base_total, iva_amount, None) + (existing.suplido_amount or Decimal(0))
    if grand_total is not None and grand_total != total:
        raise stated_total_refusal(stated=grand_total, expected=total)
    rebased = dict(payload)
    rebased.pop("invoice_id", None)
    rebased["lines"] = [
        line.model_dump(mode="json")
        | {
            "unit_price": format(base_total, "f"),
            "subtotal": format(base_total, "f"),
            "iva_amount": format(iva_amount, "f"),
        }
    ]
    rebased["base_total"] = base_total
    rebased["iva_total"] = iva_amount
    rebased["grand_total"] = total
    return rebased


def _admitted_correction(
    existing: Invoice,
    patch: CatalogueInvoicePatch,
    ports: CatalogueLifecyclePorts,
    *,
    updated_at: datetime,
    authority: GovernedFactSource,
) -> Invoice:
    """Patch ``existing`` and admit the corrected record, or raise the refusal a person reads.

    A rule the corrected record breaks raises its registered refusal, with the
    rule's code and words, rather than the validation failure that carries it.
    """
    changes = patch.model_dump(exclude_unset=True)
    if not changes:
        raise InvoiceValidationError(
            translated_message="application.invoices.lifecycle.errors.empty_invoice_patch",
            context={"invoice_id": existing.invoice_id},
        )

    declared_fx_rate = changes.pop("declared_fx_rate", None)
    figures = {name: changes.pop(name, None) for name in FIGURE_CORRECTION_FIELDS}
    payload = existing.model_dump()
    payload.update(changes)
    if patch.corrects_figures:
        devengo_date = patch.operation_date if "operation_date" in patch.model_fields_set else existing.operation_date
        payload = _rebased_payload(
            existing,
            payload,
            taxable_base=figures["taxable_base"],
            iva_amount=figures["iva_amount"],
            grand_total=figures["total"],
            devengo_date=devengo_date or existing.issued_at,
            ports=ports,
            authority=authority,
        )
    if declared_fx_rate is not None:
        from .catalogue_creation import declared_fx_conversion_fields

        # The CORRECTED devengo date, not the stored one: a correction that
        # states the operation date and the rate together is one statement, and
        # stamping the rate against the date being replaced would date the
        # operator's own attestation to a devengo they just said was wrong.
        # ``issued_at`` is an identity field no patch can reach, so the fallback
        # is always the stored one.
        operation_date = patch.operation_date if "operation_date" in patch.model_fields_set else existing.operation_date
        payload.update(
            declared_fx_conversion_fields(
                currency=existing.currency,
                devengo_date=operation_date or existing.issued_at,
                declared_fx_rate=declared_fx_rate,
            )
        )
    # Carried explicitly, not by accident: the links are why this aggregate
    # is the reconciliation authority, and an update that dropped them would
    # sever a bidirectional binding the operator never asked to break.
    payload["linked_transaction_ids"] = existing.linked_transaction_ids
    payload["updated_at"] = updated_at
    try:
        corrected = Invoice.model_validate(payload, context=authority_context(authority))
    except ValidationError as error:
        refusal = _registered_refusal(error)
        if refusal is None:
            raise
        raise refusal from error
    # The governed rules run only under the authority, so the correction is
    # admitted as the add admits a new invoice, before anything is written.
    corrected = validate_invoice(corrected, authority=authority, write_admission=True)
    _require_sealed_revisions_undisturbed(existing, corrected, ports, authority=authority)
    return corrected


def _invoice_changed(invoice_id: str) -> InvoiceValidationError:
    return InvoiceValidationError(
        "invoice changed since it was opened; reopen it before editing",
        context={"invoice_id": invoice_id},
    )


def _require_current_invoice(catalogue: InvoiceCatalogue, baseline: Invoice, bucket_id: str) -> Invoice:
    """Keep the original exact selection and baseline through every retry."""
    existing = catalogue.get(baseline.invoice_id)
    if existing is None or existing != baseline or existing.bucket_id not in (None, bucket_id):
        raise _invoice_changed(baseline.invoice_id)
    return existing


def _catalogue_after_correction(catalogue: InvoiceCatalogue, existing: Invoice, corrected: Invoice) -> InvoiceCatalogue:
    updated = dict(catalogue.invoices)
    if corrected.invoice_id != existing.invoice_id:
        if corrected.invoice_id in catalogue:
            raise InvoiceValidationError(
                "an invoice with the same identity already exists in the catalogue",
                translated_message="application.invoices.creation.errors.duplicate_invoice",
                context={"invoice_id": corrected.invoice_id},
            )
        del updated[existing.invoice_id]
    updated[corrected.invoice_id] = corrected
    return InvoiceCatalogue.model_validate({"invoices": updated})


def _correction_movements(
    catalogue: InvoiceCatalogue, transactions: TransactionCatalogue, existing: Invoice, corrected: Invoice
) -> tuple[Transaction, ...]:
    """Require the current links to agree in both directions, using exact ids."""
    old_id, new_id = existing.invoice_id, corrected.invoice_id
    reciprocal = {row.transaction_id: row for row in transactions.values() if row.invoice_id == old_id}
    linked_ids = set(existing.linked_transaction_ids)
    if (
        reciprocal.keys() != linked_ids
        or any(
            linked_ids.intersection(invoice.linked_transaction_ids)
            for invoice in catalogue.invoices.values()
            if invoice.invoice_id != old_id
        )
        or any(row.invoice_id == new_id for row in transactions.values())
    ):
        raise InvoiceValidationError(
            "invoice movement links disagree; reconcile them before correcting the figures",
            context={"invoice_id": old_id, "cause": "ambiguous_reciprocal_links"},
        )
    return tuple(reciprocal[movement_id] for movement_id in existing.linked_transaction_ids)


def _movements_named_by(invoice: Invoice) -> frozenset[str]:
    """Return the movements the invoice names: its links and its payment."""
    payment = () if invoice.payment_id is None else (invoice.payment_id,)
    return frozenset((*invoice.linked_transaction_ids, *payment))


def _joined_movements(read: TransactionCatalogue, more: TransactionCatalogue) -> TransactionCatalogue:
    """Join two keyed reads of stored movements, a movement read by both counted once."""
    return catalogue_from_loaded_transactions({**read.transactions, **more.transactions}.values())


def _require_correction_movements_unsealed(
    invoice_id: str, movements: tuple[Transaction, ...], ports: CatalogueLifecyclePorts
) -> None:
    source_ids = {source_id for movement in movements for source_id in transaction_modelo_source_ids(movement)}
    for revision, work_unit in ports.sealed_revisions.sealed_revisions():
        snapshot = revision.ledger_filing_snapshot
        evidence = revision.ledger_filing_evidence
        if (
            source_ids.intersection(revision.source_transaction_ids)
            or (snapshot is not None and any(row.transaction_id in source_ids for row in snapshot.rows))
            or (
                evidence is not None
                and any(
                    row.transaction_id in source_ids
                    or row.invoice_id == invoice_id
                    or row.purchase_invoice_evidence_id == invoice_id
                    for row in evidence.rows
                )
            )
        ):
            _refuse_sealed_write(invoice_id, (revision, work_unit))


def _correction_events(
    existing: Invoice,
    corrected: Invoice,
    movements: tuple[Transaction, ...],
    *,
    bucket_id: str,
    occurred_at: datetime,
    actor: str,
) -> tuple[BucketEvent, ...]:
    from .catalogue_creation import build_catalogue_invoice_event

    event = build_catalogue_invoice_event(
        invoice=existing, bucket_id=bucket_id, slot=1, occurred_at=occurred_at, actor=actor
    )
    if existing.invoice_id == corrected.invoice_id:
        return (event,)
    correction = build_bucket_event(
        bucket_id=bucket_id,
        event_type=event.event_type,
        occurred_at=occurred_at,
        actor=actor,
        object_type=event.object_type,
        object_id=event.object_id,
        payload={**event.payload, "corrected_invoice_id": corrected.invoice_id},
        payload_version=event.payload_version,
    )
    return (
        correction,
        *(
            build_ledger_bucket_event(
                bucket_id=bucket_id,
                event_type=event_type,
                occurred_at=occurred_at,
                actor=actor,
                object_id=movement.transaction_id,
                payload={
                    "invoice_id": invoice_id,
                    "source_command": "ledger.invoice.update",
                    "mutation_kind": mutation_kind,
                    "invoice_correction_event_id": correction.event_id,
                },
            )
            for movement in movements
            for event_type, invoice_id, mutation_kind in (
                (BucketEventType.LEDGER_TRANSACTION_INVOICE_UNLINKED, existing.invoice_id, "invoice_unlinkage"),
                (BucketEventType.LEDGER_TRANSACTION_INVOICE_LINKED, corrected.invoice_id, "invoice_linkage"),
            )
        ),
    )


def update_catalogue_invoice(
    *,
    bucket_id: str,
    invoice_id: str,
    patch: CatalogueInvoicePatch,
    ports: CatalogueLifecyclePorts,
    occurred_at: datetime | None = None,
    actor: str = "cli",
    expected_invoice: Invoice | None = None,
    displayed_invoice: CatalogueInvoiceSnapshot | None = None,
    authority: GovernedFactSource,
) -> CatalogueInvoiceUpdateResult:
    """Apply a correction to one persisted canonical invoice.

    Only fields present on the patch are changed; an omitted field keeps its
    stored value. A printed figure can re-identify the same invoice, carrying
    its exact movement links and document associations through one batch.

    ``linked_transaction_ids`` is carried forward explicitly rather than being
    left to survive by accident: it is the reason this aggregate is the
    reconciliation authority, and an update that dropped it would sever the
    bidirectional link without the operator asking for it.

    The corrected record is re-validated in full, so a patch that would break
    an invariant -- a retención above its base, a counterparty country that no
    longer matches the tax id -- refuses rather than persisting an inconsistent
    invoice. The write rides the required application-owned mutation
    capability; no parallel write path is introduced.

    Args:
        bucket_id: Profile bucket whose encrypted catalogue holds the record.
        invoice_id: Full id or an unambiguous prefix of the invoice to correct.
        patch: The fields to change; omitted fields are left as stored.
        ports: Required read, mutation, and bucket-event capabilities.
        occurred_at: Event timestamp; defaults to now.
        actor: Who performed the correction, recorded on the event.
        expected_invoice: Optional displayed baseline; a changed record refuses inside the guarded mutation.
        displayed_invoice: The exact record snapshot a registered client opened for review.
        authority: Pinned governed facts the correction's figures and roles resolve from.

    Returns:
        The corrected invoice, the updated catalogue, and the emitted event id.

    Raises:
        InvoiceNotFoundError: No invoice matches ``invoice_id``.
        InvoiceValidationError: The patch is empty, the corrected record would
            violate an invoice invariant, or it would move what a sealed revision read.
    """
    commit_time = occurred_at or now()
    baseline = resolve_catalogue_invoice(ports.invoice_repository.load(), invoice_id)
    if expected_invoice is not None and baseline != expected_invoice:
        raise _invoice_changed(baseline.invoice_id)

    def plan(
        catalogue: InvoiceCatalogue,
        read_movements: InvoiceCorrectionMovementReader,
        manifests: tuple[Attachment, ...],
    ) -> InvoiceCorrection:
        existing = _require_current_invoice(catalogue, baseline, bucket_id)
        # Every check below looks only at movements that cite the invoice, hold
        # it as evidence or are named by it, before or after the correction, so
        # reading those by key decides each one as a read of every movement would.
        transactions = read_movements((existing.invoice_id,), _movements_named_by(existing))
        documents = InvoiceDocumentIndex.from_manifests(manifests)
        if displayed_invoice is not None and displayed_invoice != CatalogueInvoiceSnapshot.from_invoice(
            existing, documents=documents, transactions=transactions.transactions, authority=authority
        ):
            raise _invoice_changed(existing.invoice_id)
        corrected = _admitted_correction(existing, patch, ports, updated_at=commit_time, authority=authority)
        if corrected.invoice_id != existing.invoice_id or _movements_named_by(corrected) != _movements_named_by(
            existing
        ):
            transactions = _joined_movements(
                transactions, read_movements((corrected.invoice_id,), _movements_named_by(corrected))
            )
        updated = _catalogue_after_correction(catalogue, existing, corrected)
        movements: tuple[Transaction, ...] = ()
        if corrected.invoice_id != existing.invoice_id:
            movements = _correction_movements(catalogue, transactions, existing, corrected)
            _require_correction_movements_unsealed(existing.invoice_id, movements, ports)
            if any(row.purchase_invoice_evidence_id == existing.invoice_id for row in transactions.values()):
                raise InvoiceValidationError(
                    "the invoice is separately referenced as purchase evidence",
                    context={"invoice_id": existing.invoice_id, "cause": "purchase_evidence_reference"},
                )
        # A rekey preserves the invoice's exact linked movement ids. The
        # payment projection reads those same rows, regardless of which id
        # their reciprocal pointer is about to carry.
        snapshot = CatalogueInvoiceSnapshot.from_invoice(
            corrected,
            documents=documents.with_corrected_invoice(existing.invoice_id, corrected.invoice_id),
            transactions=transactions.transactions,
            authority=authority,
        )
        return InvoiceCorrection(
            catalogue=updated,
            invoice=corrected,
            previous_invoice_id=existing.invoice_id,
            movements=movements,
            events=_correction_events(
                existing, corrected, movements, bucket_id=bucket_id, occurred_at=commit_time, actor=actor
            ),
            snapshot=snapshot,
        )

    if ports.correction_commit is not None:
        correction = ports.correction_commit(plan)
        return CatalogueInvoiceUpdateResult(
            invoice=correction.invoice,
            catalogue=correction.catalogue,
            bucket_event_ids=tuple(event.event_id for event in correction.events),
            corrected_from_invoice_id=(
                None if correction.invoice.invoice_id == baseline.invoice_id else baseline.invoice_id
            ),
            snapshot=correction.snapshot,
        )

    if patch.corrects_figures or displayed_invoice is not None:
        raise InternalInvariantError("invoice correction requires a guarded source commit port")

    from .catalogue_creation import build_catalogue_invoice_event

    event = build_catalogue_invoice_event(
        invoice=baseline, bucket_id=bucket_id, slot=1, occurred_at=commit_time, actor=actor
    )

    def _apply(catalogue: InvoiceCatalogue) -> InvoiceCatalogue:
        existing = _require_current_invoice(catalogue, baseline, bucket_id)
        corrected = _admitted_correction(existing, patch, ports, updated_at=commit_time, authority=authority)
        return _catalogue_after_correction(catalogue, existing, corrected)

    new_catalogue = ports.audit_commit.mutate_with_event(_apply, event)
    return CatalogueInvoiceUpdateResult(
        invoice=new_catalogue.invoices[baseline.invoice_id],
        catalogue=new_catalogue,
        bucket_event_ids=(event.event_id,),
    )


__all__ = [
    "CatalogueInvoicePatch",
    "CatalogueInvoiceRemoveResult",
    "CatalogueInvoiceUpdateResult",
    "remove_catalogue_invoice",
    "resolve_catalogue_invoice",
    "update_catalogue_invoice",
]
