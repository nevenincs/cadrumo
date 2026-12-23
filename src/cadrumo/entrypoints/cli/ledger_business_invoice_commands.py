"""Behavior handlers for the unified ledger business invoice command.

One ``aeat app ledger invoice`` noun-group gated by ``--kind issued|received``
replaces the prior payable-invoice / collectible-invoice split. Every verb
reads and writes the sole invoice aggregate — the
:class:`Invoice` records held in the
:class:`InvoiceCatalogue`. Mutations use the application-layer lifecycle
functions; list, view, import, and wizard use authenticated profile-worker
operations over that same catalogue identity.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Final, Never
from uuid import UUID

import typer
from pydantic import ValidationError

from cadrumo_client.commands.errors import CliRecordedOperationError, CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import submitted_operation_error
from cadrumo_client.contracts.contracts import RefusalCode

from ...application.cli_exception_preconditions import CliExceptionPrecondition
from ...application.invoices.catalogue_add_contracts import (
    INVOICE_NUMBER_RECORDED_LOCALE_KEY,
    InvoiceAddBusinessPremisesLease,
    InvoiceAddLine,
    InvoiceAddRequest,
    InvoiceAddResult,
)
from ...application.invoices.catalogue_intake_contracts import (
    InvoiceImportProjection,
)
from ...application.invoices.catalogue_lifecycle import CatalogueInvoicePatch
from ...application.invoices.catalogue_read_operation import InvoiceListProjection
from ...application.invoices.catalogue_read_projection import CatalogueInvoiceSnapshot
from ...application.invoices.catalogue_update_operation import InvoiceUpdatePatch, InvoiceUpdateResult
from ...application.invoices.euro_rate_remedy import EURO_RATE_ACTION_ID, euro_value_pending_verdict
from ...application.invoices.simplificada_advisory import (
    SimplificadaTaxIdAdvisory,
    resolve_simplificada_tax_id_advisory,
    resolve_simplificada_tax_id_legal_refs,
)
from ...application.operations.public_scalar import PublicDecimal
from ...application.operator_actions.served_actions import ACTION_WORDS_LOCALE_KEYS
from ...core.aggregation import IntracomOperationType
from ...core.errors.error_codes import resolve_error_message
from ...core.external_constants import DEFAULT_CURRENCY
from ...core.i18n.render import tr
from ...core.json_contract import Notice, NoticeSeverity
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import require_governed_fact_authority
from ...domain.invoices.enums import (
    InvoiceClass,
    InvoiceOperationDateRole,
    IvaRate,
    default_invoice_class,
    require_invoice_class,
)
from ...domain.invoices.errors import InvoiceValidationError
from ...domain.invoices.models import Invoice, InvoiceLine
from ...domain.iva.schema import InvoiceKind, IvaCategory, IvaRateKind
from .common import (
    active_bucket_id_or_refuse,
    bad,
    emit_envelope,
    resolve_cli_precondition_action,
)
from .date_parsing import parse_iso_date
from .decimal_parsing import parse_fraction, parse_optional_decimal_amount
from .invoice_draft_parsing import (
    invoice_currency,
    invoice_draft_base_and_rate,
    invoice_line_objects,
    require_invoice_draft_base,
)
from .ledger_catalogue_invoice_results import (
    CatalogueInvoiceCreatePayload,
    CatalogueInvoiceDocumentAttachPayload,
    CatalogueInvoiceDocumentDetachPayload,
    CatalogueInvoiceImportResult,
    CatalogueInvoiceImportStreamResult,
    CatalogueInvoiceLinePayload,
    CatalogueInvoiceListResult,
    CatalogueInvoiceRecordPayload,
    CatalogueInvoiceRemovePayload,
    CatalogueInvoiceUpdatePayload,
    CatalogueInvoiceViewResult,
    CatalogueInvoiceWizardResult,
)
from .ledger_support import ledger_cli_no_recovery, ledger_invoice_validation_no_recovery
from .operation_invoice_catalogue import (
    InvoiceCatalogueListRead,
    add_invoice_catalogue,
    attach_invoice_document,
    detach_invoice_document,
    read_invoice_catalogue,
    remove_invoice_catalogue,
    update_invoice_catalogue,
    view_invoice_catalogue,
)
from .operation_invoice_intake import submit_invoice_import, submit_invoice_import_stream, submit_invoice_wizard
from .page_options import page_more_line, read_cli_page
from .period_parsing import optional_canonical_period
from .state_projection_support import authority_operation


def snapshot_invoice_payload(snapshot: CatalogueInvoiceSnapshot) -> CatalogueInvoiceRecordPayload:
    """Restore the output DTO's tokens from the worker's canonical projection.

    The authenticated result already captured registry values under its held
    authority. Rendering neither constructs new tax values nor resolves them
    against a different publication.
    """

    def amount(value: object) -> Decimal | None:
        from ...application.operations.public_scalar import PublicDecimal

        return Decimal(value.decimal) if isinstance(value, PublicDecimal) else None

    return CatalogueInvoiceRecordPayload(
        invoice_id=snapshot.invoice_id,
        bucket_id=snapshot.bucket_id,
        kind=snapshot.kind,
        invoice_number=snapshot.invoice_number,
        issued_at=snapshot.issued_at,
        counterparty_name=snapshot.counterparty_name,
        counterparty_tax_id=snapshot.counterparty_tax_id,
        counterparty_country=snapshot.counterparty_country,
        base_total=Decimal(snapshot.base_total.decimal),
        iva_total=Decimal(snapshot.iva_total.decimal),
        grand_total=Decimal(snapshot.grand_total.decimal),
        currency=snapshot.currency,
        payment_status=snapshot.payment_status,
        linked_transaction_ids=list(snapshot.linked_transaction_ids),
        source_filename=snapshot.source_filename,
        source_sha256=snapshot.source_sha256,
        source_row_index=snapshot.source_row_index,
        notes=snapshot.notes,
        retention_rate=amount(snapshot.retention_rate),
        retention_amount=amount(snapshot.retention_amount),
        recargo_amount=amount(snapshot.recargo_amount),
        operation_type=snapshot.operation_type,
        lines=[
            CatalogueInvoiceLinePayload(
                description=line.description,
                quantity=Decimal(line.quantity.decimal),
                unit_price=Decimal(line.unit_price.decimal),
                subtotal=Decimal(line.subtotal.decimal),
                iva_rate=IvaRate.from_registry(line.iva_rate),
                iva_amount=Decimal(line.iva_amount.decimal),
                spending_category_id=line.spending_category_id,
                oss_rate_kind=IvaRateKind(line.oss_rate_kind) if line.oss_rate_kind is not None else None,
            )
            for line in snapshot.lines
        ],
        invoice_class=InvoiceClass.from_registry(snapshot.invoice_class),
        series=snapshot.series,
        operation_date=snapshot.operation_date,
        operation_date_role=(
            InvoiceOperationDateRole.from_registry(snapshot.operation_date_role)
            if snapshot.operation_date_role is not None
            else None
        ),
        iva_category=IvaCategory(snapshot.iva_category) if snapshot.iva_category is not None else None,
        rectifies_invoice_number=snapshot.rectifies_invoice_number,
        fx_rate=amount(snapshot.fx_rate),
        fx_rate_date=snapshot.fx_rate_date,
        fx_rate_source=snapshot.fx_rate_source,
        base_total_eur=amount(snapshot.base_total_eur),
        iva_total_eur=amount(snapshot.iva_total_eur),
        grand_total_eur=amount(snapshot.grand_total_eur),
        settlement_amount=Decimal(snapshot.settlement_amount.decimal),
    )


def _parse_invoice_lines(raw_lines: Sequence[str]) -> tuple[InvoiceLine, ...]:
    """Parse ordered ``--line`` JSON objects through the canonical line model."""
    return tuple(InvoiceLine.model_validate(payload) for payload in invoice_line_objects(raw_lines))


def _euro_value_pending_notices(
    invoice: Invoice | CatalogueInvoiceRecordPayload, *, pending: bool | None = None
) -> list[Notice]:
    """Say at capture that a foreign-currency invoice was recorded without a euro rate.

    The invoice is kept and held back from every euro figure until a rate is
    stamped on it. Without this notice the first sign was a refusal at
    calculation, far from the capture that could have been corrected. The
    message names the remedy in the words its typed action is served under,
    so the sentence and the control the operator acts on cannot drift apart;
    the action names the invoice and leaves the rate for the operator to give.
    """
    if pending is None:
        if not isinstance(invoice, Invoice):
            raise ValueError("invoice add result requires a worker-owned euro-rate status")
        pending = invoice.euro_value_pending
    if not pending:
        return []
    return [
        Notice(
            severity=NoticeSeverity.WARNING,
            code="ledger.invoice.euro_rate_unavailable",
            message=tr(
                "cli.app.ledger.invoice.euro_rate_unavailable_message",
                currency=invoice.currency,
                date=invoice.issued_at.isoformat(),
                action=tr(ACTION_WORDS_LOCALE_KEYS[EURO_RATE_ACTION_ID]),
            ),
            action=resolve_cli_precondition_action(
                euro_value_pending_verdict(
                    invoice_id=invoice.invoice_id, currency=invoice.currency, issued_at=invoice.issued_at
                )
            ),
            context={
                "invoice_id": invoice.invoice_id,
                "currency": invoice.currency,
                "issued_at": invoice.issued_at.isoformat(),
            },
        ),
    ]


def simplificada_tax_id_notices(
    invoice: Invoice | CatalogueInvoiceRecordPayload,
    *,
    required: bool | None = None,
    operation: PinnedAuthorityOperation,
) -> list[Notice]:
    """Surface RD 1619/2012 art. 6.1.d case 3.º as an advisory, never a refusal.

    Case 3.º asks for the destinatario's NIF on a DOMESTIC factura simplificada
    whose issuer is established in the TAI. Whether it applies -- and whether
    the issuing taxpayer could be resolved to decide at all -- is answered by
    :func:`~application.invoices.simplificada_advisory.resolve_simplificada_tax_id_advisory`.

    Deliberately advisory. An ordinary domestic ticket with no identified
    customer is common and legitimate practice, and the predicate rests on a
    residency approximation that is over-strict for a Canarias, Ceuta or
    Melilla issuer. Refusing here would block lawful invoices; saying nothing
    leaves a filer unaware of a real requirement. The Notice channel is the one
    that fits, which is what the predicate's own docstring instructs.

    Emits nothing for ``ISSUER_UNKNOWN``: an advisory whose premise could not
    be evaluated must not be asserted. That the check did not run is a distinct
    fact the resolver preserves, and a surface with somewhere to report it can
    say so; this channel has only "advise" and "do not".
    """
    if required is None:
        if not isinstance(invoice, Invoice):
            raise ValueError("invoice add result requires a worker-owned simplificada advisory")
        required = (
            resolve_simplificada_tax_id_advisory(invoice=invoice, operation=operation)
            is SimplificadaTaxIdAdvisory.REQUIRED
        )
    if not required:
        return []
    legal_refs = resolve_simplificada_tax_id_legal_refs(operation=operation)
    return [
        Notice(
            severity=NoticeSeverity.WARNING,
            code="ledger.invoice.simplificada_tax_id_expected",
            message=tr("cli.app.ledger.invoice.simplificada_tax_id_expected_message"),
            context={
                "invoice_id": invoice.invoice_id,
                "invoice_class": invoice.invoice_class.value,
                "legal_ref": legal_refs[0],
            },
        ),
    ]


def catalogue_invoice_lines(invoice: Invoice | CatalogueInvoiceRecordPayload) -> list[str]:
    """Render a catalogue invoice as tab-separated field lines."""
    return [
        f"invoice_id\t{invoice.invoice_id}",
        f"kind\t{invoice.kind.value}",
        f"counterparty_name\t{invoice.counterparty_name}",
        f"counterparty_tax_id\t{invoice.counterparty_tax_id}",
        f"invoice_number\t{invoice.invoice_number}",
        f"issued_at\t{invoice.issued_at.isoformat()}",
        # Base and cuota alongside the total: the grand total alone cannot be
        # checked against a factura, and an operator reconciling a recargo or a
        # reverse-charge line needs to see which part is base and which is IVA.
        f"base_total\t{format(invoice.base_total, 'f')}",
        f"iva_total\t{format(invoice.iva_total, 'f')}",
        f"grand_total\t{format(invoice.grand_total, 'f')}",
        f"currency\t{invoice.currency}",
        f"operation_type\t{'' if invoice.operation_type is None else invoice.operation_type.value}",
        # The regime axes an operator can now set. Echoed back because a
        # setting the surface does not confirm is one the operator cannot tell
        # they failed to apply -- and a rectificativa silently recorded as
        # ordinaria is a filing error, not a display one.
        f"invoice_class\t{invoice.invoice_class.value}",
        f"series\t{invoice.series or ''}",
        f"rectifies_invoice_number\t{invoice.rectifies_invoice_number or ''}",
        f"recargo_amount\t{'' if invoice.recargo_amount is None else format(invoice.recargo_amount, 'f')}",
        f"iva_category\t{'' if invoice.iva_category is None else invoice.iva_category.value}",
        f"linked_transaction_ids\t{','.join(invoice.linked_transaction_ids)}",
    ]


# Shared Typer option aliases for the two catalogue entry verbs (``create`` and
# ``wizard``), which carry a byte-identical 11-option signature. Declaring them
# once keeps the ``cli.app.ledger.invoice.*`` help keys in one home so ``--help``
# renders identically for both verbs from one ``tr`` lookup.
#: The destinatario's NIF. Optional because RD 1619/2012 art. 7 does not require
#: it on a factura simplificada -- that relief is the point of the simplified
#: form. The domain has always accepted its absence for an issued simplified invoice;
#: only this option forced one, so the state the art. 6.1.d advisory evaluates
#: could not be reached through the CLI at all. Every other class still refuses
#: an absent id at the domain boundary, with the accepted set named.

#: The wizard keeps the NIF REQUIRED. It is a guided flow that assembles a
#: complete record field by field and validates the id as it goes, so an absent
#: one is an unanswered question rather than the deliberate omission that a
#: simplificada represents on the direct `add` path.


def invoice_add(
    ctx: typer.Context,
    kind: InvoiceKind,
    counterparty_name: str,
    invoice_number: str,
    invoice_date: str,
    taxable_base: str | None,
    country_code: str,
    iva_rate: str | None = None,
    currency: str = DEFAULT_CURRENCY,
    operation_type: IntracomOperationType | None = None,
    operation_date: str | None = None,
    retention_rate: str | None = None,
    retention_amount: str | None = None,
    invoice_class: str | None = None,
    counterparty_nif: str | None = None,
    series: str | None = None,
    rectifies_invoice_number: str | None = None,
    rectification_method: str | None = None,
    rectification_cause: str | None = None,
    rectification_direction: str | None = None,
    document_received_on: str | None = None,
    issuer_increase_election: str | None = None,
    issuer_minoracion_election: str | None = None,
    issuer_minoracion_regularisation_year: int | None = None,
    issuer_minoracion_regularisation_period: str | None = None,
    recipient_increase_year: int | None = None,
    recipient_increase_period: str | None = None,
    exercised_deduction_year: int | None = None,
    exercised_deduction_period: str | None = None,
    art_80_tres_obligations_attested: bool | None = None,
    recargo: str | None = None,
    fx_rate: str | None = None,
    iva_category: IvaCategory | None = None,
    arrendamiento_local_negocio: bool = False,
    situacion_inmueble: str | None = None,
    referencia_catastral: str | None = None,
    line: tuple[str, ...] = (),
    notes: str = "",
    iva_amount: str | None = None,
    total: str | None = None,
) -> None:
    """Create a rich linkable invoice in the reconciliation catalogue.

    The slim ``invoice add`` record cannot be linked to a transaction; this
    verb mints the rich :class:`Invoice` whose
    content-addressed ``invoice_id`` is the value the canonical ledger-link
    action resolves. Supplying an intra-community
    ``--operation-type`` stamps the invoice so the Modelo 349 recapitulative
    calculation can read it. Supplying ``--retention-amount`` (optionally with
    ``--retention-rate``) records a RIRPF art. 95 withholding, which
    ``modelo aggregate --received-invoice-retencion`` routes to Modelo 111 for
    a received invoice. ``--arrendamiento-local-negocio`` marks an issued
    invoice as the lease of a local de negocio, with ``--situacion-inmueble``
    and ``--referencia-catastral`` locating the premises, which Modelo 347
    relates in its declarado and inmueble records (RD 1065/2007 art. 34.1.d).
    ``--fx-rate`` states the exchange rate of a foreign invoice, which wins
    over the published rate. ``--iva-amount`` and ``--total`` state the cuota
    and the total the invoice prints (RD 1619/2012 art. 6.1.j); the cuota is
    kept as printed within a cent of base x rate, and either is refused by
    name where it does not hold.
    """
    bucket_id = active_bucket_id_or_refuse()
    try:
        request = _invoice_add_request(
            bucket_id=bucket_id,
            iva_category=iva_category,
            kind=kind,
            counterparty_name=counterparty_name,
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            taxable_base=taxable_base,
            country_code=country_code,
            iva_rate=iva_rate,
            currency=currency,
            operation_type=operation_type,
            operation_date=operation_date,
            retention_rate=retention_rate,
            retention_amount=retention_amount,
            invoice_class=invoice_class,
            counterparty_nif=counterparty_nif,
            series=series,
            rectifies_invoice_number=rectifies_invoice_number,
            rectification_method=rectification_method,
            rectification_cause=rectification_cause,
            rectification_direction=rectification_direction,
            document_received_on=document_received_on,
            issuer_increase_election=issuer_increase_election,
            issuer_minoracion_election=issuer_minoracion_election,
            issuer_minoracion_regularisation_year=issuer_minoracion_regularisation_year,
            issuer_minoracion_regularisation_period=issuer_minoracion_regularisation_period,
            recipient_increase_year=recipient_increase_year,
            recipient_increase_period=recipient_increase_period,
            exercised_deduction_year=exercised_deduction_year,
            exercised_deduction_period=exercised_deduction_period,
            art_80_tres_obligations_attested=art_80_tres_obligations_attested,
            recargo=recargo,
            fx_rate=fx_rate,
            arrendamiento_local_negocio=arrendamiento_local_negocio,
            situacion_inmueble=situacion_inmueble,
            referencia_catastral=referencia_catastral,
            line=line,
            notes=notes,
            iva_amount=iva_amount,
            total=total,
        )
    except (InvoiceValidationError, ValidationError) as exc:
        if (refusal := ledger_invoice_validation_no_recovery(exc)) is not None:
            raise refusal from None
        raise

    completed, added = add_invoice_catalogue(ctx, request=request)
    if added.outcome == "validation_error":
        _raise_invoice_add_validation(ctx, completed, added)
    try:
        if added.invoice is None:
            raise ValueError("created invoice result is missing its snapshot")
        invoice = snapshot_invoice_payload(added.invoice)
        emit_envelope(
            ctx,
            command="ledger.invoice.add",
            result=CatalogueInvoiceCreatePayload.model_validate(invoice.model_dump(mode="python")),
            lines=catalogue_invoice_lines(invoice),
            notices=[
                *simplificada_tax_id_notices(
                    invoice, required=added.simplificada_tax_id_advisory_required, operation=authority_operation(ctx)
                ),
                *_euro_value_pending_notices(invoice, pending=added.euro_value_pending),
            ],
        )
    except typer.Exit:
        raise
    except Exception:
        raise submitted_operation_error(
            completed.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=completed.terminal_condition,
            effect=completed.effect,
            refusal_code=completed.refusal_code,
        ) from None


def invoice_wizard(
    ctx: typer.Context,
    kind: InvoiceKind,
    counterparty_nif: str,
    counterparty_name: str,
    invoice_number: str,
    invoice_date: str,
    taxable_base: str,
    country_code: str,
    iva_rate: str | None = None,
    currency: str = DEFAULT_CURRENCY,
    operation_type: IntracomOperationType | None = None,
    operation_date: str | None = None,
    retention_rate: str | None = None,
    retention_amount: str | None = None,
    invoice_class: str | None = None,
    series: str | None = None,
    rectifies_invoice_number: str | None = None,
    rectification_method: str | None = None,
    rectification_cause: str | None = None,
    rectification_direction: str | None = None,
    document_received_on: str | None = None,
    issuer_increase_election: str | None = None,
    issuer_minoracion_election: str | None = None,
    issuer_minoracion_regularisation_year: int | None = None,
    issuer_minoracion_regularisation_period: str | None = None,
    recipient_increase_year: int | None = None,
    recipient_increase_period: str | None = None,
    exercised_deduction_year: int | None = None,
    exercised_deduction_period: str | None = None,
    art_80_tres_obligations_attested: bool | None = None,
    recargo: str | None = None,
    iva_category: IvaCategory | None = None,
    notes: str = "",
) -> None:
    """Guided manual-entry invoice creation for when extraction is unavailable.

    A non-interactive, step-wise validated entry point: every field is
    supplied up front as an option (a non-interactive caller
    cannot answer an interactive prompt), and every field is validated
    independently before any write is attempted — a malformed NIF and a
    malformed date are BOTH reported in one refusal, never just the first one
    found (``no-silent-under-declaration``). The write delegates to the same
    :func:`cadrumo.application.invoices.catalogue_creation.create_catalogue_invoice` primitive
    ``catalogue create`` uses (``aeat-architecture-boundaries``).
    A retry with identical fields resolves to the already-catalogued
    content-derived identity and is reported as a guarded idempotent no-op
    rather than re-written or raised as a duplicate
    (``aeat-cli-contract``).
    """
    wizard_result = submit_invoice_wizard(
        ctx,
        kind=kind,
        counterparty_nif=counterparty_nif,
        counterparty_name=counterparty_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        currency=currency,
        country_code=country_code,
        operation_date=operation_date,
        notes=notes,
        iva_category=iva_category,
        operation_type=operation_type,
        retention_rate=retention_rate,
        retention_amount=retention_amount,
        invoice_class=invoice_class,
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        rectification_method=rectification_method,
        rectification_cause=rectification_cause,
        rectification_direction=rectification_direction,
        document_received_on=document_received_on,
        issuer_increase_election=issuer_increase_election,
        issuer_minoracion_election=issuer_minoracion_election,
        issuer_minoracion_regularisation_period=_elected_period_text(
            issuer_minoracion_regularisation_period, year=issuer_minoracion_regularisation_year
        ),
        recipient_increase_period=_elected_period_text(recipient_increase_period, year=recipient_increase_year),
        exercised_deduction_period=_elected_period_text(exercised_deduction_period, year=exercised_deduction_year),
        art_80_tres_obligations_attested=art_80_tres_obligations_attested,
        recargo_amount=recargo,
    )
    invoice = snapshot_invoice_payload(wizard_result.invoice)
    payload = CatalogueInvoiceWizardResult.model_validate(
        {**invoice.model_dump(mode="python"), "already_existed": wizard_result.already_existed}
    )
    lines = catalogue_invoice_lines(invoice)
    lines.append(f"already_existed\t{wizard_result.already_existed}")

    notices: list[Notice] = []
    if wizard_result.already_existed:
        noop_message = tr(
            "cli.app.ledger.invoice.wizard_idempotent_noop",
            invoice_id=invoice.invoice_id,
        )
        notices.append(
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.invoice.catalogue.wizard.idempotent_noop",
                message=noop_message,
                context={"invoice_id": invoice.invoice_id},
            ),
        )
        lines.append(noop_message)
    notices.extend(_euro_value_pending_notices(invoice, pending=wizard_result.euro_value_pending))

    emit_envelope(
        ctx,
        command="ledger.invoice.wizard",
        result=payload,
        lines=lines,
        notices=notices,
    )


def invoice_import_summary_lines(bucket_id: str, result: InvoiceImportProjection) -> list[str]:
    """Render the row, creation and duplicate counts of an invoice import as lines."""
    return [
        f"bucket\t{bucket_id}",
        f"rows\t{result.rows}",
        f"created\t{result.created}",
        f"skipped_duplicate\t{result.skipped_duplicate}",
        f"refused\t{len(result.refused)}",
    ]


def invoice_import_refusal_lines(result: InvoiceImportProjection) -> list[str]:
    """Render each refused import row with its row number, field and reason."""
    return [
        f"  refused\trow={failure.row_number}\tfield={failure.field}\treason={failure.reason}"
        for failure in result.refused
    ]


def invoice_import_unmapped_report(
    unmapped_column_headers: tuple[str, ...],
) -> tuple[str, Notice] | None:
    """Build the notice reporting unmapped column headers, or None when all are mapped."""
    if not unmapped_column_headers:
        return None
    headers = ", ".join(unmapped_column_headers)
    message = tr(
        "cli.app.ledger.invoice.import_unmapped_columns",
        columns=headers,
    )
    return (
        f"unmapped_columns\t{headers}",
        Notice(
            severity=NoticeSeverity.INFO,
            code="ledger.invoice.catalogue.import.unmapped_columns",
            message=message,
            context={"columns": headers, "count": str(len(unmapped_column_headers))},
        ),
    )


def invoice_import_mapping_reports(mapping_reasons: Sequence[str]) -> tuple[list[str], list[Notice]]:
    """Build the lines and notices that report the positional column mapping reasons."""
    lines: list[str] = []
    notices: list[Notice] = []
    for index, reason in enumerate(mapping_reasons):
        # The positional mapping carries roles only, so a token the allow-list
        # refused would otherwise reach the operator as nothing more than
        # "column not imported". The reason is the difference between an
        # unrecognised column and a mapping that named a role which does not
        # exist, and only one of those is worth an operator's attention.
        lines.append(f"mapping_note\t{reason}")
        notices.append(
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.invoice.catalogue.import.column_role_not_applied",
                message=tr(
                    "cli.app.ledger.invoice.import_column_role_not_applied",
                    detail=reason,
                ),
                context={"detail": reason, "index": str(index)},
            ),
        )
    return lines, notices


def invoice_import_all_refused_report(
    result: InvoiceImportProjection,
) -> tuple[str, Notice] | None:
    """Build the report for an import where every row was refused, else None."""
    if not (result.rows > 0 and result.created == 0 and result.skipped_duplicate == 0 and bool(result.refused)):
        return None
    message = tr(
        "cli.app.ledger.invoice.import_all_refused",
    )
    return (
        message,
        Notice(
            severity=NoticeSeverity.WARNING,
            code="ledger.invoice.catalogue.import.all_refused",
            message=message,
            context={"rows": str(result.rows), "refused": str(len(result.refused))},
        ),
    )


def invoice_import_payload(result: InvoiceImportProjection) -> dict[str, object]:
    """Build the structured payload of an invoice import result."""
    return {
        "bucket_id": str(result.profile_id),
        "rows": result.rows,
        "created": result.created,
        "skipped_duplicate": result.skipped_duplicate,
        "refused": [failure.model_dump(mode="json") for failure in result.refused],
        "created_invoice_ids": list(result.created_invoice_ids),
    }


def invoice_import(
    ctx: typer.Context,
    file: Path,
    kind: InvoiceKind,
    country: str | None = None,
) -> None:
    """Bulk-create reconciliation catalogue invoices from a CSV/XLSX file.

    Each row is handed one at a time to
    :func:`cadrumo.application.invoices.catalogue_creation.create_catalogue_invoice` -- the same sole
    write path ``catalogue create`` uses for a single invoice; this verb never
    writes the catalogue itself. A row whose content-derived identity already
    exists in the catalogue (a re-import of an unchanged file) is reported
    ``skipped_duplicate`` rather than re-written or raised. A malformed row
    (missing field, bad date, unsupported IVA rate) is reported in ``refused``
    with its row number and the failing field; the remaining valid rows still
    import.
    """
    result = submit_invoice_import(ctx, source_path=file, kind=kind, country=country)
    bucket_id = str(result.profile_id)
    lines = invoice_import_summary_lines(bucket_id, result)
    lines.extend(invoice_import_refusal_lines(result))
    notices: list[Notice] = []
    if unmapped_report := invoice_import_unmapped_report(result.unmapped_column_headers):
        unmapped_line, unmapped_notice = unmapped_report
        lines.append(unmapped_line)
        notices.append(unmapped_notice)
    mapping_lines, mapping_notices = invoice_import_mapping_reports(result.mapping_reasons)
    lines.extend(mapping_lines)
    notices.extend(mapping_notices)
    all_refused_report = invoice_import_all_refused_report(result)
    if all_refused_report:
        all_refused_message, all_refused_notice = all_refused_report
        lines.insert(1, all_refused_message)
        notices.append(all_refused_notice)
    emit_envelope(
        ctx,
        command="ledger.invoice.import",
        result=CatalogueInvoiceImportResult.model_validate(invoice_import_payload(result)),
        lines=lines,
        notices=notices,
    )
    # Only a failed import exits non-zero. The unmapped-column report is an
    # observation about a SUCCESSFUL import, so keying the exit on "any notice"
    # would turn every book carrying an extra column into a failure -- exactly
    # the refuse-whole behaviour this path exists to remove.
    if all_refused_report:
        raise typer.Exit(code=1)


def invoice_import_stream(
    ctx: typer.Context,
    kind: InvoiceKind,
    country: str | None = None,
    apply: bool = False,
    source_sha256: str | None = None,
    column_role: tuple[str, ...] = (),
) -> None:
    """Preview the protected workbook, or apply a resubmitted copy bound to its fingerprint."""
    result = submit_invoice_import_stream(
        ctx, kind=kind, country=country, apply=apply, source_sha256=source_sha256, column_roles=column_role
    )
    lines = [tr("cli.app.ledger.invoice.stream_source_sha256", sha256=result.source_sha256)]
    notices: list[Notice] = []
    all_refused = False
    if result.preview:
        lines.append(tr("cli.app.ledger.invoice.stream_preview_rows", count=result.row_count))
        lines.extend(f"{column.column_index}\t{column.role.value}\t{column.source}" for column in result.columns)
        if result.missing_fields:
            lines.append(tr("cli.app.ledger.invoice.stream_missing_fields", fields=", ".join(result.missing_fields)))
    else:
        lines.extend(invoice_import_summary_lines(str(result.profile_id), result))
        lines.extend(invoice_import_refusal_lines(result))
        if report := invoice_import_all_refused_report(result):
            message, notice = report
            lines.append(message)
            notices.append(notice)
            all_refused = True
    emit_envelope(
        ctx,
        command="ledger.invoice.import-stream",
        result=CatalogueInvoiceImportStreamResult.model_validate(result.model_dump(mode="python")),
        lines=lines,
        notices=notices,
    )
    if all_refused:
        raise typer.Exit(code=1)


def invoice_list(
    ctx: typer.Context,
    kind: InvoiceKind | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    all_rows: bool = False,
) -> None:
    """List one page of the active bucket's catalogue invoices, newest issue date first; ``--all`` reads them all."""
    reads: list[InvoiceCatalogueListRead] = []

    def fetch(page_limit: int | None, page_cursor: str | None) -> InvoiceListProjection:
        read = read_invoice_catalogue(ctx, kind=kind, limit=page_limit, cursor=page_cursor)
        reads.append(read)
        return read.completion.projection

    invoices, next_cursor = read_cli_page(fetch, limit=limit, cursor=cursor, all_rows=all_rows)
    read = reads[-1]
    try:
        rows = [snapshot_invoice_payload(invoice) for invoice in invoices]
        bucket_id = str(read.completion.projection.profile_id)
        lines = [f"bucket\t{bucket_id}"]
        for invoice in rows:
            lines.append(
                f"{invoice.invoice_id}\t{invoice.kind.value}\t{invoice.counterparty_tax_id}\t"
                f"{invoice.invoice_number}\t{invoice.issued_at.isoformat()}\t{format(invoice.grand_total, 'f')}",
            )
        more = page_more_line(next_cursor)
        if more is not None:
            lines.append(more)
        emit_envelope(
            ctx,
            command="ledger.invoice.list",
            result=CatalogueInvoiceListResult(bucket_id=bucket_id, items=rows, next_cursor=next_cursor),
            lines=lines,
        )
    except typer.Exit:
        raise
    except Exception:
        receipt = read.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None


