"""A self-assessed cuota is declared with the operation; only its deduction waits for the invoice.

Under inversión del sujeto pasivo the Spanish recipient is the sujeto pasivo
(LIVA art. 84.Uno.2.º) and the cuota accrues when the operation takes place
(art. 75), whatever evidence is on file. The right to deduct it is what needs
the factura (art. 97.Uno). The ledger dropped a reverse-charge purchase whole
when it held no invoice, so the self-assessment never reached casillas 10 to 13
and the return understated the cuota devengada.

Oracle, at every supported year: a 1.000,00 purchase self-assessed at 21 %
declares base 1.000,00 and cuota 210,00 on its devengado boxes with or without
its invoice. Without the invoice it deducts nothing and the row is reported as
missing its deduction invoice; with the invoice it also deducts 210,00, so the
pair nets to zero exactly as before.

Real-behaviour: the real ledger classifier, the typed source mesh resolver and
the published 303 bindings of each year. No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.iva.schema import IvaCategory
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryTransactionCatalogueRepository,
    empty_invoice_repository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)
from .ledger_transaction_support import iva_transaction

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("1000.00")
_CUOTA = Decimal("210.00")

# Casillas 12/13 accrue the domestic reverse charge; its deduction joins 28/29.
_INTERIOR = (
    ("domestic_current", "invoice_evidence"),
    IvaCategory("domestic_reverse_charge"),
    "modelo-303-iva-autorepercutido-interior-devengado-base",
    "modelo-303-iva-autorepercutido-interior-devengado-cuota",
    "modelo-303-iva-autorepercutido-interior-deducible-cuota",
)
# Casillas 10/11 accrue an intra-Community acquisition; its deduction is 36/37.
_INTRACOMUNITARIA = (
    ("intra_eu_current", "intra_eu_self_assessment"),
    IvaCategory("intra_community_service_acquisition_reverse_charge"),
    "modelo-303-iva-autorepercutido-intracomunitaria-devengado-base",
    "modelo-303-iva-autorepercutido-intracomunitaria-devengado-cuota",
    "modelo-303-iva-autorepercutido-intracomunitaria-deducible-cuota",
)


def _purchase(year: int, deduction: tuple[str, str], category: IvaCategory, *, invoice_held: bool) -> Transaction:
    """A self-assessed purchase: the bank paid the base alone, the recipient owes the cuota."""
    row = iva_transaction(
        "self-assessed-purchase",
        direction=TransactionDirection.OUTGOING,
        amount=_BASE,
        taxable_base=_BASE,
        iva_amount=_CUOTA,
        booked_date=date(year, 2, 10),
        iva_category=category,
        counterparty_country="FR" if category == _INTRACOMUNITARIA[1] else None,
    )
    if invoice_held:
        kind, authority = deduction
        assert row.deduction_provenance is not None
        provenance = row.deduction_provenance.model_copy(
            update={"authority": IvaDeductionEvidenceAuthority.from_registry(authority)}
        )
        return row.model_copy(
            update={"deduction_fact_kind": IvaDeductionFactKind.from_registry(kind), "deduction_provenance": provenance}
        )
    return row.model_copy(update={"deduction_fact_kind": None, "deduction_provenance": None})


def _resolve(year: int, row: Transaction, *, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    repository.save(TransactionCatalogue.from_transactions((row,), authority=operation), operation=operation)
    period = Period.from_year_and_code(year, "1T")
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=repository,
            invoice_repository=empty_invoice_repository(),
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=period,
                revision=published_snapshot("303", filing_year=year, period="1T").revision,
                operation=operation,
            ),
        )


def _value(resolution: CalculationSourceResolution, binding: str) -> Decimal:
    return resolution.binding_values.get(binding, Decimal("0"))


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("family", [_INTERIOR, _INTRACOMUNITARIA], ids=["interior", "intracomunitaria"])
def test_the_self_assessment_is_declared_without_its_invoice_and_nothing_is_deducted(
    year: int, family: tuple[tuple[str, str], IvaCategory, str, str, str], operation: PinnedAuthorityOperation
) -> None:
    deduction, category, devengado_base, devengado_cuota, deducible_cuota = family
    row = _purchase(year, deduction, category, invoice_held=False)

    resolution = _resolve(year, row, operation=operation)

    assert _value(resolution, devengado_base) == _BASE, resolution.binding_values
    assert _value(resolution, devengado_cuota) == _CUOTA, resolution.binding_values
    assert _value(resolution, deducible_cuota) == Decimal("0"), resolution.binding_values
    assert row.transaction_id in resolution.source_transaction_ids
    assert "iva_deduction_withheld_without_invoice" in {diagnostic.reason for diagnostic in resolution.diagnostics}


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("family", [_INTERIOR, _INTRACOMUNITARIA], ids=["interior", "intracomunitaria"])
def test_with_its_invoice_the_self_assessment_is_also_deducted_and_nets_to_zero(
    year: int, family: tuple[tuple[str, str], IvaCategory, str, str, str], operation: PinnedAuthorityOperation
) -> None:
    deduction, category, devengado_base, devengado_cuota, deducible_cuota = family

    resolution = _resolve(year, _purchase(year, deduction, category, invoice_held=True), operation=operation)

    assert _value(resolution, devengado_base) == _BASE, resolution.binding_values
    assert _value(resolution, devengado_cuota) == _CUOTA, resolution.binding_values
    assert _value(resolution, deducible_cuota) == _CUOTA, resolution.binding_values
    assert "iva_deduction_withheld_without_invoice" not in {diagnostic.reason for diagnostic in resolution.diagnostics}
