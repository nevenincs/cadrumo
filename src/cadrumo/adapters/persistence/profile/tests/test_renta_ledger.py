"""Tests for repository-backed Renta ledger expense aggregation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.adapters.persistence.profile.actividad_asset import ActividadAssetHistoryRepository
from cadrumo.adapters.persistence.profile.catalogue_reads import (
    InvoiceCatalogueReadAdapter,
    TransactionCatalogueReadAdapter,
)
from cadrumo.adapters.persistence.profile.invoices import InvoiceCatalogueRepository
from cadrumo.adapters.persistence.profile.prorrata_register import ProrrataRegisterRepository
from cadrumo.adapters.persistence.profile.transactions import TransactionCatalogueRepository
from cadrumo.adapters.persistence.profile.usage_ratios import (
    load_usage_ratios,
    save_usage_ratios_with_secure_object_writes,
)
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.aggregation.errors import (
    AggregationValidationError,
)
from cadrumo.application.aggregation.modelo_bindings_renta_expenses import (
    LedgerRentaGastosEstimacionDirectaAggregationSourceResolver,
)
from cadrumo.application.aggregation.renta_gasto_ledger import aggregate_renta_gasto_ledger_from_repositories
from cadrumo.application.aggregation.renta_ledger import aggregate_renta_ledger_expenses_from_repositories
from cadrumo.application.aggregation.renta_ledger_models import RentaLedgerExpenseAggregation
from cadrumo.application.aggregation.source_mesh import (
    CalculationSourceContext,
)
from cadrumo.application.aggregation.tests.ledger_source_mesh_support import cash_criterion_profile
from cadrumo.application.aggregation.tests.renta_ledger_support import (
    ledger_expense_transaction,
    m100_2025_renta_expense_revision,
)
from cadrumo.application.invoices.catalogue_reads_ports import InvoiceCatalogueReadPorts
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.core.i18n.translatable import Translatable as tr
from cadrumo.core.period import Period
from cadrumo.domain.calculations.registry.ccaa_catalogue import resolve_ccaa_catalogue
from cadrumo.domain.categories.profile import CategoryProfile
from cadrumo.domain.categories.proportionality import (
    CategoryCitation,
    CategoryCitationSource,
    ProportionalityKind,
    ProportionalityRule,
    parse_http_url,
)
from cadrumo.domain.categories.spending_category import SpendingCategory
from cadrumo.domain.contribuyente.ccaa import CCAA
from cadrumo.domain.invoices.catalogue import InvoiceCatalogue
from cadrumo.domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from cadrumo.domain.invoices.models import Invoice, InvoiceLine
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue
from cadrumo.domain.transactions.models import TransactionCatalogue
from cadrumo.domain.usage_ratios.model import UsageRatioProfile
from cadrumo.domain.user_profile.tests.profile_creation_authority import (
    profile_creation_context_for_test,
)
from cadrumo.domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from cadrumo.tests.aeat_literal_fixtures import RENTA_REGIMEN_CITATION_URL_FIXTURE

from .....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from .....domain.iva.schema import InvoiceKind

SECURE_OBJECTS_BUCKET_ID = "78804f92-b6f7-4daf-9ddf-a8ce3829dbb1"

pytestmark = [pytest.mark.unit, pytest.mark.hex_persistence_adapter, pytest.mark.usefixtures("authority_operation")]


def _renta_ports(*, transaction_repository, invoice_repository=None) -> InvoiceCatalogueReadPorts:
    """Compose canonical catalogue-read ports around test repositories."""
    return InvoiceCatalogueReadPorts(
        transaction_reader=TransactionCatalogueReadAdapter(repository=transaction_repository),
        invoice_reader=InvoiceCatalogueReadAdapter(
            repository=invoice_repository or InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID),
        ),
    )


@pytest.fixture
def secure_objects(tmp_path: Path) -> Iterator[SecureObjectRepository]:
    with isolated_runtime_profile(tmp_path=tmp_path, bucket_id=SECURE_OBJECTS_BUCKET_ID) as profile:
        yield profile.repository


def _period(year: int, code: str) -> Period:
    return Period.from_year_and_code(year, code)


_ANNUAL_2025 = _period(2025, "0A")
_Q1_2025 = _period(2025, "1T")
_M100_ASESORIA_CASILLA: CasillaId = validated_casilla_id("0199", surface="_M100_ASESORIA_CASILLA")
_M100_GASTOS_FINANCIEROS_CASILLA: CasillaId = validated_casilla_id(
    "0203",
    surface="_M100_GASTOS_FINANCIEROS_CASILLA",
)
_M130_GASTOS_CASILLA: CasillaId = validated_casilla_id("02", surface="_M130_GASTOS_CASILLA")


def _invoice(
    tx_id: str,
    *,
    bucket_id: str = SECURE_OBJECTS_BUCKET_ID,
    kind: InvoiceKind = InvoiceKind.RECEIVED,
    issued_at: date = date(2025, 4, 1),
    grand_total: Decimal = Decimal("121.00"),
    linked_transaction_ids: tuple[str, ...] | None = None,
) -> Invoice:
    base_total = grand_total - Decimal("21.00")
    line = InvoiceLine(
        description="Asesoria fiscal",
        quantity=Decimal("1"),
        unit_price=base_total,
        subtotal=base_total,
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=Decimal("21.00"),
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": bucket_id,
            "kind": kind,
            "invoice_number": f"INV-{tx_id[:8]}",
            "issued_at": issued_at,
            "counterparty_name": "Proveedor SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "base_total": base_total,
            "iva_total": Decimal("21.00"),
            "grand_total": grand_total,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "linked_transaction_ids": linked_transaction_ids if linked_transaction_ids is not None else (tx_id,),
        },
    )


def _resolve_2025_renta_expenses(secure_objects: SecureObjectRepository):
    """Resolve the 2025 Renta ledger expense sources over the profile's saved catalogues."""
    resolver = LedgerRentaGastosEstimacionDirectaAggregationSourceResolver(
        ports=_renta_ports(
            transaction_repository=TransactionCatalogueRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            invoice_repository=InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects),
        ),
        prorrata_register_repository=ProrrataRegisterRepository(
            bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
        ),
        usage_ratio_profile_loader=load_usage_ratios,
        activity_asset_history_repository=ActividadAssetHistoryRepository(
            bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
        ),
    )
    with bundled_indexed_authority().operation() as operation:
        return resolver.resolve(
            CalculationSourceContext(
                bucket_id=SECURE_OBJECTS_BUCKET_ID,
                modelo="100",
                filing_year=2025,
                period=Period.from_year_and_code(2025, "0A"),
                revision=m100_2025_renta_expense_revision(),
                profile=cash_criterion_profile(2025),
                operation=operation,
            ),
        )


