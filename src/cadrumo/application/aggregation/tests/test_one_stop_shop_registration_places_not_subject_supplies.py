"""A supply not subject by the place-of-supply rules lands in box 120 or box 123 by the one-stop-shop registration.

Modelo 303 box 120 declares those supplies "excepto las incluidas en la casilla
123", and box 123 those "acogidas a los regímenes especiales de ventanilla
única" (Modelo 390 boxes 110 and 126 over the year). A taxpayer is under a
scheme only by declaring its start (LIVA arts. 163 noniesdecies, 163 duovicies
and 163 septvicies). An invoice names its scheme; a ledger row with no invoice
does not, so it reaches box 120 only where the profile states the taxpayer is
registered in no scheme, and is otherwise held with a finding naming it.

Oracle, at every supported year: a Union-scheme invoice with base 640,00
declares 640,00 in box 123 and box 126; a ledger-only sale with base 1.500,00
reaches box 120 when the profile states ``iva.oss_enrolled`` false, and with
nothing stated reaches neither box and is reported by its row. No mocks,
stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import TransactionKind
from ....domain.iva.oss import OssIossRegime
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...modelo.work_profile import ModeloWorkProfile
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryInvoiceCatalogueRepository,
    InMemoryTransactionCatalogueRepository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEARS = tuple(filing_year_envelope().years)
_SCHEME_BASE = Decimal("640.00")
_LEDGER_BASE = Decimal("1500.00")

_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"
_BOX_123 = "modelo-303-casilla-123-no-sujetas-ventanilla-unica-base"
_BOX_110 = "modelo-390-volumen-no-sujetas-reglas-localizacion-base"
_BOX_126 = "modelo-390-volumen-oss-no-sujetas-localizacion-base"


def _union_scheme_sale(year: int) -> Invoice:
    line = InvoiceLine(
        description="Curso en línea",
        quantity=Decimal("1"),
        unit_price=_SCHEME_BASE,
        subtotal=_SCHEME_BASE,
        iva_rate=IvaRate.from_registry("EXEMPT"),
        iva_amount=Decimal("0"),
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "bucket_id": BUCKET_ID,
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "OSS-1",
            "issued_at": date(year, 8, 20),
            "counterparty_name": "Example Consumer",
            "counterparty_country": "DE",
            "counterparty_tax_id": "DE345678901",
            "base_total": _SCHEME_BASE,
            "iva_total": Decimal("0"),
            "grand_total": _SCHEME_BASE,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": IvaCategory("operacion_no_sujeta"),
            "oss_ioss_regime": OssIossRegime("union_scheme"),
            "oss_transaction_kind": TransactionKind("oss_union_services"),
        }
    )


def _ledger_only_sale(year: int) -> Transaction:
    booked = date(year, 8, 14)
    return Transaction.model_validate(
        {
            "raw": RawTransaction(
                provider_transaction_id="sale-1",
                booked_date=booked,
                value_date=booked,
                amount=_LEDGER_BASE,
                currency="EUR",
                counterparty="Example Client Ltd",
                description="servicios sale-1",
                provenance=RawProvenance(
                    source_path=Path("ledger.csv"),
                    source_sha256="e" * 64,
                    source_row_index=1,
                    source_format=SourceFormat.MANUAL,
                    ingested_at=datetime(1980, 12, 1, 12, 0, tzinfo=UTC),
                    provider_name="manual-ledger",
                ),
                raw_fields={"source_kind": "ledger_transaction"},
            ),
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "business_pct": None,
            "taxable_base": _LEDGER_BASE,
            "iva_rate": Decimal("0"),
            "iva_amount": Decimal("0"),
            "recargo_amount": None,
            "iva_category": IvaCategory("operacion_no_sujeta"),
            "exemption_article": None,
            "art_104_tres_exclusion": None,
            "prorrata_reference": None,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "fx_rate": None,
            "value_in_eur": None,
            "classified_at": datetime(1980, 12, 2, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        }
    )


def _profile(year: int, *, registered: bool | None) -> ModeloWorkProfile:
    operation = governed_facts_in_scope()
    assert isinstance(operation, PinnedAuthorityOperation)
    facts = [UserProfileFact(path="identity.tax_id", value="X0001500M")]
    if registered is not None:
        facts.append(
            UserProfileFact.model_validate(
                {"path": "iva.oss_enrolled", "value": registered, "valid_from": date(year, 1, 1)}
            )
        )
    return ModeloWorkProfile(
        record=create_user_profile_record(
            setup_state=ProfileSetupState.COMPLETE,
            profile_id=BUCKET_ID,
            facts=tuple(facts),
            context=operation.profile_create_context(),
        ),
        profile_decode_context=operation.profile_decode_context(),
    )


def _resolve(
    year: int,
    modelo: str,
    period: str,
    *,
    invoices: tuple[Invoice, ...] = (),
    transactions: tuple[Transaction, ...] = (),
    profile: ModeloWorkProfile | None = None,
    operation: PinnedAuthorityOperation,
) -> CalculationSourceResolution:
    invoice_repository = InMemoryInvoiceCatalogueRepository()
    invoice_repository.save(
        InvoiceCatalogue(invoices={invoice.invoice_id: invoice for invoice in invoices}), operation=operation
    )
    transaction_repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    transaction_repository.save(
        TransactionCatalogue.from_transactions(transactions, authority=operation), operation=operation
    )
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=transaction_repository,
            invoice_repository=invoice_repository,
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo=modelo,
                filing_year=year,
                period=Period.from_year_and_code(year, period),
                revision=published_snapshot(modelo, filing_year=year, period=period).revision,
                profile=profile,
                operation=operation,
            ),
        )


def _value(resolution: CalculationSourceResolution, binding: str) -> Decimal:
    return resolution.binding_values.get(binding, Decimal("0"))


@pytest.mark.parametrize("year", _YEARS)
def test_a_union_scheme_sale_reaches_box_123_and_box_126(year: int, operation: PinnedAuthorityOperation) -> None:
    quarter = _resolve(year, "303", "3T", invoices=(_union_scheme_sale(year),), operation=operation)
    annual = _resolve(year, "390", "0A", invoices=(_union_scheme_sale(year),), operation=operation)

    assert _value(quarter, _BOX_123) == _SCHEME_BASE, quarter.binding_values
    assert _value(quarter, _BOX_120) == Decimal("0"), quarter.binding_values
    assert _value(annual, _BOX_126) == _SCHEME_BASE, annual.binding_values
    assert _value(annual, _BOX_110) == Decimal("0"), annual.binding_values


@pytest.mark.parametrize("year", _YEARS)
def test_a_ledger_only_sale_reaches_box_120_when_the_profile_states_no_scheme(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    profile = _profile(year, registered=False)
    quarter = _resolve(year, "303", "3T", transactions=(_ledger_only_sale(year),), profile=profile, operation=operation)
    annual = _resolve(year, "390", "0A", transactions=(_ledger_only_sale(year),), profile=profile, operation=operation)

    assert _value(quarter, _BOX_120) == _LEDGER_BASE, quarter.binding_values
    assert _value(annual, _BOX_110) == _LEDGER_BASE, annual.binding_values
    assert not [d for d in quarter.diagnostics if d.reason == "source_domain_not_ready"], quarter.diagnostics


@pytest.mark.parametrize("registered", [None, True])
@pytest.mark.parametrize("year", _YEARS)
def test_a_ledger_only_sale_is_held_and_named_otherwise(
    year: int, registered: bool | None, operation: PinnedAuthorityOperation
) -> None:
    sale = _ledger_only_sale(year)
    resolution = _resolve(
        year, "303", "3T", transactions=(sale,), profile=_profile(year, registered=registered), operation=operation
    )

    assert _value(resolution, _BOX_120) == Decimal("0"), resolution.binding_values
    assert _value(resolution, _BOX_123) == Decimal("0"), resolution.binding_values
    held = [d for d in resolution.diagnostics if d.reason == "source_domain_not_ready"]
    assert [d.source_ref for d in held] == [f"transaction:{sale.transaction_id}"], resolution.diagnostics