def invoice_view(
    ctx: typer.Context,
    invoice_id: str,
) -> None:
    """Show one rich catalogue invoice, resolving a full id or unambiguous prefix.

    The catalogue invoice carries a long content-addressed id that the
    canonical ledger-link action resolves; this verb lets an operator
    confirm that id and inspect the invoice's linked transactions before
    linking or removing it. A not-found id, or a prefix matching more than one
    invoice, is a typed refusal naming the candidates — never a silent miss.
    """
    read = view_invoice_catalogue(ctx, invoice_id=invoice_id)
    try:
        invoice = snapshot_invoice_payload(read.invoice)
        emit_envelope(
            ctx,
            command="ledger.invoice.view",
            result=CatalogueInvoiceViewResult.model_validate(invoice.model_dump(mode="python")),
            lines=catalogue_invoice_lines(invoice),
        )
    except typer.Exit:
        raise
    except Exception:
        receipt = read.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None


def invoice_remove(
    ctx: typer.Context,
    invoice_id: str,
    yes: bool = False,
) -> None:
    """Delete one rich catalogue invoice, resolving a full id or unambiguous prefix.

    Removal is refused while the invoice still carries linked transactions:
    deleting it from the catalogue alone would leave the transaction side
    citing a vanished invoice — the operator must ``link``-unlink first. The
    write rides the sanctioned :class:`InvoiceCatalogueRepository`.
    """
    if not yes:
        raise bad(
            tr("cli.app.ledger.invoice.yes_required"),
        )
    completed, snapshot = remove_invoice_catalogue(ctx, invoice_id=invoice_id)
    try:
        invoice = snapshot_invoice_payload(snapshot)
        emit_envelope(
            ctx,
            command="ledger.invoice.remove",
            result=CatalogueInvoiceRemovePayload.model_validate(invoice.model_dump(mode="python")),
            lines=catalogue_invoice_lines(invoice),
        )
    except typer.Exit:
        raise
    except Exception:
        raise submitted_operation_error(
            completed.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=completed.terminal_condition,
            effect=completed.effect,
            refusal_code=completed.refusal_code,
        ) from None