def test_repository_backed_aggregation_loads_persisted_catalogues_and_emits_casilla_values(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    initial = ledger_expense_transaction("row-linked")
    invoice = _invoice(initial.transaction_id)
    linked = ledger_expense_transaction("row-linked", purchase_invoice_evidence_id=invoice.invoice_id)
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions((linked,), authority=authority_operation), operation=authority_operation
    )
    invoice_repo.save(build_invoice_catalogue((invoice,)), operation=authority_operation)

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    assert result.issues == ()
    assert result.casilla_values == {_M100_ASESORIA_CASILLA: invoice.base_total}
    assert len(result.observations) == 1
    observation = result.observations[0]
    assert observation.transaction_id == linked.transaction_id
    assert observation.invoice_id == invoice.invoice_id
    assert observation.filing_date == date(2025, 4, 1)
    assert observation.taxable_base == Decimal("100.00")
    assert observation.iva_amount == Decimal("21.00")
    assert observation.deductible_amount == invoice.base_total
    assert result.casilla_aggregation.provenance[0].transaction_ids == (linked.transaction_id,)


def test_repository_backed_aggregation_binds_default_invoice_repository_to_requested_bucket(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    initial = ledger_expense_transaction("row-default-invoice-repository")
    invoice = _invoice(initial.transaction_id)
    linked = ledger_expense_transaction(
        "row-default-invoice-repository",
        purchase_invoice_evidence_id=invoice.invoice_id,
    )
    TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((linked,), authority=authority_operation), operation=authority_operation
    )
    InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        build_invoice_catalogue((invoice,)), operation=authority_operation
    )

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    assert result.issues == ()
    assert result.observations[0].invoice_id == invoice.invoice_id
    assert result.casilla_values == {_M100_ASESORIA_CASILLA: invoice.base_total}


