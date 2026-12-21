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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.modelos_calculation import CalculationRevisionCatalogueRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.modelo.stale_filing_query import ModeloStaleFilingV1, read_profile_stale_filings
from cadrumo.application.modelo.verification_actions import verify_modelo_revision_with_preconditions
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


def _stale(filed: _Filed) -> tuple[ModeloStaleFilingV1, ...]:
    """Run the stale-filing read the modelo work list serves, over the fingerprints the store keeps."""
    with bundled_indexed_authority().operation() as operation:
        return read_profile_stale_filings(
            bucket_id=BUCKET_ID,
            repositories=replace(
                build_verification_repository_bundle(BUCKET_ID, operation=operation),
                transaction=filed.transactions,
                ledger_membership_ports=build_ledger_membership_ports(
                    bucket_id=BUCKET_ID, transaction_repository=filed.transactions, objects=filed.objects
                ),
            ),
            month_totals_reader=filed.transactions,
            operation=operation,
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


def test_a_movement_changed_after_verification_reads_stale_from_its_stored_fingerprint(
    filed: _Filed, authority_operation: PinnedAuthorityOperation
) -> None:
    changed = filed.sale.model_copy(update={"taxable_base": Decimal("900.00"), "iva_amount": Decimal("189.00")})
    filed.transactions.save(
        TransactionCatalogue.from_transactions((changed, filed.purchase), authority=authority_operation),
        operation=authority_operation,
    )

    (finding,) = _stale(filed)
    assert (finding.modelo, finding.period) == ("303", "1T")
    assert (finding.changed_count, finding.removed_count) == (1, 0)