def invoice_attach_document(ctx: typer.Context, invoice_id: str, source_path: str) -> None:
    """Keep one document as the source of an invoice, resolving a full id or unambiguous prefix."""
    attached = attach_invoice_document(
        ctx, invoice_id=invoice_id, source_path=source_path, source_directory=str(Path.cwd())
    )
    result = CatalogueInvoiceDocumentAttachPayload(
        invoice_id=attached.invoice_id,
        attachment_id=str(attached.attachment_id),
        already_linked=attached.already_linked,
    )
    emit_envelope(
        ctx,
        command="ledger.invoice.attach_document",
        result=result,
        lines=(
            f"invoice_id\t{result.invoice_id}",
            f"attachment_id\t{result.attachment_id}",
            f"already_linked\t{str(result.already_linked).lower()}",
        ),
    )


def invoice_detach_document(ctx: typer.Context, invoice_id: str, attachment_id: str) -> None:
    """Stop keeping one document as the source of an invoice; the document stays in custody."""
    detached = detach_invoice_document(ctx, invoice_id=invoice_id, attachment_id=attachment_id)
    result = CatalogueInvoiceDocumentDetachPayload(
        invoice_id=detached.invoice_id, attachment_id=str(detached.attachment_id)
    )
    emit_envelope(
        ctx,
        command="ledger.invoice.detach_document",
        result=result,
        lines=(f"invoice_id\t{result.invoice_id}", f"attachment_id\t{result.attachment_id}"),
    )


