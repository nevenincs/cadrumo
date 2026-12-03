"""A manual purchase linked to its received invoice is declared once, through the real ledger writers.

The movement is written the way ``ledger add``, ``evidence add``, ``ledger attach``
and ``ledger link`` write it, against the isolated secure store, and the period
is then aggregated the way the Modelo 303 calculation reads it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from .....application.aggregation.iva_ledger import aggregate_iva_ledger_observations_from_repositories
from .....application.invoices.catalogue_creation import build_catalogue_invoice
from .....application.ledger.actions_manual import link_manual_transaction_invoice
from .....application.ledger.manual_update import attach_manual_transaction_evidence
from .....application.ledger.models import ManualLedgerTransactionCommand
from .....application.ledger.tests.manual_transaction_support import create_manual_transaction
from .....core.iva_deduction_fact import IvaDeductionFactKind
from .....core.period import Period
from .....domain.bienes_inversion.register import BienesInversionIvaRegister
from .....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from .....domain.invoices.catalogue import InvoiceCatalogue
from .....domain.iva.schema import InvoiceKind, IvaCategory
from .....domain.transactions.enums import BusinessClassification, TransactionDirection
from ....outbound.fx.tests.recorded_ecb_rates import recorded_ecb_rate_provider
from ...storage.tests.secure_sql import TestRuntimeProfile, isolated_runtime_profile
from ..invoices import InvoiceCatalogueRepository
from ..prorrata_register import ProrrataRegisterRepository
from ..transactions import TransactionCatalogueRepository
from .evidence_test_support import make_svc, pdf_file
from .ledger_action_create_support import ledger_ports_for_test

__all__ = ["pdf_file"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_BUCKET = "32323232-3232-4232-8232-323232323232"


@pytest.fixture
def profile(tmp_path: Path) -> Iterator[TestRuntimeProfile]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=_BUCKET) as runtime:
        yield runtime


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_a_manual_purchase_linked_to_its_received_invoice_is_declared_once(
    profile: TestRuntimeProfile, pdf_file: Path, year: int
) -> None:
    objects = profile.repository
    day = date(year, 4, 5)
    invoices = InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects)
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        invoice = build_catalogue_invoice(
            bucket_id=_BUCKET,
            kind=InvoiceKind.RECEIVED,
            counterparty_name="Papeleria Sintetica SL",
            counterparty_tax_id="B00010157",
            counterparty_country="ES",
            invoice_number="R-LINK-1",
            issued_at=day,
            taxable_base=Decimal("82.64"),
            iva_rate=Decimal("21"),
            iva_category=IvaCategory("domestic_general"),
            currency="EUR",
            rate_provider=recorded_ecb_rate_provider(),
            operation=ports.operation,
        )
    invoices.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}))
    evidence = make_svc(profile.settings, objects).add(
        bucket_id=_BUCKET,
        source_path=pdf_file,
        taxable_base=Decimal("82.64"),
        iva_rate=Decimal("21"),
        iva_amount=Decimal("17.35"),
    )
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        created = create_manual_transaction(
            ManualLedgerTransactionCommand(
                bucket_id=_BUCKET,
                booked_date=day,
                amount=Decimal("99.99"),
                direction=TransactionDirection.OUTGOING,
                description="material de oficina",
                business_classification=BusinessClassification.BUSINESS,
                category_id="material_oficina",
                taxable_base=Decimal("82.64"),
                iva_rate=Decimal("0.21"),
                iva_amount=Decimal("17.35"),
                iva_category=IvaCategory("domestic_general"),
                deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
                idempotency_key=f"link-pair-{year}",
            ),
            ports=ports,
            occurred_at=datetime(year, 4, 6, 8, 0, tzinfo=UTC),
        )
    transaction_id = created.ref.transaction_id
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        attach_manual_transaction_evidence(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            purchase_invoice_evidence_id=evidence.record.evidence_id,
            actor="operator",
            ports=ports,
            occurred_at=datetime(year, 4, 7, 8, 0, tzinfo=UTC),
        )
    with ledger_ports_for_test(bucket_id=_BUCKET, objects=objects) as ports:
        link_manual_transaction_invoice(
            bucket_id=_BUCKET,
            transaction_id=transaction_id,
            invoice_id=invoice.invoice_id,
            ports=ports,
            occurred_at=datetime(year, 4, 8, 8, 0, tzinfo=UTC),
        )
        aggregation = aggregate_iva_ledger_observations_from_repositories(
            bucket_id=_BUCKET,
            period=Period.from_year_and_code(year, "2T"),
            prorrata_register_repository=ProrrataRegisterRepository(bucket_id=_BUCKET, objects=objects),
            transaction_repository=TransactionCatalogueRepository(bucket_id=_BUCKET, objects=objects),
            invoice_reader=InvoiceCatalogueRepository(bucket_id=_BUCKET, objects=objects),
            investment_asset_register=BienesInversionIvaRegister(),
            investment_asset_profile_id=_BUCKET,
            operation=ports.operation,
        )

    (observation,) = aggregation.observations
    assert observation.ledger_id == f"invoice:{invoice.invoice_id}:0"
    assert (observation.base_amount, observation.iva_amount) == (Decimal("82.64"), Decimal("17.35"))
    assert aggregation.invoice_findings == ()
