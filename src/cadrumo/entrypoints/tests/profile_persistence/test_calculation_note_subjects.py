"""Every note the latest calculation leaves on the check view names its subject and where to act on it.

A quarter is calculated from linked invoices through the real source mesh, the
real encrypted store and the published authority, then the form the desktop
reads is loaded and its check lines are read as the filer reads them. A note
whose diagnostic names a movement, an invoice or a source owned by the ledger
must not read as being about the whole declaration with nothing to open.

Synthetic invoices and movements only; no doubles.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from cadrumo.adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.invoices.transaction_linking import link_invoice_transaction_catalogues
from cadrumo.application.modelo.calculation_bucket_actions import (
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.source_policy import SourceSurface
from cadrumo.application.modelo.work_form_findings import ModeloFormAttention
from cadrumo.application.modelo.work_form_issue_lines import ModeloFormIssueLine, form_issue_lines
from cadrumo.application.modelo.work_form_service import load_modelo_work_form
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.i18n.render import tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.domain.user_profile.tests.imputation_criterion_facts import cash_criterion_facts
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....domain.calculations.registry.authority import bundled_indexed_authority
from .ready_profile_taxpayer import ready_profile_tax_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444440054"
_QUARTER = "3T"

#: kind, number, (month, day) in the filing year, counterparty, tax id, base.
_Row = tuple[InvoiceKind, str, tuple[int, int], str, str, Decimal]

_SALE = (InvoiceKind.ISSUED, "V-0301", (7, 15), "Alfa SL", "B00010009", Decimal("1000.00"))
_PURCHASE = (InvoiceKind.RECEIVED, "C-0301", (8, 5), "Cloud Ejemplo SA", "A00010025", Decimal("200.00"))
#: A sale of the previous quarter, already declared there.
_EARLIER_SALE = (InvoiceKind.ISSUED, "V-0201", (5, 10), "Alfa SL", "B00010009", Decimal("300.00"))


@cache
def _year() -> int:
    """The newest supported filing year, read from the registry envelope."""
    return filing_year_envelope().horizon


def _t0() -> datetime:
    """When the records were kept: just after the third quarter ends."""
    return datetime(_year(), 10, 2, 9, 0, tzinfo=UTC)


def _t1() -> datetime:
    return datetime(_year(), 10, 2, 10, 0, tzinfo=UTC)


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        yield profile.repository


def _invoice(row: _Row) -> Invoice:
    kind, number, (month, day), name, tax_id, base = row
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=kind,
            counterparty_name=name,
            counterparty_tax_id=tax_id,
            counterparty_country="ES",
            invoice_number=number,
            issued_at=date(_year(), month, day),
            taxable_base=base,
            iva_rate=Decimal("21"),
            currency="EUR",
            retention_amount=None,
            iva_category=IvaCategory("domestic_general"),
            rate_provider=build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation).rate_provider,
            operation=operation,
        )


def _movement(invoice: Invoice) -> Transaction:
    """The business movement that paid ``invoice``, with no IVA figure of its own."""
    issued = invoice.kind is InvoiceKind.ISSUED
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=f"banco-{invoice.invoice_number}",
                booked_date=invoice.issued_at,
                value_date=invoice.issued_at,
                amount=invoice.grand_total,
                currency="EUR",
                counterparty=invoice.counterparty_name,
                description=f"{'COBRO' if issued else 'PAGO'} {invoice.counterparty_name} {invoice.invoice_number}",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="d" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_t0(),
                    provider_name="banco-sintetico",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING if issued else TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": None if issued else SpendingCategory.from_registry("software_suscripcion"),
            "classified_at": _t0(),
            "classified_by": "manual",
        },
    )


def _unlinked_expense() -> Transaction:
    """A business expense movement with no invoice linked and no base imponible stated."""
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id="banco-sin-factura-0301",
                booked_date=date(_year(), 9, 10),
                value_date=date(_year(), 9, 10),
                amount=Decimal("121.00"),
                currency="EUR",
                counterparty="Papeleria Ejemplo SL",
                description="PAGO Papeleria Ejemplo SL",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="d" * 64,
                    source_row_index=2,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_t0(),
                    provider_name="banco-sintetico",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": SpendingCategory.from_registry("software_suscripcion"),
            "classified_at": _t0(),
            "classified_by": "manual",
        },
    )


def _opening_balance(period: Period, year: int) -> IvaCompensationReconciliationDecision:
    """The earlier quarters' IVA balance carried into this one, as the operator registered it."""
    amount = Decimal("40.00")
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=ready_profile_tax_id(),
        target_year=year,
        target_period=period,
        target_registry_snapshot_ref=published_authority_operation()
        .snapshot("303", filing_year=year, period=_QUARTER)
        .snapshot_ref,
        source_registry_snapshot_refs=(),
        selected_authority="aeat_wallet",
        selected_amount=amount,
        wallet_amount=amount,
        local_recurrence_amount=None,
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="aeat_wallet_validated",
        wallet_captured_at=_t1(),
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=amount,
                source_locator="aeat-wallet:synthetic-fixture",
                captured_at=_t1(),
                registry_snapshot_refs=(),
            ),
        ),
        decided_at=_t1(),
    )


@dataclass(frozen=True)
class _Calculated:
    lines: tuple[ModeloFormIssueLine, ...]
    movement_by_invoice: dict[str, str]