def invoice_update(
    ctx: typer.Context,
    invoice_id: str,
    counterparty_name: str | None = None,
    counterparty_country: str | None = None,
    notes: str | None = None,
    iva_category: IvaCategory | None = None,
    operation_type: IntracomOperationType | None = None,
    operation_date: str | None = None,
    retention_rate: str | None = None,
    retention_amount: str | None = None,
    invoice_class: str | None = None,
    series: str | None = None,
    rectifies_invoice_number: str | None = None,
    rectification_method: str | None = None,
    rectification_cause: str | None = None,
    rectification_direction: str | None = None,
    document_received_on: str | None = None,
    issuer_increase_election: str | None = None,
    issuer_minoracion_election: str | None = None,
    issuer_minoracion_regularisation_year: int | None = None,
    issuer_minoracion_regularisation_period: str | None = None,
    recipient_increase_year: int | None = None,
    recipient_increase_period: str | None = None,
    exercised_deduction_year: int | None = None,
    exercised_deduction_period: str | None = None,
    art_80_tres_obligations_attested: bool | None = None,
    fx_rate: str | None = None,
    taxable_base: str | None = None,
    iva_rate: str | None = None,
    iva_amount: str | None = None,
    total: str | None = None,
    figures_stdin: bool = False,
) -> None:
    """Correct one persisted invoice, carrying its links forward if its ID changes."""
    patch_values = {
        "counterparty_name": counterparty_name,
        "counterparty_country": counterparty_country,
        "notes": notes,
        "iva_category": iva_category,
        "operation_type": operation_type,
        "operation_date": None if operation_date is None else parse_iso_date(operation_date, label="operation-date"),
        "retention_rate": parse_optional_decimal_amount(retention_rate, label="retention-rate"),
        "retention_amount": parse_optional_decimal_amount(retention_amount, label="retention-amount"),
        "invoice_class": (
            None
            if invoice_class is None
            else require_invoice_class(
                invoice_class,
                authority=require_governed_fact_authority(None, subject="ledger invoice edit"),
            )
        ),
        "series": series,
        "rectifies_invoice_number": rectifies_invoice_number,
        # Passed as the stated token; the corrected record projects each
        # through fact 0141 on its own issue date, as the lifecycle patch says.
        "rectification_method": rectification_method,
        "rectification_cause": rectification_cause,
        "rectification_direction": rectification_direction,
        "document_received_on": (
            None if document_received_on is None else parse_iso_date(document_received_on, label="document-received-on")
        ),
        # The two election tokens travel as stated text, as the three facts
        # above do. The three periods are parsed here, because the patch
        # carries a typed period and a declaracion-liquidacion is a year and a
        # registry code rather than a calendar string.
        "issuer_increase_election": issuer_increase_election,
        "issuer_minoracion_election": issuer_minoracion_election,
        "issuer_minoracion_regularisation_period": _elected_period(
            issuer_minoracion_regularisation_period, year=issuer_minoracion_regularisation_year
        ),
        "recipient_increase_period": _elected_period(recipient_increase_period, year=recipient_increase_year),
        "exercised_deduction_period": _elected_period(exercised_deduction_period, year=exercised_deduction_year),
        "art_80_tres_obligations_attested": art_80_tres_obligations_attested,
        "declared_fx_rate": None if fx_rate is None else parse_fraction(fx_rate, label="fx-rate"),
        "taxable_base": parse_optional_decimal_amount(taxable_base, label="taxable-base"),
        "iva_rate": parse_optional_decimal_amount(iva_rate, label="iva-rate"),
        "iva_amount": parse_optional_decimal_amount(iva_amount, label="iva-amount"),
        "total": parse_optional_decimal_amount(total, label="total"),
    }
    completed, result = _submit_invoice_update(
        ctx,
        invoice_id,
        CatalogueInvoicePatch.model_validate({key: value for key, value in patch_values.items() if value is not None}),
        figures_stdin=figures_stdin,
    )
    try:
        invoice = snapshot_invoice_payload(result.invoice)
        payload = invoice.model_dump(mode="python")
        payload["bucket_event_ids"] = list(result.bucket_event_ids)
        lines = catalogue_invoice_lines(invoice)
        lines.append(f"bucket_event_ids	{','.join(result.bucket_event_ids)}")
        emit_envelope(
            ctx,
            command="ledger.invoice.update",
            result=CatalogueInvoiceUpdatePayload.model_validate(payload),
            lines=lines,
        )
    except typer.Exit:
        raise
    except Exception:
        raise submitted_operation_error(
            completed.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=completed.terminal_condition,
            effect=completed.effect,
            refusal_code=completed.refusal_code,
        ) from None


