"""An exempt purchase without a base is left out of the annual IVA summary by name, and owes the periodic return none.

A synthetic autónomo pays a bank fee of 1.20 EUR and the ledger row states no
base, tipo or cuota. A payment service is exempt under LIVA art. 20.Uno.18.º.
The Modelo 303 instructions say of the IVA deducible section: "En este apartado
no deben incluirse las adquisiciones a tipo cero o exentas", so the quarterly
return owes the row nothing. Modelo 390 declares it in box 230, "Adquisiciones
interiores exentas", so the annual summary leaves it out and names the missing base.

A fee whose IVA category nobody stated is another matter. Art. 20.Uno.18.º
leaves collection management and the custody or management of securities taxed,
so the fee may bear a deductible cuota and nothing is guessed for it: it is not
part of either return until it is categorised, and both name it as uncategorised.

Every case runs at every year of the registry's filing envelope.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope, revision_serving_period
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.categories.spending_category import SpendingCategory
from ....domain.iva.schema import IvaCashAccountingPaymentEvidence, IvaCashAccountingTreatment, IvaCategory
from ....domain.modelos.codes import ModeloCode
from ....domain.modelos.work_unit import WorkUnit, WorkUnitState, derive_work_unit_id
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ...ledger.preflight import LedgerPreflightIssueReason, issues_for_transaction
from ...ledger.tests.action_port_fakes import empty_usage_ratio_profile
from ...ledger.tests.preflight_test_support import preflight_transaction
from ...modelo.calculation_preparation import raise_if_ledger_preflight_blocks_calculation
from ...user_profile.tests.persona_profile_facts import persona_fact_strings
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
    left_out_movements,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_QUARTER = ("303", "2T")
_ANNUAL = ("390", "0A")
_EVIDENCE_FAILURE = "iva_selected_scope_evidence_failure"
_UNDECLARED_QUANTITY = "unrouted_declarable_quantity"
_EXEMPT_PURCHASES_BOX = "modelo-390-especificas-adquisiciones-interiores-exentas-base"


@pytest.fixture
def operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as pinned:
        yield pinned


def _fee(
    year: int,
    iva_category: str | None,
    *,
    direction: TransactionDirection = TransactionDirection.OUTGOING,
    taxable_base: Decimal | None = None,
    iva_rate: Decimal | None = None,
    iva_amount: Decimal | None = None,
    currency: str = "EUR",
) -> Transaction:
    return preflight_transaction(
        f"fee-{year}",
        direction=direction,
        amount=Decimal("1.20"),
        booked_date=date(year, 5, 4),
        category_id=SpendingCategory.from_registry("gastos_bancarios").value,
        taxable_base=taxable_base,
        iva_rate=iva_rate,
        iva_amount=iva_amount,
        iva_category=None if iva_category is None else IvaCategory(iva_category),
        purchase_invoice_evidence_id=None,
        currency=currency,
    )


def _ledger(row: Transaction, operation: PinnedAuthorityOperation) -> InMemoryTransactionCatalogueRepository:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
    return repository


def _resolve(
    row: Transaction, declaration: tuple[str, str], year: int, operation: PinnedAuthorityOperation
) -> CalculationSourceResolution:
    modelo, period = declaration
    return ledger_iva_resolver(
        transaction_repository=_ledger(row, operation),
        invoice_repository=empty_invoice_repository(),
        prorrata_register_repository=empty_prorrata_repository(),
    ).resolve(
        CalculationSourceContext(
            bucket_id=BUCKET_ID,
            modelo=modelo,
            filing_year=year,
            period=Period.from_year_and_code(year, period),
            revision=published_snapshot(modelo, filing_year=year, period=period).revision,
            operation=operation,
        ),
    )


def _evidence_failures(resolution: CalculationSourceResolution) -> list[str]:
    return [item.message for item in resolution.diagnostics if item.reason == _EVIDENCE_FAILURE]


def _check_ledger(
    row: Transaction, declaration: tuple[str, str], year: int, operation: PinnedAuthorityOperation
) -> None:
    modelo, code = declaration
    period = Period.from_year_and_code(year, code)
    revision_id = str(revision_serving_period(modelo, year, code).id)
    created = datetime(year, 7, 1, 9, 0, tzinfo=UTC)
    raise_if_ledger_preflight_blocks_calculation(
        work_unit=WorkUnit(
            work_unit_id=derive_work_unit_id(
                bucket_id=BUCKET_ID,
                modelo=ModeloCode(modelo),
                filing_year=year,
                period=period,
                revision_id=revision_id,
            ),
            bucket_id=BUCKET_ID,
            modelo=ModeloCode(modelo),
            filing_year=year,
            period=period,
            revision_id=revision_id,
            name=f"m{modelo}-{year}-{code}",
            created_at=created,
            updated_at=created,
            state=WorkUnitState.BORRADOR,
        ),
        revision=published_snapshot(modelo, filing_year=year, period=code).revision,
        transaction_repository=_ledger(row, operation),
        invoice_reader=empty_invoice_repository(),
        usage_ratio_profile_loader=empty_usage_ratio_profile,
        operation=operation,
        profile_values=persona_fact_strings(),
    )


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("category", ["domestic_exempt", "domestic_zero"])
def test_a_purchase_bearing_no_cuota_owes_the_periodic_return_no_figure(
    year: int, category: str, operation: PinnedAuthorityOperation
) -> None:
    fee = _fee(year, category)

    _check_ledger(fee, _QUARTER, year, operation)
    resolution = _resolve(fee, _QUARTER, year, operation)

    assert _evidence_failures(resolution) == []
    assert not any(resolution.binding_values.values())


@pytest.mark.parametrize("year", _YEARS)
def test_the_same_exempt_fee_is_left_out_of_the_annual_summary_for_its_base(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    fee = _fee(year, "domestic_exempt")

    _check_ledger(fee, _ANNUAL, year, operation)
    resolution = _resolve(fee, _ANNUAL, year, operation)

    assert left_out_movements(resolution) == [(fee.transaction_id, "missing_taxable_base")]
    assert _evidence_failures(resolution) == []
    assert not any(resolution.binding_values.values())


@pytest.mark.parametrize("year", _YEARS)
def test_an_exempt_fee_with_its_base_is_declared_by_the_annual_summary_and_not_by_the_periodic_return(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    """The quarter owes the stated base no box; the annual summary declares it in box 230."""
    fee = _fee(year, "domestic_exempt", taxable_base=Decimal("1.20"), iva_rate=Decimal("0"), iva_amount=Decimal("0.00"))

    quarter = _resolve(fee, _QUARTER, year, operation)
    annual = _resolve(fee, _ANNUAL, year, operation)

    for resolution in (quarter, annual):
        assert left_out_movements(resolution) == []
        assert _evidence_failures(resolution) == []
    assert not any(quarter.binding_values.values())
    assert _UNDECLARED_QUANTITY not in {item.reason for item in quarter.diagnostics}
    assert {str(key): value for key, value in annual.binding_values.items() if value} == {
        _EXEMPT_PURCHASES_BOX: Decimal("1.20")
    }
    assert _UNDECLARED_QUANTITY not in {item.reason for item in annual.diagnostics}


@pytest.mark.parametrize("year", _YEARS)
def test_the_ledger_check_keeps_naming_the_missing_base(year: int, operation: PinnedAuthorityOperation) -> None:
    """The ledger's own readiness serves every return, so the gap the annual summary needs stays visible."""
    issues = issues_for_transaction(
        _fee(year, "domestic_exempt"),
        period=Period.from_year_and_code(year, "2T"),
        operation=operation,
        linked_invoices={},
    )

    assert LedgerPreflightIssueReason.MISSING_TAXABLE_BASE in {issue.reason for issue in issues}


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("declaration", [_QUARTER, _ANNUAL])
def test_a_fee_with_no_iva_category_is_left_out_of_each_return_and_named(
    year: int, declaration: tuple[str, str], operation: PinnedAuthorityOperation
) -> None:
    fee = _fee(year, None)

    _check_ledger(fee, declaration, year, operation)
    resolution = _resolve(fee, declaration, year, operation)

    assert _evidence_failures(resolution) == []
    assert [
        item.reason for item in resolution.diagnostics if item.source_ref == f"transaction:{fee.transaction_id}"
    ] == ["iva_movement_uncategorised"]
    assert not any(resolution.binding_values.values())