def test_renta_filing_aggregation_resolves_registry_bound_inputs(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The LedgerRentaGastosEstimacionDirectaAggregationSourceResolver resolves modelo-100 renta-expense
    ledger bindings from repository-backed transactions, keyed by binding id."""
    transaction = ledger_expense_transaction(
        "row-cli-renta",
        amount=Decimal("121.00"),
        taxable_base=Decimal("121.00"),
        category=SpendingCategory.from_registry("asesoria_fiscal"),
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions((transaction,), authority=authority_operation),
        operation=authority_operation,
    )
    invoice_repo.save(InvoiceCatalogue(), operation=authority_operation)

    resolution = _resolve_2025_renta_expenses(secure_objects)
    binding_values = resolution.binding_values

    assert binding_values["renta-ledger-expense-0199-deductible"] == Decimal("121.00")
    assert binding_values["renta-ledger-expense-0186-deductible"] == Decimal("0")
    assert binding_values["renta-ledger-expense-0192-deductible"] == Decimal("0")
    assert binding_values["renta-ledger-expense-0203-deductible"] == Decimal("0")


def test_renta_filing_aggregation_routes_office_software_and_marketing_to_m100_expenses(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Ordinary business operating costs must not disappear from M100."""
    transactions = (
        ledger_expense_transaction(
            "row-office",
            amount=Decimal("240.00"),
            taxable_base=Decimal("240.00"),
            category=SpendingCategory.from_registry("material_oficina"),
        ),
        ledger_expense_transaction(
            "row-software",
            amount=Decimal("360.00"),
            taxable_base=Decimal("360.00"),
            category=SpendingCategory.from_registry("software_suscripcion"),
        ),
        ledger_expense_transaction(
            "row-marketing",
            amount=Decimal("180.00"),
            taxable_base=Decimal("180.00"),
            category=SpendingCategory.from_registry("publicidad_marketing"),
        ),
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions(transactions, authority=authority_operation),
        operation=authority_operation,
    )
    invoice_repo.save(InvoiceCatalogue(), operation=authority_operation)

    resolution = _resolve_2025_renta_expenses(secure_objects)

    assert resolution.diagnostics == ()
    assert resolution.binding_values["renta-ledger-expense-0199-deductible"] == Decimal("780.00")


def test_renta_filing_aggregation_loads_usage_ratios_for_dwelling_lease_expenses(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The live source resolver must consume persisted proportionality ratios."""
    lease = ledger_expense_transaction(
        "row-lease",
        amount=Decimal("121.00"),
        taxable_base=Decimal("121.00"),
        category=SpendingCategory.from_registry("arrendamiento_vivienda_afecto"),
    )
    TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((lease,), authority=authority_operation), operation=authority_operation
    )
    InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        InvoiceCatalogue(), operation=authority_operation
    )
    save_usage_ratios_with_secure_object_writes(
        UsageRatioProfile(ratios={SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.50")}),
        (),
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        objects=secure_objects,
    )

    resolution = _resolve_2025_renta_expenses(secure_objects)

    assert resolution.diagnostics == ()
    assert resolution.binding_values["renta-ledger-expense-0192-deductible"] == Decimal("60.50")
    assert resolution.source_transaction_ids == (lease.transaction_id,)


def test_m100_expense_aggregation_uses_taxable_base_for_iva_bearing_business_expenses(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Sofia's ordinary IVA-bearing expenses feed M100 by base, not cash gross."""
    office_base, software_base, marketing_base = Decimal("700.00"), Decimal("600.00"), Decimal("800.00")
    transactions = (
        ledger_expense_transaction(
            "sofia-office",
            amount=Decimal("847.00"),
            category=SpendingCategory.from_registry("material_oficina"),
            booked_date=date(2025, 2, 3),
            value_date=date(2025, 2, 3),
            taxable_base=office_base,
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("147.00"),
        ),
        ledger_expense_transaction(
            "sofia-software",
            amount=Decimal("726.00"),
            category=SpendingCategory.from_registry("software_suscripcion"),
            booked_date=date(2025, 2, 4),
            value_date=date(2025, 2, 4),
            taxable_base=software_base,
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("126.00"),
        ),
        ledger_expense_transaction(
            "sofia-marketing",
            amount=Decimal("968.00"),
            category=SpendingCategory.from_registry("publicidad_marketing"),
            booked_date=date(2025, 2, 5),
            value_date=date(2025, 2, 5),
            taxable_base=marketing_base,
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("168.00"),
        ),
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions(transactions, authority=authority_operation),
        operation=authority_operation,
    )
    InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        InvoiceCatalogue(), operation=authority_operation
    )

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    expected_taxable_base = office_base + software_base + marketing_base
    gross_cash = sum((transaction.raw.amount for transaction in transactions), Decimal("0"))
    assert result.issues == ()
    assert result.casilla_values[_M100_ASESORIA_CASILLA] == expected_taxable_base
    assert result.casilla_values[_M100_ASESORIA_CASILLA] != gross_cash


def test_m100_and_m130_expense_aggregations_reconcile_on_taxable_base_for_same_ledger_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """The annual M100 expense basis matches M130's taxable-base gasto basis."""
    bases = (Decimal("700.00"), Decimal("600.00"), Decimal("800.00"))
    transactions = (
        ledger_expense_transaction(
            "shared-office",
            amount=Decimal("847.00"),
            category=SpendingCategory.from_registry("material_oficina"),
            booked_date=date(2025, 1, 15),
            value_date=date(2025, 1, 15),
            taxable_base=bases[0],
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("147.00"),
        ),
        ledger_expense_transaction(
            "shared-software",
            amount=Decimal("726.00"),
            category=SpendingCategory.from_registry("software_suscripcion"),
            booked_date=date(2025, 2, 15),
            value_date=date(2025, 2, 15),
            taxable_base=bases[1],
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("126.00"),
        ),
        ledger_expense_transaction(
            "shared-marketing",
            amount=Decimal("968.00"),
            category=SpendingCategory.from_registry("publicidad_marketing"),
            booked_date=date(2025, 3, 15),
            value_date=date(2025, 3, 15),
            taxable_base=bases[2],
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("168.00"),
        ),
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions(transactions, authority=authority_operation),
        operation=authority_operation,
    )
    InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        InvoiceCatalogue(), operation=authority_operation
    )

    with bundled_indexed_authority().operation() as operation:
        m100_result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )
    with bundled_indexed_authority().operation() as operation:
        m130_result = aggregate_renta_gasto_ledger_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_Q1_2025,
            modelo="130",
            target_casilla_id=_M130_GASTOS_CASILLA,
            accept_activity_marker=True,
            transaction_repository=TransactionCatalogueRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    expected_taxable_base = sum(bases, Decimal("0"))
    gross_cash = sum((transaction.raw.amount for transaction in transactions), Decimal("0"))
    m100_value = m100_result.casilla_values[_M100_ASESORIA_CASILLA]
    m130_value = m130_result.casilla_aggregation.casilla_values[_M130_GASTOS_CASILLA]

    assert m100_result.issues == ()
    assert m130_result.issues == ()
    assert m100_value == expected_taxable_base
    assert m130_value == expected_taxable_base
    assert m100_value == m130_value
    assert m100_value != gross_cash