def _submit_invoice_update(
    ctx: typer.Context, invoice_id: str, patch: CatalogueInvoicePatch, *, figures_stdin: bool
) -> tuple[RegisteredOperationCompletion[InvoiceUpdateResult], InvoiceUpdateResult]:
    """Validate metadata and present worker refusals according to the input channel."""
    if not patch.model_fields_set and not figures_stdin:
        empty_patch = InvoiceValidationError(
            translated_message="application.invoices.lifecycle.errors.empty_invoice_patch",
            context={"invoice_id": invoice_id},
        )
        if (refusal := ledger_invoice_validation_no_recovery(empty_patch)) is not None:
            raise refusal from None
        raise empty_patch
    try:
        return update_invoice_catalogue(
            ctx,
            invoice_id=invoice_id,
            patch=InvoiceUpdatePatch.from_patch(patch) if patch.model_fields_set else None,
            figures_stdin=figures_stdin,
        )
    except CliRecordedOperationError as refused:
        if figures_stdin:
            raise
        _raise_invoice_update_validation(ctx, refused)


def _invoice_add_request(
    *,
    bucket_id: str,
    iva_category: IvaCategory | None,
    kind: InvoiceKind,
    counterparty_name: str,
    invoice_number: str,
    invoice_date: str,
    taxable_base: str | None,
    country_code: str,
    iva_rate: str | None,
    currency: str,
    operation_type: IntracomOperationType | None,
    operation_date: str | None,
    retention_rate: str | None,
    retention_amount: str | None,
    invoice_class: str | None,
    counterparty_nif: str | None,
    series: str | None,
    rectifies_invoice_number: str | None,
    rectification_method: str | None,
    rectification_cause: str | None,
    rectification_direction: str | None,
    document_received_on: str | None,
    issuer_increase_election: str | None,
    issuer_minoracion_election: str | None,
    issuer_minoracion_regularisation_year: int | None,
    issuer_minoracion_regularisation_period: str | None,
    recipient_increase_year: int | None,
    recipient_increase_period: str | None,
    exercised_deduction_year: int | None,
    exercised_deduction_period: str | None,
    art_80_tres_obligations_attested: bool | None,
    recargo: str | None,
    fx_rate: str | None,
    arrendamiento_local_negocio: bool,
    situacion_inmueble: str | None,
    referencia_catastral: str | None,
    line: tuple[str, ...],
    notes: str,
    iva_amount: str | None,
    total: str | None,
) -> InvoiceAddRequest:
    """Construct the exact registered request from the already resolved CLI inputs."""

    def public_amount(raw: str | None, *, label: str) -> PublicDecimal | None:
        parsed = parse_optional_decimal_amount(raw, label=label)
        return None if parsed is None else PublicDecimal(decimal=str(parsed))

    structured_lines = _parse_invoice_lines(line)
    parsed_taxable_base, parsed_iva_rate = invoice_draft_base_and_rate(
        has_lines=bool(structured_lines), taxable_base=taxable_base, iva_rate=iva_rate
    )
    require_invoice_draft_base(has_lines=bool(structured_lines), taxable_base=parsed_taxable_base)
    request = InvoiceAddRequest(
        profile_id=UUID(bucket_id),
        kind=kind,
        counterparty_name=counterparty_name,
        counterparty_tax_id=counterparty_nif,
        counterparty_country=country_code,
        invoice_number=invoice_number,
        issued_at=parse_iso_date(invoice_date, label="invoice-date"),
        taxable_base=None if parsed_taxable_base is None else PublicDecimal(decimal=str(parsed_taxable_base)),
        iva_rate=None if parsed_iva_rate is None else PublicDecimal(decimal=str(parsed_iva_rate)),
        currency=invoice_currency(currency),
        notes=notes,
        iva_category=None if iva_category is None else str(iva_category),
        operation_type=operation_type,
        operation_date=(None if operation_date is None else parse_iso_date(operation_date, label="operation-date")),
        retention_rate=public_amount(retention_rate, label="retention-rate"),
        retention_amount=public_amount(retention_amount, label="retention-amount"),
        invoice_class=str(
            default_invoice_class(authority=require_governed_fact_authority(None, subject="ledger invoice add"))
            if invoice_class is None
            else require_invoice_class(
                invoice_class, authority=require_governed_fact_authority(None, subject="ledger invoice add")
            )
        ),
        series=series,
        rectifies_invoice_number=rectifies_invoice_number,
        rectification_method=rectification_method,
        rectification_cause=rectification_cause,
        rectification_direction=rectification_direction,
        document_received_on=(
            None if document_received_on is None else parse_iso_date(document_received_on, label="document-received-on")
        ),
        issuer_increase_election=issuer_increase_election,
        issuer_minoracion_election=issuer_minoracion_election,
        issuer_minoracion_regularisation_period=_elected_period_text(
            issuer_minoracion_regularisation_period, year=issuer_minoracion_regularisation_year
        ),
        recipient_increase_period=_elected_period_text(recipient_increase_period, year=recipient_increase_year),
        exercised_deduction_period=_elected_period_text(exercised_deduction_period, year=exercised_deduction_year),
        art_80_tres_obligations_attested=art_80_tres_obligations_attested,
        recargo_amount=public_amount(recargo, label="recargo"),
        business_premises_lease=InvoiceAddBusinessPremisesLease.from_inputs(
            lease_selected=arrendamiento_local_negocio,
            situacion_inmueble=situacion_inmueble,
            referencia_catastral=referencia_catastral,
        ),
        lines=tuple(InvoiceAddLine.from_invoice_line(item) for item in structured_lines),
        declared_fx_rate=_declared_fx_rate(fx_rate),
        iva_amount=public_amount(iva_amount, label="iva-amount"),
        total=public_amount(total, label="total"),
    )
    return request


