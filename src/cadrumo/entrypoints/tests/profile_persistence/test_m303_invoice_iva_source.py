"""The Libro de facturas drives Modelo 303; linked bank movements are its payments.

A taxpayer classifies the quarter's bank movements as business, records the
quarter's invoices and links each invoice to the movement that paid it. No
movement carries a base, rate or cuota of its own: the invoice is the IVA
document (LIVA art. 75 for accrual, art. 97 and RIVA art. 99 for deduction),
and the movement only evidences payment.

The figures are a miniature of an independent oracle computed from official
instructions alone, never from this application: 303 2025 1T declares base
6000.00 and cuota 1260.00 at 21 % (07, 09), a deductible domestic base 2550.00
with cuota 535.50 (28, 29), an intra-community supply of 1500.00 (59), and a
result of 724.50 (46, 71).

Real encrypted store, real published authority, real calculation engine, real
reciprocal link. No doubles.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.calculation_observations import IvaWalletDecisionRepository
from cadrumo.adapters.persistence.profile.catalogue_creation import build_catalogue_creation_ports
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_verification_reports import VerificationReportCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.tests.event_history_adoption import adopt_event_history
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.calculations.tests.filing_evidence import general_m303_filing_evidence
from cadrumo.application.invoices.catalogue_creation import build_catalogue_invoice
from cadrumo.application.invoices.transaction_linking import link_invoice_transaction_catalogues
from cadrumo.application.ledger.preflight import (
    LedgerPreflightIssueReason,
    LedgerPreflightReport,
    preflight_ledger_tax_readiness,
)
from cadrumo.application.modelo.action_errors import ModeloLedgerPreflightBlockedError
from cadrumo.application.modelo.calculation_bucket_actions import (
    BucketAggregationCalculationResult,
    calculate_modelo_revision_from_bucket_aggregation_with_diagnostics,
)
from cadrumo.application.modelo.calculation_operation import (
    ModeloWorkCalculateExecutor,
    build_modelo_work_calculate_definition,
    build_modelo_work_calculate_registration,
)
from cadrumo.application.modelo.m303_filing_answer_contracts import ModeloWorkCalculateOrdinaryM303EvidenceRequestV2
from cadrumo.application.modelo.operation_shared import MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID
from cadrumo.application.modelo.work_calculation_contracts import (
    ModeloWorkCalculateRequest,
)
from cadrumo.application.modelo.work_lifecycle import create_work_unit
from cadrumo.application.modelo.work_lifecycle_ports import WorkLifecyclePorts
from cadrumo.application.modelo.workbench_read import (
    ModeloFormLedgerHold,
    ModeloWorkbenchLedgerPorts,
    ModeloWorkbenchReadPorts,
    read_modelo_workbench_form,
)
from cadrumo.application.operations.error_detail import OperationErrorDetailKind, OperationErrorDetailV1
from cadrumo.application.operations.models import OperationRequest, OperationTerminalReceipt
from cadrumo.application.operations.next_step import OperationOpenMovementStepV1
from cadrumo.application.operations.public_period import PublicPeriod
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.tests.operation_host_fakes import (
    IrreversibleSectionGrant,
    RecordingEvents,
    RecordingOperands,
    executor_context,
)
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.errors.error_codes import ErrorCategory, get_registered_error_code
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.models import Invoice
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.iva_compensation.reconciliation import (
    IvaCompensationAuthoritySource,
    IvaCompensationReconciliationDecision,
)
from cadrumo.domain.modelos.work_unit import WorkUnit
from cadrumo.domain.transactions.enums import BusinessClassification, TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from cadrumo.entrypoints.tests.dependency_operation_gating_support import (
    settle_to_error_detail,
    supervisor_with_projections,
)
from cadrumo.entrypoints.tests.production_operation_registry import production_operation_registry
from cadrumo.entrypoints.tests.profile_persistence.file_flow_test_support import calculation_ports_for_test

from ....adapters.persistence.profile.tests.published_authority_support import published_authority_operation
from ....adapters.persistence.profile.tests.ready_profile_support import seed_ready_profile
from ....domain.calculations.registry.authority import bundled_indexed_authority
from ....domain.transactions.ledger_walk import every_transaction
from .ready_profile_taxpayer import ready_profile_tax_id

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_BUCKET = "44444444-4444-4444-8444-444444444303"
_YEAR = 2025
_T0 = datetime(2025, 4, 2, 9, 0, tzinfo=UTC)
_T1 = datetime(2025, 4, 2, 10, 0, tzinfo=UTC)

#: Issued invoices: number, date, counterparty, tax id, country, base, rate %, retención.
_ISSUED: tuple[tuple[str, date, str, str, str, Decimal, Decimal | None, Decimal], ...] = (
    ("2025-001", date(2025, 1, 15), "Alfa SL", "B00010009", "ES", Decimal("2000.00"), Decimal("21"), Decimal("300.00")),
    ("2025-002", date(2025, 1, 31), "Kunde GmbH", "DE123456788", "DE", Decimal("1500.00"), None, Decimal("0")),
    ("2025-003", date(2025, 2, 14), "Beta SL", "B00010017", "ES", Decimal("2000.00"), Decimal("21"), Decimal("300.00")),
    ("2025-004", date(2025, 3, 14), "Alfa SL", "B00010009", "ES", Decimal("2000.00"), Decimal("21"), Decimal("300.00")),
)
#: Received invoices, same shape.
_RECEIVED: tuple[tuple[str, date, str, str, str, Decimal, Decimal | None, Decimal], ...] = (
    (
        "CLO-2025-001",
        date(2025, 1, 5),
        "Cloud Ejemplo SA",
        "A00010025",
        "ES",
        Decimal("250.00"),
        Decimal("21"),
        Decimal("0"),
    ),
    (
        "INM-2025-001",
        date(2025, 1, 20),
        "Inmobiliaria Ficticia SL",
        "B00010033",
        "ES",
        Decimal("500.00"),
        Decimal("21"),
        Decimal("95.00"),
    ),
    (
        "CLO-2025-002",
        date(2025, 2, 5),
        "Cloud Ejemplo SA",
        "A00010025",
        "ES",
        Decimal("250.00"),
        Decimal("21"),
        Decimal("0"),
    ),
    (
        "INM-2025-002",
        date(2025, 2, 20),
        "Inmobiliaria Ficticia SL",
        "B00010033",
        "ES",
        Decimal("500.00"),
        Decimal("21"),
        Decimal("95.00"),
    ),
    (
        "GES-2025-001",
        date(2025, 2, 28),
        "Gestoría Ejemplo SLP",
        "B00010041",
        "ES",
        Decimal("300.00"),
        Decimal("21"),
        Decimal("45.00"),
    ),
    (
        "CLO-2025-003",
        date(2025, 3, 5),
        "Cloud Ejemplo SA",
        "A00010025",
        "ES",
        Decimal("250.00"),
        Decimal("21"),
        Decimal("0"),
    ),
    (
        "INM-2025-003",
        date(2025, 3, 20),
        "Inmobiliaria Ficticia SL",
        "B00010033",
        "ES",
        Decimal("500.00"),
        Decimal("21"),
        Decimal("95.00"),
    ),
)

#: The oracle's 303 2025 1T, from official instructions only. The form prints the
#: régimen general result as [46]; the registry holds it as a computed box under its role.
_ORACLE: dict[str, Decimal] = {
    "07": Decimal("6000.00"),
    "09": Decimal("1260.00"),
    "28": Decimal("2550.00"),
    "29": Decimal("535.50"),
    "iva.resultado-regimen-general": Decimal("724.50"),
    "59": Decimal("1500.00"),
    "71": Decimal("724.50"),
}


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as profile:
        adopt_event_history(profile.bucket_id)
        yield profile.repository


def _invoice(
    row: tuple[str, date, str, str, str, Decimal, Decimal | None, Decimal],
    *,
    kind: InvoiceKind,
) -> Invoice:
    number, issued_at, name, tax_id, country, base, rate, retention = row
    intra_community = country != "ES"
    with bundled_indexed_authority().operation() as operation:
        return build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=kind,
            counterparty_name=name,
            counterparty_tax_id=tax_id,
            counterparty_country=country,
            invoice_number=number,
            issued_at=issued_at,
            taxable_base=base,
            iva_rate=rate,
            currency="EUR",
            retention_amount=retention or None,
            iva_category=IvaCategory("intra_community_service_supply")
            if intra_community
            else IvaCategory("domestic_general"),
            rate_provider=build_catalogue_creation_ports(bucket_id=_BUCKET, operation=operation).rate_provider,
            operation=operation,
        )


#: The expense category the person gives each supplier's movements, as in APP-QA.
_EXPENSE_CATEGORY = {
    "CLO": SpendingCategory.from_registry("software_suscripcion"),
    "INM": SpendingCategory.from_registry("arrendamiento_local"),
    "GES": SpendingCategory.from_registry("asesoria_fiscal"),
}


def _movement(invoice: Invoice) -> Transaction:
    """The bank movement that paid ``invoice``: business, and no IVA figure of its own."""
    retention = invoice.retention_amount or Decimal("0")
    issued = invoice.kind is InvoiceKind.ISSUED
    gross = invoice.grand_total - retention
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id=f"banco-{invoice.invoice_number}",
                booked_date=invoice.issued_at,
                value_date=invoice.issued_at,
                amount=gross,
                currency="EUR",
                counterparty=invoice.counterparty_name,
                description=f"{'TRANSF RECIBIDA' if issued else 'PAGO'} {invoice.counterparty_name} {invoice.invoice_number}",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="e" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_T0,
                    provider_name="banco-sintetico",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING if issued else TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "category_id": None if issued else _EXPENSE_CATEGORY[invoice.invoice_number.split("-", 1)[0]],
            "classified_at": _T0,
            "classified_by": "manual",
        },
    )


def _wallet_decision(operation: PinnedAuthorityOperation) -> IvaCompensationReconciliationDecision:
    del operation
    return IvaCompensationReconciliationDecision(
        taxpayer_nif=ready_profile_tax_id(),
        target_year=_YEAR,
        target_period=Period.from_year_and_code(_YEAR, "1T"),
        target_registry_snapshot_ref=published_authority_operation()
        .snapshot("303", filing_year=_YEAR, period="1T")
        .snapshot_ref,
        source_registry_snapshot_refs=(),
        selected_authority="aeat_wallet",
        selected_amount=Decimal("0.00"),
        wallet_amount=Decimal("0.00"),
        local_recurrence_amount=None,
        override_amount=None,
        divergence="match",
        blocked=False,
        stale_wallet=False,
        reason_identity="aeat_wallet_validated",
        wallet_captured_at=_T1,
        authority_sources=(
            IvaCompensationAuthoritySource(
                source_kind="aeat_wallet",
                amount=Decimal("0.00"),
                source_locator="aeat-wallet:synthetic-fixture",
                captured_at=_T1,
                registry_snapshot_refs=(),
            ),
        ),
        decided_at=_T1,
    )


@dataclass(frozen=True)
class _Quarter:
    """The seeded quarter: its stores, work unit and the wallet decision calculation reads."""

    work_unit: WorkUnit
    work_units: WorkUnitCatalogueRepository
    calculations: CalculationRevisionCatalogueRepository
    events: BucketEventHistoryRepository
    transactions: TransactionCatalogueRepository
    invoices: InvoiceCatalogueRepository
    decision: IvaCompensationReconciliationDecision
    movement_by_invoice: dict[str, str]


def _seed_linked_quarter(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
    received: tuple[tuple[str, date, str, str, str, Decimal, Decimal | None, Decimal], ...] = _RECEIVED,
) -> _Quarter:
    seed_ready_profile(bucket_id=_BUCKET, at=_T0)
    wu_repo = WorkUnitCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    cr_repo = CalculationRevisionCatalogueRepository(objects=secure_objects)
    event_repo = BucketEventHistoryRepository(objects=secure_objects)
    tx_repo = TransactionCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=secure_objects)
    decision = _wallet_decision(operation)
    IvaWalletDecisionRepository(objects=secure_objects, operation=operation).save_decision(decision)

    invoices = InvoiceCatalogue()
    transactions = TransactionCatalogue()
    movement_by_invoice: dict[str, str] = {}
    for kind, rows in ((InvoiceKind.ISSUED, _ISSUED), (InvoiceKind.RECEIVED, received)):
        for row in rows:
            invoice = _invoice(row, kind=kind)
            movement = _movement(invoice)
            invoices = InvoiceCatalogue.model_validate({"invoices": {**invoices.invoices, invoice.invoice_id: invoice}})
            transactions = TransactionCatalogue.model_validate(
                {**{t.transaction_id: t for t in transactions.values()}, movement.transaction_id: movement},
            )
            linked = link_invoice_transaction_catalogues(
                invoices,
                transactions,
                invoice_id=invoice.invoice_id,
                transaction_id=movement.transaction_id,
            )
            invoices, transactions = linked.invoices, linked.transactions
            movement_by_invoice[invoice.invoice_number] = movement.transaction_id
    invoice_repo.save(invoices, operation=operation)
    tx_repo.save(transactions, operation=operation)

    snapshot = published_authority_operation().snapshot("303", filing_year=_YEAR, period="1T")
    work_unit = create_work_unit(
        bucket_id=_BUCKET,
        modelo="303",
        filing_year=_YEAR,
        period=Period.from_year_and_code(_YEAR, "1T"),
        revision_id=snapshot.revision.id,
        ports=WorkLifecyclePorts(work_unit_repository=wu_repo, bucket_event_repository=event_repo),
        clock=_T0,
        operation=operation,
    )
    return _Quarter(
        work_unit=work_unit,
        work_units=wu_repo,
        calculations=cr_repo,
        events=event_repo,
        transactions=tx_repo,
        invoices=invoice_repo,
        decision=decision,
        movement_by_invoice=movement_by_invoice,
    )


def _calculate(quarter: _Quarter, *, operation: PinnedAuthorityOperation) -> BucketAggregationCalculationResult:
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=quarter.work_units,
        calculation_repository=quarter.calculations,
        bucket_event_repository=quarter.events,
        transaction_repository=quarter.transactions,
        invoice_repository=quarter.invoices,
    ) as ports:
        return calculate_modelo_revision_from_bucket_aggregation_with_diagnostics(
            quarter.work_unit.work_unit_id,
            actor="operator-A",
            binding_values={
                "modelo-303-compensacion-pendiente-anteriores": Decimal("0.00"),
                "modelo-303-autoconsumo-promotor-base": Decimal("0.00"),
            },
            iva_compensation_decision=quarter.decision,
            ports=ports,
            filing_instance_evidence=general_m303_filing_evidence(
                quarter.work_unit.period, reference="test:invoice-iva-source", operation=operation
            ),
            clock=_T1,
        )


def _calculate_linked_quarter(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> BucketAggregationCalculationResult:
    return _calculate(_seed_linked_quarter(secure_objects, operation=operation), operation=operation)


def _readiness(quarter: _Quarter, *, operation: PinnedAuthorityOperation) -> LedgerPreflightReport:
    """The ledger's own readiness verdict, read through the check every readiness surface uses."""
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=quarter.work_units,
        calculation_repository=quarter.calculations,
        bucket_event_repository=quarter.events,
        transaction_repository=quarter.transactions,
        invoice_repository=quarter.invoices,
    ) as ports:
        return preflight_ledger_tax_readiness(
            bucket_id=_BUCKET,
            period=quarter.work_unit.period,
            usage_ratio_profile_loader=ports.usage_ratio_profile_loader,
            invoice_reader=quarter.invoices,
            operation=operation,
            transaction_repository=quarter.transactions,
        )


