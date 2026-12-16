"""Real-path tests for the sealed-revision invoice comparison of the stale-filing read.

A Modelo 303 calculated from a received invoice records no ledger source: the
invoice is the IVA source and the movement paying it only payment evidence. Once
the draft is verified its ledger snapshot is empty, so the ledger comparison of a
sealed revision cannot see the movement or the invoice move. The invoice
fingerprint holds both, and the stale-filing read compares it.

Worked by hand: a sale of 1,000.00 at 21 % carries 210.00, and a received invoice
of 5,000.00 at 21 % carries 1,050.00, above the art. 108 escaso-valor bound, so
its cuota is deductible only under the paying movement's recorded classification.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_work_units import WorkUnitCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.invoices.presented_declarations_contracts import InvoiceDates, InvoicePresentedDeclaration
from cadrumo.application.invoices.presented_declarations_operation import (
    PresentedFilingRecords,
    presented_declarations_touched,
)
from cadrumo.application.ledger.stale_filing_query import LedgerStaleFilingV1, read_stale_ledger_filings
from cadrumo.application.modelo.filed_register_reader import filed_invoice_reader, filed_register_reader
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine, derive_invoice_id
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.iva.schema import InvoiceKind, IvaCategory
from cadrumo.domain.modelos.calculation_revision import CalculationRevision, CalculationRevisionState
from cadrumo.domain.modelos.ledger_filing_snapshot import FiledRegisterState
from cadrumo.domain.transactions.enums import TransactionDirection
from cadrumo.domain.transactions.models import Transaction, TransactionCatalogue
from cadrumo.entrypoints.adapter_composition_work_ports import (
    build_ledger_membership_ports,
    build_verification_repository_bundle,
)
from cadrumo.entrypoints.tests.profile_persistence.ledger_drift_support import (
    BUCKET_ID,
    TAX_ID,
    calculate_irene_revision,
    iva_transaction,
    workflow_profile,
)
from cadrumo.entrypoints.tests.profile_persistence.verification_repository_support import (
    build_test_certificate_secret_backend_factory,
)
from cadrumo.tests.env_scope import ready_clave_settings

from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.transactions.ledger_walk import every_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_LATER = itertools.count()
_OPERATOR_SCOPE_PORTS = build_operator_scope_ports()
_SUPPLIER = "B00015016"


def _later() -> datetime:
    """Each verify strictly after the calculation before it."""
    return datetime.now(tz=UTC) + timedelta(hours=next(_LATER))


def _invoice(number: str, *, purchase: Transaction, base: Decimal, iva: Decimal) -> Invoice:
    grand_total = base + iva
    issued_at = purchase.raw.booked_date
    return Invoice(
        invoice_class=InvoiceClass.from_registry("ORDINARIA"),
        invoice_id=derive_invoice_id(
            kind=InvoiceKind.RECEIVED,
            invoice_number=number,
            issued_at=issued_at,
            counterparty_tax_id=_SUPPLIER,
            currency="EUR",
            grand_total=grand_total,
        ),
        bucket_id=BUCKET_ID,
        kind=InvoiceKind.RECEIVED,
        invoice_number=number,
        issued_at=issued_at,
        counterparty_name="PROVEEDOR GRANDE SL",
        counterparty_tax_id=_SUPPLIER,
        counterparty_country="ES",
        iva_category=IvaCategory("domestic_general"),
        base_total=base,
        iva_total=iva,
        grand_total=grand_total,
        currency="EUR",
        lines=(
            InvoiceLine(
                description="Operacion interior",
                quantity=Decimal("1"),
                unit_price=base,
                subtotal=base,
                iva_rate=IvaRate.from_registry("RATE_21"),
                iva_amount=iva,
            ),
        ),
        payment_status=PaymentStatus.PAID,
    )


@dataclass(frozen=True)
class _Filed:
    objects: SecureObjectRepository
    revision: CalculationRevision
    sale: Transaction
    purchase: Transaction
    purchase_invoice: Invoice
    transactions: TransactionCatalogueRepository
    invoices: InvoiceCatalogueRepository


def _stale(filed: _Filed) -> tuple[LedgerStaleFilingV1, ...]:
    """Run the stale-filing read with the readers the ledger status operation binds."""
    objects = filed.objects
    work_units = WorkUnitCatalogueRepository(objects=objects).load()
    ports = build_ledger_membership_ports(
        bucket_id=BUCKET_ID, transaction_repository=filed.transactions, objects=objects
    )
    with bundled_indexed_authority().operation() as operation:
        return read_stale_ledger_filings(
            bucket_id=BUCKET_ID,
            revisions=CalculationRevisionCatalogueRepository(objects=objects).load(operation=operation).revisions,
            work_units=work_units,
            transactions=every_transaction(filed.transactions, operation=operation),
            register_reader=filed_register_reader(
                bucket_id=BUCKET_ID, work_units=work_units, ports=ports, operation=operation
            ),
            invoice_reader=filed_invoice_reader(
                bucket_id=BUCKET_ID,
                work_units=work_units,
                ports=ports.invoice_catalogue_read_ports,
                operation=operation,
            ),
        )


@pytest.fixture
def filed(tmp_path: Path, authority_operation: PinnedAuthorityOperation) -> Iterator[_Filed]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=BUCKET_ID) as profile:
        objects = profile.repository
        sale = iva_transaction("filed-sale", direction=TransactionDirection.INCOMING, taxable_base=Decimal("1000.00"))
        purchase = iva_transaction(
            "filed-purchase", direction=TransactionDirection.OUTGOING, taxable_base=Decimal("5000.00")
        )
        purchase_invoice = _invoice(
            "P-FILED", purchase=purchase, base=Decimal("5000.00"), iva=Decimal("1050.00")
        ).model_copy(update={"linked_transaction_ids": (purchase.transaction_id,)})
        # The registered purchase-invoice evidence on the paying movement is the invoice's art. 97 document.
        purchase = purchase.model_copy(
            update={"invoice_id": purchase_invoice.invoice_id, "purchase_invoice_evidence_id": "e" * 64}
        )
        invoices = InvoiceCatalogueRepository(bucket_id=BUCKET_ID, objects=objects)
        invoices.save(build_invoice_catalogue((purchase_invoice,)), operation=authority_operation)
        with bundled_indexed_authority().operation() as operation:
            draft, *_, transactions = calculate_irene_revision(objects, operation=operation, rows=(sale, purchase))
            report = verify_modelo_revision_with_preconditions(
                draft.calculation_revision_id,
                certificate_secret_backend_factory=build_test_certificate_secret_backend_factory(),
                actor="operator",
                workflow_profile=workflow_profile(),
                settings=ready_clave_settings(TAX_ID),
                verification_repositories=replace(
                    build_verification_repository_bundle(BUCKET_ID, operation=operation),
                    ledger_membership_ports=build_ledger_membership_ports(
                        bucket_id=BUCKET_ID, transaction_repository=transactions, objects=objects
                    ),
                ),
                clock=_later(),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=operation,
            ).report
            sealed = (
                CalculationRevisionCatalogueRepository(objects=objects)
                .load(operation=operation)
                .revisions[draft.calculation_revision_id]
            )
        assert sealed.state is CalculationRevisionState.VERIFICADO_COMPLETO, [
            finding.message_locale_key for finding in report.findings
        ]
        yield _Filed(objects, sealed, sale, purchase, purchase_invoice, transactions, invoices)


def test_the_sealed_ledger_snapshot_holds_no_movement_and_nothing_reads_stale(filed: _Filed) -> None:
    assert filed.revision.ledger_filing_snapshot is not None
    assert [row.transaction_id for row in filed.revision.ledger_filing_snapshot.rows] == [filed.sale.transaction_id]
    assert filed.revision.invoice_fingerprint is not None
    assert _stale(filed) == ()


def test_a_paying_movement_reclassified_after_verification_reads_stale(
    filed: _Filed, authority_operation: PinnedAuthorityOperation
) -> None:
    """The movement is no ledger source, so only the invoice comparison can see it move."""
    unclassified = filed.purchase.model_copy(update={"deduction_fact_kind": None, "deduction_provenance": None})
    filed.transactions.save(
        TransactionCatalogue.from_transactions((filed.sale, unclassified), authority=authority_operation),
        operation=authority_operation,
    )

    (finding,) = _stale(filed)
    assert finding.calculation_revision_id == filed.revision.calculation_revision_id
    assert (finding.changed_count, finding.removed_count) == (0, 0)
    assert finding.register_state is FiledRegisterState.CURRENT
    assert (finding.invoice_state, finding.invoice_change_count) == (FiledRegisterState.CHANGED, 1)


def test_an_invoice_entering_the_period_after_verification_reads_stale(
    filed: _Filed, authority_operation: PinnedAuthorityOperation
) -> None:
    late = _invoice("P-LATE", purchase=filed.purchase, base=Decimal("100.00"), iva=Decimal("21.00"))
    filed.invoices.save(build_invoice_catalogue((filed.purchase_invoice, late)), operation=authority_operation)

    (finding,) = _stale(filed)
    assert (finding.invoice_state, finding.invoice_change_count) == (FiledRegisterState.CHANGED, 1)


# -- Which presented declarations an invoice's dates fall in ----------------------------------------------------------


def _presented(filed: _Filed) -> CalculationRevision:
    """The verified revision as it reads once registered as presented."""
    return filed.revision.model_copy(update={"state": CalculationRevisionState.PRESENTADO})


def _touched(
    filed: _Filed, revision: CalculationRevision, *dates: InvoiceDates
) -> tuple[InvoicePresentedDeclaration, ...]:
    with bundled_indexed_authority().operation() as operation:
        return presented_declarations_touched(
            bucket_id=BUCKET_ID,
            dates=dates,
            records=PresentedFilingRecords(
                work_units=WorkUnitCatalogueRepository(objects=filed.objects).load().work_units,
                revisions={revision.calculation_revision_id: revision},
            ),
            operation=operation,
            language=OutputLanguage.ES,
        )


def _quarter(filed: _Filed) -> tuple[date, date]:
    work_unit = WorkUnitCatalogueRepository(objects=filed.objects).load().work_units[filed.revision.work_unit_id]
    return work_unit.period.start_date, work_unit.period.end_date


def test_a_date_inside_a_presented_303_quarter_names_it_in_words(filed: _Filed) -> None:
    first, last = _quarter(filed)
    presented = _presented(filed)

    (declaration,) = _touched(filed, presented, InvoiceDates(issued_at=last))

    assert (declaration.modelo, declaration.period) == ("303", "1T")
    assert declaration.filing_year == first.year
    assert declaration.calculation_revision_id == presented.calculation_revision_id
    assert declaration.period_words == f"1.er trimestre {first.year}"


def test_a_date_outside_the_quarter_names_none(filed: _Filed) -> None:
    first, last = _quarter(filed)
    presented = _presented(filed)

    assert _touched(filed, presented, InvoiceDates(issued_at=last + timedelta(days=1))) == ()
    assert _touched(filed, presented, InvoiceDates(issued_at=first - timedelta(days=1))) == ()


def test_the_operation_date_decides_the_quarter_when_stated(filed: _Filed) -> None:
    """LIVA art. 75: the operation devenga the tax, so an invoice issued after the quarter can still fall in it."""
    first, last = _quarter(filed)
    presented = _presented(filed)
    after = last + timedelta(days=5)

    assert len(_touched(filed, presented, InvoiceDates(issued_at=after, operation_date=first))) == 1
    assert _touched(filed, presented, InvoiceDates(issued_at=first, operation_date=after)) == ()


def test_a_correction_moving_an_invoice_out_of_the_quarter_names_it_too(filed: _Filed) -> None:
    first, last = _quarter(filed)
    stored, corrected = InvoiceDates(issued_at=first), InvoiceDates(issued_at=last + timedelta(days=1))

    assert len(_touched(filed, _presented(filed), stored, corrected)) == 1


def test_a_declaration_only_verified_or_superseded_is_not_registered_as_presented(filed: _Filed) -> None:
    first, _ = _quarter(filed)
    superseded = filed.revision.model_copy(update={"state": CalculationRevisionState.PRESENTADO_SUPERSEDIDO})

    assert _touched(filed, filed.revision, InvoiceDates(issued_at=first)) == ()
    assert _touched(filed, superseded, InvoiceDates(issued_at=first)) == ()


def test_an_invoice_saved_where_the_warning_named_a_presented_303_leaves_it_not_matching(
    filed: _Filed, authority_operation: PinnedAuthorityOperation
) -> None:
    """What the editor warned of is what the stale-filing read then reports on that declaration."""
    presented = _presented(filed)
    late = _invoice("P-PRESENTED", purchase=filed.purchase, base=Decimal("100.00"), iva=Decimal("21.00"))
    assert _touched(filed, presented, InvoiceDates(issued_at=late.issued_at))
    filed.invoices.save(build_invoice_catalogue((filed.purchase_invoice, late)), operation=authority_operation)

    objects = filed.objects
    work_units = WorkUnitCatalogueRepository(objects=objects).load()
    ports = build_ledger_membership_ports(
        bucket_id=BUCKET_ID, transaction_repository=filed.transactions, objects=objects
    )
    with bundled_indexed_authority().operation() as operation:
        (finding,) = read_stale_ledger_filings(
            bucket_id=BUCKET_ID,
            revisions={presented.calculation_revision_id: presented},
            work_units=work_units,
            transactions=every_transaction(filed.transactions, operation=operation),
            register_reader=filed_register_reader(
                bucket_id=BUCKET_ID, work_units=work_units, ports=ports, operation=operation
            ),
            invoice_reader=filed_invoice_reader(
                bucket_id=BUCKET_ID,
                work_units=work_units,
                ports=ports.invoice_catalogue_read_ports,
                operation=operation,
            ),
        )
    assert finding.calculation_revision_id == presented.calculation_revision_id
    assert (finding.invoice_state, finding.invoice_change_count) == (FiledRegisterState.CHANGED, 1)