def _elected_period(period: str | None, *, year: int | None) -> Period | None:
    """One elected declaración-liquidación from its year and bare AEAT token, or ``None``.

    The pair is read by the one CLI period grammar, so a calendar shape refuses
    with the message naming the AEAT tokens, a token with no year refuses there,
    and a year with no token refuses here rather than selecting a cadence the
    operator did not state.
    """
    if period is None and year is not None:
        raise bad(tr("cli.app.ledger.invoice.elected_year_without_period", year=str(year)))
    return optional_canonical_period(period, year=year)


def _elected_period_text(period: str | None, *, year: int | None) -> str | None:
    """The same elected period as the display string the public request schema carries."""
    resolved = _elected_period(period, year=year)
    return None if resolved is None else str(resolved)


def _declared_fx_rate(raw: str | None) -> PublicDecimal | None:
    """Parse a stated exchange rate in the rate grammar; the worker refuses one not above zero."""
    return None if raw is None else PublicDecimal(decimal=str(parse_fraction(raw, label="fx-rate")))


#: The invoice record fields this command states under an option of another name.
_ADD_OPTION_FOR_FIELD: Final = {
    "base_total": "taxable_base",
    "grand_total": "total",
    "counterparty_country": "country_code",
    "counterparty_tax_id": "counterparty_nif",
    "declared_fx_rate": "fx_rate",
    "issued_at": "invoice_date",
    "lines": "line",
    "recargo_amount": "recargo",
}