def _box(box: str) -> CasillaId:
    return validated_casilla_id(box, surface="test casilla id")


def test_linked_invoices_drive_the_quarter_to_the_oracle(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Every movement is linked and carries no IVA figure; the invoices alone reach the oracle."""
    result = _calculate_linked_quarter(secure_objects, operation=operation)
    values = result.revision.casilla_values

    declared = {box: Decimal(str(values[_box(box)])) for box in _ORACLE}
    assert declared == _ORACLE


def test_each_invoice_is_declared_once_and_no_movement_is_a_source(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The invoices are the IVA sources; the movements that paid them contribute nothing."""
    result = _calculate_linked_quarter(secure_objects, operation=operation)

    iva_sources = {
        provenance.source_ref
        for provenance in result.revision.source_provenance
        if provenance.contributor_source_kind == "ledger_iva_aggregation"
    }
    assert iva_sources
    assert all(source.startswith("invoice:") for source in iva_sources), sorted(iva_sources)
    assert len({source.split(":")[1] for source in iva_sources}) == len(_ISSUED) + len(_RECEIVED)


#: A received invoice whose line reaches the escaso valor threshold of LIVA art. 108.Dos.5.º:
#: from its figures alone the good may be a bien de inversión, so the invoice cannot ground
#: the deduction family and the person classifies the movement that paid it.
_EQUIPMENT = (
    "CLO-2025-004",
    date(2025, 3, 10),
    "Cloud Ejemplo SA",
    "A00010025",
    "ES",
    Decimal("3005.06"),
    Decimal("21"),
    Decimal("0"),
)


def test_readiness_and_calculation_refuse_the_same_movement(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The ledger never calls a quarter ready that calculation then refuses, and both name the movement."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation, received=(*_RECEIVED, _EQUIPMENT))
    paying = quarter.movement_by_invoice[_EQUIPMENT[0]]

    report = _readiness(quarter, operation=operation)
    with pytest.raises(ModeloLedgerPreflightBlockedError) as refused:
        _calculate(quarter, operation=operation)

    assert not report.ready
    assert [(issue.transaction_id, issue.reason) for issue in report.issues] == [
        (paying, LedgerPreflightIssueReason.INVOICE_DEDUCTION_FAMILY_UNRESOLVED)
    ]
    step = refused.value.operation_next_step(OutputLanguage.ES)
    assert isinstance(step, OperationOpenMovementStepV1)
    assert step.transaction_id == paying
    # The door opens the Libro on the quarter its movement was paid in, the equipment invoice's March.
    assert step.period == PublicPeriod(filing_year=_YEAR, code="1T")
    assert refused.value.translated_message == "application.modelo.errors.ledger_preflight_blocked_movement"
    assert not quarter.calculations.load(operation=operation).revisions


def _workbench_ledger_hold(quarter: _Quarter, *, operation: PinnedAuthorityOperation) -> ModeloFormLedgerHold | None:
    """The ledger hold the declaration's workbench read serves its to-do list, in Spanish."""
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=quarter.work_units,
        calculation_repository=quarter.calculations,
        bucket_event_repository=quarter.events,
        transaction_repository=quarter.transactions,
        invoice_repository=quarter.invoices,
    ) as ports:
        read = read_modelo_workbench_form(
            quarter.work_unit.work_unit_id,
            bucket_id=_BUCKET,
            ports=ModeloWorkbenchReadPorts(
                work_units=quarter.work_units,
                calculations=quarter.calculations,
                verifications=VerificationReportCatalogueRepository(bucket_id=_BUCKET),
                bucket_events=quarter.events,
                ledger=ModeloWorkbenchLedgerPorts(
                    transactions=quarter.transactions,
                    invoices=quarter.invoices,
                    usage_ratios=ports.usage_ratio_profile_loader,
                ),
            ),
            operation=operation,
            operation_contracts=production_operation_registry().public_contract_set,
            language=OutputLanguage.ES,
        )
    return read.ledger_hold


def test_the_to_do_list_names_the_movement_calculation_would_refuse(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Before calculating, the to-do list names the movement the refusal would name, with its door."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation, received=(*_RECEIVED, _EQUIPMENT))
    paying = quarter.movement_by_invoice[_EQUIPMENT[0]]

    hold = _workbench_ledger_hold(quarter, operation=operation)

    assert hold is not None
    assert hold.transaction_id == paying
    assert "PAGO Cloud Ejemplo SA CLO-2025-004" in hold.words
    assert "clasifica el movimiento" in hold.words
    assert paying not in hold.words
    assert "invoice_deduction_family_unresolved" not in hold.words
    assert "application." not in hold.words


#: A received invoice whose record states no IVA category: counted under no regime.
_UNCATEGORISED = (
    "PRB-2025-069",
    date(_YEAR, 2, 16),
    "Proveedor Prueba SL",
    "B00010058",
    "ES",
    Decimal("100.00"),
    Decimal("21"),
    Decimal("0"),
)


def _without_category(invoice: Invoice) -> Invoice:
    return invoice.model_copy(update={"iva_category": None})


def _add_unlinked_uncategorised_invoice(quarter: _Quarter, *, operation: PinnedAuthorityOperation) -> Invoice:
    """Store the uncategorised invoice with no movement paying it, and return it."""
    invoice = _without_category(_invoice(_UNCATEGORISED, kind=InvoiceKind.RECEIVED))
    stored = quarter.invoices.load(operation=operation)
    quarter.invoices.save(
        InvoiceCatalogue.model_validate({"invoices": {**stored.invoices, invoice.invoice_id: invoice}}),
        operation=operation,
    )
    return invoice


def test_the_to_do_list_names_and_opens_the_invoice_with_no_iva_category(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """An unpaid invoice with no IVA category is named by its own words, and its door is that invoice."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation)
    invoice = _add_unlinked_uncategorised_invoice(quarter, operation=operation)

    hold = _workbench_ledger_hold(quarter, operation=operation)

    assert hold is not None
    assert hold.invoice_id == invoice.invoice_id
    assert hold.transaction_id is None
    # The door opens the Libro on the quarter its issue date falls in, February's.
    assert hold.period == PublicPeriod(filing_year=_YEAR, code="1T")
    assert "la factura recibida PRB-2025-069 de Proveedor Prueba SL" in hold.words
    assert "121,00" in hold.words
    assert "no indica la categoría de IVA" in hold.words
    assert "su factura" not in hold.words
    assert invoice.invoice_id not in hold.words
    assert "application." not in hold.words


def test_calculation_refuses_naming_the_invoice_with_no_iva_category(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The refusal names the same invoice the to-do list names, and writes nothing."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation)
    _add_unlinked_uncategorised_invoice(quarter, operation=operation)

    with pytest.raises(ModeloLedgerPreflightBlockedError) as refused:
        _calculate(quarter, operation=operation)

    assert refused.value.translated_message == "application.modelo.errors.ledger_preflight_blocked_invoice"
    assert (refused.value.context or {}).get("invoice") == "la factura recibida PRB-2025-069 de Proveedor Prueba SL"
    assert not quarter.calculations.load(operation=operation).revisions


def test_a_paid_invoice_with_no_iva_category_is_named_as_the_invoice_not_its_movement(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The category is recorded on the invoice, so the hold opens the invoice even where a movement pays it."""
    paid = ("GES-2025-069", *_UNCATEGORISED[1:])
    quarter = _seed_linked_quarter(secure_objects, operation=operation, received=(*_RECEIVED, paid))
    stored = quarter.invoices.load(operation=operation)
    target = next(i for i in stored.invoices.values() if i.invoice_number == paid[0])
    quarter.invoices.save(
        InvoiceCatalogue.model_validate(
            {"invoices": {**stored.invoices, target.invoice_id: _without_category(target)}}
        ),
        operation=operation,
    )

    hold = _workbench_ledger_hold(quarter, operation=operation)

    assert hold is not None
    assert hold.invoice_id == target.invoice_id
    assert hold.transaction_id is None
    assert "la factura recibida GES-2025-069 de Proveedor Prueba SL" in hold.words


def test_a_ready_ledger_puts_nothing_on_the_to_do_list(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """The quarter calculation accepts holds nothing, so the to-do list adds no ledger line."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation)

    assert _workbench_ledger_hold(quarter, operation=operation) is None


def test_a_blocked_calculate_settles_refused_and_reports_no_effect(
    secure_objects: SecureObjectRepository,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """A blocked ledger is a refusal that wrote nothing, so the window never says records may have changed."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation, received=(*_RECEIVED, _EQUIPMENT))
    events = RecordingEvents()
    context = executor_context(
        MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
        profile_id=_BUCKET,
        operation=operation,
        cancellation=IrreversibleSectionGrant(),
        events=events,
        operands=RecordingOperands("e" * 64),
    )

    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=quarter.work_units,
        calculation_repository=quarter.calculations,
        bucket_event_repository=quarter.events,
        transaction_repository=quarter.transactions,
        invoice_repository=quarter.invoices,
    ) as ports:
        executor = ModeloWorkCalculateExecutor(
            calculation_action_ports_factory=lambda **_composition: ports,
            attachment_store_factory=lambda _bucket_id: AttachmentStore(),
        )
        request = OperationRequest(
            definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            subject_ref=quarter.work_unit.work_unit_id,
            payload=ModeloWorkCalculateRequest(
                work_unit_id=quarter.work_unit.work_unit_id,
                actor="operator-A",
                ordinary_m303_filing_evidence=ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
                    joint_return_elected=False
                ),
            ),
        )
        with pytest.raises(ModeloLedgerPreflightBlockedError) as refused:
            asyncio.run(executor.execute(request, context))

    assert get_registered_error_code(refused.value).category is ErrorCategory.REFUSED
    assert events.effects == []
    assert not quarter.calculations.load(operation=operation).revisions


def _with_unclassified_movement(quarter: _Quarter, *, operation: PinnedAuthorityOperation) -> str:
    """Add one 1T card payment nobody has classified yet, as APP-QA D44 recorded; return its id."""
    movement = Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id="banco-sin-clasificar-1T",
                booked_date=date(_YEAR, 2, 20),
                value_date=date(_YEAR, 2, 20),
                amount=Decimal("48.40"),
                currency="EUR",
                counterparty="Papeleria Ejemplo SL",
                description="PAGO TARJETA PAPELERIA EJEMPLO",
                provenance=RawProvenance(
                    source_path=Path(__file__),
                    source_sha256="f" * 64,
                    source_row_index=2,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=_T0,
                    provider_name="banco-sintetico",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.OUTGOING,
            "group_label": None,
            "source_jurisdiction": "ES",
        },
    )
    held = every_transaction(quarter.transactions, operation=operation)
    quarter.transactions.save(
        TransactionCatalogue.model_validate(
            {**{t.transaction_id: t for t in held.values()}, movement.transaction_id: movement},
        ),
        operation=operation,
    )
    return movement.transaction_id


def _settle_calculate_through_the_supervisor(
    quarter: _Quarter,
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[OperationTerminalReceipt, OperationErrorDetailV1]:
    """Submit the production calculate definition to a real supervisor and read its receipt and error detail."""
    with calculation_ports_for_test(
        bucket_id=_BUCKET,
        work_unit_repository=quarter.work_units,
        calculation_repository=quarter.calculations,
        bucket_event_repository=quarter.events,
        transaction_repository=quarter.transactions,
        invoice_repository=quarter.invoices,
    ) as ports:
        definition = build_modelo_work_calculate_definition(
            calculation_action_ports_factory=lambda **_composition: ports,
            attachment_store_factory=lambda _bucket_id: AttachmentStore(),
        )
        registration = build_modelo_work_calculate_registration(definition)
        supervisor, projections = supervisor_with_projections(
            tmp_path=tmp_path,
            profile_objects=secure_objects,
            authority_operation=operation,
            registry=OperationRegistry(definitions=(definition,), public_registrations=(registration,)),
        )
        request = OperationRequest[BaseModel](
            definition_id=MODELO_WORK_CALCULATE_OPERATION_DEFINITION_ID,
            subject_ref=quarter.work_unit.work_unit_id,
            payload=ModeloWorkCalculateRequest(
                work_unit_id=quarter.work_unit.work_unit_id,
                actor="operator-A",
                ordinary_m303_filing_evidence=ModeloWorkCalculateOrdinaryM303EvidenceRequestV2(
                    joint_return_elected=False
                ),
            ),
        )
        return asyncio.run(
            settle_to_error_detail(
                supervisor,
                projections,
                request,
                definition_contract_digest=registration.contract.definition_contract_digest,
            )
        )


def test_a_blocked_ledger_settles_the_calculate_operation_refused_with_the_door_to_its_movement(
    secure_objects: SecureObjectRepository,
    tmp_path: Path,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """APP-QA D44 saw the quarter's calculate settle FAILED on ERROR_MODELO_AGGREGATION_BINDING with effect unknown.

    An invoice whose deduction the ledger cannot place is the person's to correct, so the
    supervisor settles the operation REFUSED on the ledger refusal's code, with
    nothing written, and the served detail names the movement and opens it.
    """
    quarter = _seed_linked_quarter(secure_objects, operation=operation, received=(*_RECEIVED, _EQUIPMENT))
    held = quarter.movement_by_invoice[_EQUIPMENT[0]]

    receipt, detail = _settle_calculate_through_the_supervisor(quarter, secure_objects, tmp_path, operation=operation)

    refusal = get_registered_error_code(ModeloLedgerPreflightBlockedError)
    assert receipt.condition is OperationTerminalCondition.REFUSED
    assert receipt.refusal_ref == refusal.code
    assert receipt.failure_error_code is None
    assert receipt.effect is OperationEffect.NONE
    assert detail.kind is OperationErrorDetailKind.REGISTERED_ERROR
    assert detail.error_code == refusal.code
    assert isinstance(detail.next_step, OperationOpenMovementStepV1)
    assert detail.next_step.transaction_id == held
    assert detail.refusal_words is not None
    assert held not in detail.refusal_words
    assert not quarter.calculations.load(operation=operation).revisions


def test_an_unclassified_movement_is_left_out_and_named_and_the_quarter_reaches_the_oracle(
    secure_objects: SecureObjectRepository, *, operation: PinnedAuthorityOperation
) -> None:
    quarter = _seed_linked_quarter(secure_objects, operation=operation)
    left_out = _with_unclassified_movement(quarter, operation=operation)

    revision = _calculate(quarter, operation=operation).revision

    assert {box: Decimal(str(revision.casilla_values[_box(box)])) for box in _ORACLE} == _ORACLE
    (issue,) = (issue for issue in revision.source_issues if issue.source_ref == f"transaction:{left_out}")
    assert issue.reason == "ledger_movement_incomplete"
    assert issue.fact is not None
    values = dict(issue.fact.values)
    assert values["row_date"] == date(_YEAR, 2, 20).isoformat()
    assert values["row_description"] == "PAGO TARJETA PAPELERIA EJEMPLO"
    assert values["row_amount"] == "-48.40"
    assert values["movement_gap"] == "unclassified_business_state"


def test_a_movement_contradicting_its_invoice_leaves_both_out_and_the_quarter_is_calculated(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """One sale of 2.000,00 leaves casilla 07 at 4.000,00 and casilla 09 at 840,00; the rest stands."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation)
    transaction_id = quarter.movement_by_invoice["2025-001"]
    held = every_transaction(quarter.transactions, operation=operation)
    quarter.transactions.save(
        TransactionCatalogue.from_transactions(
            [
                row.model_copy(
                    update={
                        "taxable_base": Decimal("1900.00"),
                        "iva_rate": Decimal("0.21"),
                        "iva_amount": Decimal("399.00"),
                    }
                )
                if row.transaction_id == transaction_id
                else row
                for row in held.values()
            ],
            authority=operation,
        ),
        operation=operation,
    )

    result = _calculate(quarter, operation=operation)

    values = result.revision.casilla_values
    assert values[validated_casilla_id("07")] == Decimal("4000.00")
    assert values[validated_casilla_id("09")] == Decimal("840.00")
    assert values[validated_casilla_id("28")] == _ORACLE["28"]
    named = [
        (dict(item.fact.values).get("movement_gap"), dict(item.fact.values).get("invoice_number"))
        for item in result.source_diagnostics
        if item.fact is not None and str(item.reason) == "ledger_movement_incomplete"
    ]
    assert sorted(named, key=str) == [("contradicts_linked_invoice", None), (None, "2025-001")]


def test_an_unlinked_movement_matching_an_invoice_is_left_out_and_the_quarter_reaches_the_oracle(
    secure_objects: SecureObjectRepository, operation: PinnedAuthorityOperation
) -> None:
    """The invoice declares the sale, so the movement stating the same figures holds nothing and is named."""
    quarter = _seed_linked_quarter(secure_objects, operation=operation)
    transaction_id = quarter.movement_by_invoice["2025-001"]
    stored = quarter.invoices.load(operation=operation)
    invoice = next(row for row in stored.values() if row.invoice_number == "2025-001")
    unlinked = invoice.model_copy(update={"linked_transaction_ids": ()})
    quarter.invoices.save(
        InvoiceCatalogue.model_validate({"invoices": {**stored.invoices, invoice.invoice_id: unlinked}}),
        operation=operation,
    )
    quarter.transactions.save(
        TransactionCatalogue.from_transactions(
            [
                row.model_copy(
                    update={
                        "invoice_id": None,
                        "taxable_base": invoice.base_total,
                        "iva_rate": Decimal("0.21"),
                        "iva_amount": invoice.iva_total,
                    }
                )
                if row.transaction_id == transaction_id
                else row
                for row in every_transaction(quarter.transactions, operation=operation).values()
            ],
            authority=operation,
        ),
        operation=operation,
    )

    revision = _calculate(quarter, operation=operation).revision

    assert {box: Decimal(str(revision.casilla_values[_box(box)])) for box in _ORACLE} == _ORACLE
    (issue,) = (row for row in revision.source_issues if row.source_ref == f"transaction:{transaction_id}")
    assert issue.reason == "ledger_movement_incomplete"
    assert issue.fact is not None
    assert dict(issue.fact.values)["movement_gap"] == "movement_invoice_double_count"
    issues = _readiness(quarter, operation=operation).issues
    assert "movement_invoice_double_count" in {row.reason.value for row in issues}