def test_repository_backed_aggregation_rejects_transaction_repository_bucket_mismatch(
    secure_objects: SecureObjectRepository,
) -> None:
    repo = TransactionCatalogueRepository(bucket_id="other", objects=secure_objects)

    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match="bucket"),
    ):
        aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=repo,
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )


def test_repository_backed_aggregation_rejects_invoice_repository_bucket_mismatch(
    secure_objects: SecureObjectRepository,
) -> None:
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id="other", objects=secure_objects)

    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match="invoice_bucket_mismatch"),
    ):
        aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=tx_repo,
                invoice_repository=invoice_repo,
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )


def test_repository_backed_aggregation_rejects_unbound_invoice_repository(
    secure_objects: SecureObjectRepository,
) -> None:
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(objects=secure_objects)

    with (
        bundled_indexed_authority().operation() as operation,
        pytest.raises(AggregationValidationError, match="invoice_bucket_mismatch"),
    ):
        aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=tx_repo,
                invoice_repository=invoice_repo,
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )


def test_repository_backed_aggregation_admits_a_transaction_whose_invoice_date_is_in_window_but_own_date_is_not(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Regression test: a transaction whose OWN filing date falls outside the
    requested annual window but whose LINKED INVOICE's issue date falls inside it must not
    be silently dropped before the classifier ever runs.

    ``aggregate_renta_ledger_expenses_from_repositories`` used to pre-filter the loaded
    catalogue via ``TransactionCatalogueRepository.load_for_date_range``, keyed ONLY on the
    transaction's own ``value_date``/``booked_date`` (the same field the plaintext date
    index stores). But the aggregation's own ``OUTSIDE_PERIOD`` classification uses
    ``RentaDeductibleExpenseFact.filing_date``, which PREFERS the linked invoice's
    ``issue_date`` over the transaction's own date (see
    ``domain.renta.RentaDeductibleExpenseFact.filing_date``). When a transaction's own date
    fell OUTSIDE the requested window but its invoice's issue date fell INSIDE it, the
    pre-filter excluded the row from the loaded catalogue before the aggregation ever ran --
    so instead of correctly admitting the expense (by invoice date), it silently disappeared
    with NO observation and NO issue at all. Reverting the pre-filter to a full
    ``repository.load()`` (mirroring ``_iva_ledger`` / ``_renta_income_ledger`` /
    ``_renta_gasto_ledger`` / ``_impatriado_income_ledger``) closes the gap: the classifier
    now sees every row and correctly admits this one by its invoice-issue-date filing_date.
    """
    # Transaction's own date (2024-12-15) is OUTSIDE the 2025 annual window; a
    # pre-filtering repository read would have excluded it before the
    # aggregation ever ran. Its linked invoice's issue date (2025-01-10) is
    # INSIDE the window -- by the aggregation's own filing_date rule this
    # expense must be admitted as a real observation, not silently dropped.
    own_date_outside_invoice_date_inside = ledger_expense_transaction(
        "row-own-date-outside",
        booked_date=date(2024, 12, 15),
        value_date=date(2024, 12, 15),
    )
    invoice = _invoice(
        own_date_outside_invoice_date_inside.transaction_id,
        issued_at=date(2025, 1, 10),
    )
    linked = ledger_expense_transaction(
        "row-own-date-outside",
        booked_date=date(2024, 12, 15),
        value_date=date(2024, 12, 15),
        purchase_invoice_evidence_id=invoice.invoice_id,
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    invoice_repo = InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions((linked,), authority=authority_operation), operation=authority_operation
    )
    invoice_repo.save(build_invoice_catalogue((invoice,)), operation=authority_operation)

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    assert len(result.observations) == 1
    assert result.observations[0].transaction_id == linked.transaction_id
    assert result.issues == ()


def test_repository_backed_aggregation_reads_only_the_window_and_the_invoice_linked_rows(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """A row of another year that no invoice links to the window is not read, so it is neither observed nor reported.

    The repository-backed entry point reads the rows any of whose dates lies in
    the period and the rows linked to a catalogue invoice, never the whole
    ledger. A 2023 row linked to no invoice cannot concern the 2025 annual
    window, so it raises no ``OUTSIDE_PERIOD`` issue; a row of another year that
    an invoice places in the window is still read (see the invoice-issue-date
    test above).
    """
    in_year = ledger_expense_transaction(
        "row-in-2025", booked_date=date(2025, 4, 5), value_date=date(2025, 4, 5), taxable_base=Decimal("100.00")
    )
    out_of_year = ledger_expense_transaction(
        "row-in-2023", booked_date=date(2023, 6, 10), value_date=date(2023, 6, 10), taxable_base=Decimal("100.00")
    )
    tx_repo = TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects)
    tx_repo.save(
        TransactionCatalogue.from_transactions((in_year, out_of_year), authority=authority_operation),
        operation=authority_operation,
    )

    with bundled_indexed_authority().operation() as operation:
        result = aggregate_renta_ledger_expenses_from_repositories(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=_ANNUAL_2025,
            ports=_renta_ports(
                transaction_repository=TransactionCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                invoice_repository=InvoiceCatalogueRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
            ),
            profile_year=2025,
            prorrata_register_repository=ProrrataRegisterRepository(
                bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
            ),
            operation=operation,
        )

    assert {o.transaction_id for o in result.observations} == {in_year.transaction_id}
    assert result.issues == ()


# ---------------------------------------------------------------------------
# Territorial-regime region-scoped deductibility (region-Renta D1/D2/D4)
# ---------------------------------------------------------------------------


def _region_override_profile(category: SpendingCategory) -> CategoryProfile:
    """A SYNTHETIC per-comunidad override profile for wiring tests only.

    Fixed 50% deductibility, distinct from the GASTOS_BANCARIOS state profile
    (full deductible), so a selection is observable. This is a test double for
    the SELECTION MECHANISM, never a real territorial-regime figure.
    """
    return CategoryProfile(
        category=category,
        display_label=tr("Override territorial de prueba"),
        proportionality=ProportionalityRule(
            kind=ProportionalityKind.from_registry(
                "fixed_percentage",
                requires_fixed_pct=True,
                is_full_deductible=False,
                is_usage_ratio=False,
                is_statutory_cap=False,
                is_non_deductible=False,
                requires_exclusive_use=False,
            ),
            fixed_pct=Decimal("0.50"),
            citations=(
                CategoryCitation(
                    source=CategoryCitationSource.MANUAL_RENTA,
                    reference="Manual práctico Renta 2025, regla de prueba territorial",
                    locator="test",
                    url=parse_http_url(RENTA_REGIMEN_CITATION_URL_FIXTURE),
                    quote=tr("Texto de prueba para override territorial."),
                    source_ref="aeat-renta-2025-manual-parte1",
                    valid_from=date(2025, 1, 1),
                    valid_to=date(2025, 12, 31),
                ),
            ),
            notes=tr("Override territorial de prueba."),
        ),
    )


# ---------------------------------------------------------------------------
# Residence CCAA derived from the active profile at the repository boundary.
# ---------------------------------------------------------------------------


def _profile_with_ccaa(ccaa_value: str | None) -> UserProfileRecord:
    """A user profile carrying an optional ``tax_residence.ccaa`` fact."""
    facts = (UserProfileFact(path="identity.tax_id", value="X0001500M"),)
    if ccaa_value is not None:
        facts = (*facts, UserProfileFact(path="tax_residence.ccaa", value=ccaa_value))
    return create_user_profile_record(
        setup_state=ProfileSetupState.COMPLETE,
        profile_id="11111111-1111-4111-8111-111111111111",
        facts=facts,
        context=profile_creation_context_for_test(),
    )


def test_repository_wrapper_residence_ccaa_is_byte_identical_while_override_empty(
    secure_objects: SecureObjectRepository, authority_operation: PinnedAuthorityOperation
) -> None:
    """Deriving residence CCAA from the profile changes nothing without overrides.

    With the registry override layer empty, aggregating through the repository
    wrapper with a profile declaring ``tax_residence.ccaa = madrid`` produces
    casilla totals and observations byte-identical to the no-residence case.
    """
    invoice = _invoice(ledger_expense_transaction("row-region-wrapper-inert").transaction_id)
    linked = ledger_expense_transaction("row-region-wrapper-inert", purchase_invoice_evidence_id=invoice.invoice_id)
    TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((linked,), authority=authority_operation), operation=authority_operation
    )
    InvoiceCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        build_invoice_catalogue((invoice,)), operation=authority_operation
    )

    def _run(profile_record: UserProfileRecord | None) -> RentaLedgerExpenseAggregation:
        with bundled_indexed_authority().operation() as operation:
            return aggregate_renta_ledger_expenses_from_repositories(
                bucket_id=SECURE_OBJECTS_BUCKET_ID,
                period=_ANNUAL_2025,
                ports=_renta_ports(
                    transaction_repository=TransactionCatalogueRepository(
                        bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                    ),
                    invoice_repository=InvoiceCatalogueRepository(
                        bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                    ),
                ),
                profile_year=2025,
                profile_record=profile_record,
                prorrata_register_repository=ProrrataRegisterRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                operation=operation,
            )

    with_madrid = _run(_profile_with_ccaa("madrid"))
    without_region = _run(_profile_with_ccaa(None))

    assert with_madrid.casilla_values == without_region.casilla_values
    assert with_madrid.observations == without_region.observations
    assert with_madrid.issues == without_region.issues == ()


def test_repository_wrapper_threads_profile_residence_into_region_override_selection(
    secure_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The residence CCAA derived from the profile reaches override selection.

    A GASTOS_BANCARIOS row with a synthetic Canarias override: a profile declaring
    ``tax_residence.ccaa = canarias`` selects the override THROUGH the repository
    wrapper (deductible halved), proving the residence derived from the profile
    flows end-to-end; a Madrid profile falls through to state law, proving the
    derived residence is the actual selector and is not silently dropped.
    """
    row = ledger_expense_transaction(
        "row-region-wrapper-hit",
        amount=Decimal("100.00"),
        taxable_base=Decimal("100.00"),
        category=SpendingCategory.from_registry("gastos_bancarios"),
    )
    TransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects).save(
        TransactionCatalogue.from_transactions((row,), authority=authority_operation), operation=authority_operation
    )
    overrides = {
        CCAA.from_registry(
            str(
                resolve_ccaa_catalogue(effective_date=None, authority=authority_operation).require_member_name(
                    "CANARIAS"
                )
            )
        ): {
            SpendingCategory.from_registry("gastos_bancarios"): _region_override_profile(
                SpendingCategory.from_registry("gastos_bancarios")
            )
        },
    }

    def _run(profile_record: UserProfileRecord | None) -> RentaLedgerExpenseAggregation:
        with bundled_indexed_authority().operation() as operation:
            return aggregate_renta_ledger_expenses_from_repositories(
                bucket_id=SECURE_OBJECTS_BUCKET_ID,
                period=_ANNUAL_2025,
                ports=_renta_ports(
                    transaction_repository=TransactionCatalogueRepository(
                        bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                    ),
                    invoice_repository=InvoiceCatalogueRepository(
                        bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                    ),
                ),
                profile_year=2025,
                profile_record=profile_record,
                region_category_overrides=overrides,
                prorrata_register_repository=ProrrataRegisterRepository(
                    bucket_id=SECURE_OBJECTS_BUCKET_ID, objects=secure_objects
                ),
                operation=operation,
            )

    matched = _run(_profile_with_ccaa("canarias"))
    assert matched.issues == ()
    assert matched.observations[0].proportionality_kind == ProportionalityKind.from_registry(
        "fixed_percentage",
        requires_fixed_pct=True,
        is_full_deductible=False,
        is_usage_ratio=False,
        is_statutory_cap=False,
        is_non_deductible=False,
        requires_exclusive_use=False,
    )
    assert matched.observations[0].deductible_amount == Decimal("50.0000")

    other_region = _run(_profile_with_ccaa("madrid"))
    assert other_region.issues == ()
    assert other_region.observations[0].proportionality_kind != ProportionalityKind.from_registry(
        "fixed_percentage",
        requires_fixed_pct=True,
        is_full_deductible=False,
        is_usage_ratio=False,
        is_statutory_cap=False,
        is_non_deductible=False,
        requires_exclusive_use=False,
    )
    assert other_region.observations[0].deductible_amount == Decimal("100.00")