def _options_for_fields(ctx: typer.Context, fields: Sequence[str]) -> tuple[str, ...]:
    """The command's own options that state ``fields``; a field it has no option for names none."""
    options = {
        param.name: next((flag for flag in param.opts if flag.startswith("--")), param.opts[0])
        for param in ctx.command.params
        if param.param_type_name == "option"
    }
    named = (options.get(_ADD_OPTION_FOR_FIELD.get(field, field)) or options.get(field) for field in fields)
    return tuple(dict.fromkeys(option for option in named if option is not None))


_INVOICE_VALIDATION_CODE: Final = "ERROR_INVOICE_VALIDATION"
_INVOICE_ADD_REFUSAL_WORDS: Final = {
    "duplicate_invoice": "application.invoices.creation.errors.duplicate_invoice",
    "invoice_number_already_recorded": INVOICE_NUMBER_RECORDED_LOCALE_KEY,
}


def _refused_fields(context: Mapping[str, object]) -> tuple[str, ...]:
    stated = context.get("fields", ())
    if isinstance(stated, str):
        return tuple(field.strip() for field in stated.split(",") if field.strip())
    if isinstance(stated, tuple | list):
        return tuple(str(field) for field in stated)
    return ()


def _raise_invoice_update_validation(ctx: typer.Context, refused: CliRecordedOperationError) -> Never:
    """Add to a refused correction the options that state the fields its rule names, as the add does."""
    context = dict(refused.context or {})
    options = _options_for_fields(ctx, _refused_fields(context))
    if refused.recorded_code != _INVOICE_VALIDATION_CODE or not options:
        raise refused
    context["options"] = ",".join(options)
    hint = tr("cli.app.ledger.invoice.add_refused_options", options=", ".join(options))
    error = CliRefusedBoundaryError(message=f"{resolve_error_message(refused)} {hint}", context=context)
    raise ledger_cli_no_recovery(
        error,
        condition=CliExceptionPrecondition.LEDGER_INVOICE_VALID,
        facts={"invoice_valid": False},
    ) from None