def _calculated_lines(
    secure_objects: SecureObjectRepository,
    operation: PinnedAuthorityOperation,
    *,
    modelo: str,
    rows: tuple[_Row, ...],
    unlinked: tuple[Transaction, ...] = (),
) -> _Calculated:
    """Seed ``rows`` as linked invoices and movements and ``unlinked`` as movements alone, calculate the quarter
    and read its check lines in Spanish."""
    year = _year()
    seed_ready_profile(bucket_id=_BUCKET, at=_t0(), facts=cash_criterion_facts(year) if modelo == "130" else ())
    work_units = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    calculations = CalculationRevisionCatalogueRepository(objects=secure_objects)
    events = BucketEventHistoryRepository(objects=secure_objects)
    transactions_repo = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    invoices_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    invoices, transactions = InvoiceCatalogue(), TransactionCatalogue()
    movement_by_invoice: dict[str, str] = {}
    for row in rows:
        invoice = _invoice(row)
        movement = _movement(invoice)
        invoices = InvoiceCatalogue.model_validate({"invoices": {**invoices.invoices, invoice.invoice_id: invoice}})
        transactions = TransactionCatalogue.model_validate(
            {**{t.transaction_id: t for t in transactions.values()}, movement.transaction_id: movement}
        )
        linked = link_invoice_transaction_catalogues(
            invoices, transactions, invoice_id=invoice.invoice_id, transaction_id=movement.transaction_id
        )
        invoices, transactions = linked.invoices, linked.transactions
        movement_by_invoice[invoice.invoice_number] = movement.transaction_id
    invoices_repo.save(invoices, operation=operation)
    transactions_repo.save(
        TransactionCatalogue.model_validate(
            {
                **{t.transaction_id: t for t in transactions.values()},
                **{t.transaction_id: t for t in unlinked},
            }
        ),
        operation=operation,
    )
    period = Period.from_year_and_code(year, _QUARTER)
    decision = _opening_balance(period, year) if modelo == "303" else None
    if decision is not None:
        IvaWalletDecisionRepository(objects=secure_objects, operation=operation).save_decision(decision)
    snapshot = published_authority_operation().snapshot(modelo, filing_year=year, period=_QUARTER)
    unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo=modelo,
        filing_year=year,
        period=period,
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=work_units, bucket_event_repository=events),
        clock=_t0(),
        operation=operation,
    )
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        bucket_event_repository=events,
        transaction_repository=transactions_repo,
        invoice_repository=invoices_repo,
    ) as ports:
        calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            unit.work_unit_id,
            actor="operator-A",
            binding_values=({"modelo-130-pagos-fraccionados-anteriores": Decimal("0.00")} if modelo == "130" else {}),
            iva_compensation_decision=decision,
            ports=ports,
            filing_instance_evidence=(
                general_m303_filing_evidence(period, reference="test:note-subjects", operation=operation)
                if modelo == "303"
                else None
            ),
            clock=_t1(),
        )
    form = load_modelo_work_form(
        unit.bucket_id,
        unit.modelo,
        unit.filing_year,
        unit.period,
        operation=operation,
        work_unit_repository=work_units,
        calculation_repository=calculations,
        verification_repository=VerificationReportCatalogueRepository(objects=secure_objects),
        admission=None,
        language=OutputLanguage.ES,
    ).form
    return _Calculated(form_issue_lines(form, OutputLanguage.ES), movement_by_invoice)


def _whole_declaration() -> str:
    return tr("workspace.modelo.issues.where.declaration", locale=OutputLanguage.ES.value)


def test_a_row_of_an_earlier_quarter_is_left_out_by_name_and_nothing_reads_as_missing(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """A sale dated in the second quarter belongs to that quarter: the third says so and asks for nothing."""
    calculated = _calculated_lines(secure_objects, operation, modelo="303", rows=(_SALE, _PURCHASE, _EARLIER_SALE))
    notes = [line for line in calculated.lines if line.from_calculation]

    (outside,) = [line for line in notes if "fuera de este periodo" in line.message]
    assert outside.level is ModeloFormAttention.INFO
    assert "1" in outside.message
    assert f"10 may {_year()}" in outside.message
    assert outside.surface is SourceSurface.LEDGER
    assert outside.where == tr("workspace.modelo.issues.where.records", locale=OutputLanguage.ES.value)
    assert not [line for line in notes if line.level is ModeloFormAttention.MISSING and line.box is None]
    assert not [line for line in notes if line.where == _whole_declaration()]


def test_a_note_about_one_movement_leads_to_that_movement(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """A Modelo 130 expense movement with no base and no invoice is named by a note that opens it in the Libro."""
    expense = _unlinked_expense()
    calculated = _calculated_lines(
        secure_objects, operation, modelo="130", rows=(_SALE, _PURCHASE), unlinked=(expense,)
    )
    notes = [line for line in calculated.lines if line.from_calculation]

    paying = expense.transaction_id
    (about_movement,) = [line for line in notes if line.movement is not None]
    assert about_movement.movement is not None
    assert about_movement.movement.transaction_id == paying
    assert about_movement.movement.words == tr(
        "application.modelo.projection_words.next_step.open_movement", locale=OutputLanguage.ES.value
    )
    assert about_movement.surface is SourceSurface.LEDGER
    assert about_movement.where == tr("workspace.modelo.issues.where.records", locale=OutputLanguage.ES.value)
    assert not [line for line in notes if line.where == _whole_declaration()]