@pytest.mark.parametrize(
    ("category", "direction", "iva_amount"),
    [
        pytest.param("domestic_general", TransactionDirection.OUTGOING, None, id="taxed-purchase"),
        pytest.param("domestic_exempt", TransactionDirection.INCOMING, None, id="own-exempt-sale"),
        pytest.param("domestic_exempt", TransactionDirection.OUTGOING, Decimal("0.21"), id="exempt-stating-a-cuota"),
    ],
)
def test_a_row_the_periodic_return_may_declare_is_left_out_for_its_base(
    category: str, direction: TransactionDirection, iva_amount: Decimal | None, operation: PinnedAuthorityOperation
) -> None:
    year = max(_YEARS)
    row = _fee(year, category, direction=direction, iva_amount=iva_amount)

    _check_ledger(row, _QUARTER, year, operation)
    resolution = _resolve(row, _QUARTER, year, operation)

    assert left_out_movements(resolution) == [(row.transaction_id, "missing_taxable_base")]
    assert _evidence_failures(resolution) == []
    assert not any(resolution.binding_values.values())


def test_an_exempt_fee_under_the_criterio_de_caja_is_left_out_for_its_tipo(
    operation: PinnedAuthorityOperation,
) -> None:
    """Boxes 74 and 75 declare purchases affected by that regime; the ledger already requires their base."""
    year = max(_YEARS)
    fee = _fee(year, "domestic_exempt").model_copy(
        update={
            "cash_accounting_treatment": IvaCashAccountingTreatment("supplier_regime"),
            "operation_date": date(year, 5, 4),
            "taxable_base": Decimal("1.20"),
            "iva_amount": Decimal("0"),
            "cash_accounting_payment_evidence": (
                IvaCashAccountingPaymentEvidence(
                    payment_date=date(year, 5, 4), taxable_base=Decimal("1.20"), iva_amount=Decimal("0")
                ),
            ),
        }
    )

    _check_ledger(fee, _QUARTER, year, operation)

    assert left_out_movements(_resolve(fee, _QUARTER, year, operation)) == [(fee.transaction_id, "missing_iva_rate")]