def _raise_invoice_add_validation(
    ctx: typer.Context, completed: RegisteredOperationCompletion[InvoiceAddResult], added: InvoiceAddResult
) -> Never:
    """Keep the exact invoice validation refusal, the rule's words and fields, and the complete settled receipt."""
    details: dict[str, str] = {
        "operation_id": str(completed.operation_id),
        "terminal_condition": completed.terminal_condition.value,
        "effect": completed.effect.value,
        "refusal_code": completed.refusal_code or "",
    }
    if added.invoice_id is not None:
        details["invoice_id"] = added.invoice_id
    if added.validation_code is not None:
        details["validation_code"] = added.validation_code
    options = _options_for_fields(ctx, added.refusal_fields)
    if added.refusal_fields:
        details["fields"] = ",".join(added.refusal_fields)
    if options:
        details["options"] = ",".join(options)
    if added.refusal_words is not None:
        # The worker worded the rule that refused the invoice; the command adds where to state its fields.
        hint = tr("cli.app.ledger.invoice.add_refused_options", options=", ".join(options)) if options else ""
        error = CliRefusedBoundaryError(message=" ".join(filter(None, (added.refusal_words, hint))), context=details)
    else:
        error = CliRefusedBoundaryError(
            translated_message=_INVOICE_ADD_REFUSAL_WORDS.get(
                added.validation_code or "", "errors.refused.refused_cli_validation_boundary"
            ),
            context=details,
        )
    raise ledger_cli_no_recovery(
        error,
        condition=CliExceptionPrecondition.LEDGER_INVOICE_VALID,
        facts={"invoice_valid": False},
    ) from None
