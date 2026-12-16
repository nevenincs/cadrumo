"""A distance sale dispatched from Spain is located by the seller's LIVA art. 73 position.

LIVA art. 68.Tres.b) keeps in the TAI an intra-community distance sale of goods
dispatched from here by a seller established only here "que no se haya superado
el límite previsto en el artículo 73 de esta Ley, ni se haya ejercitado la
opción de tributación en destino". Otherwise art. 68.Cuatro locates it in the
Member State of arrival, so it is not subject here and Modelo 303 declares its
base in box 120. Art. 73 fixes the limit at 10.000 euros, read here from the
dated registry value rather than written into the test, and says it "no será de
aplicación cuando las ventas a distancia intracomunitarias de bienes sean
efectuadas, total o parcialmente, desde un Estado miembro distinto del de
establecimiento": a sale dispatched from another Member State is located at
destination whatever the limit.

Oracle, at every supported year, for a synthetic 1.000,00 sale to a consumer in
France:

- dispatched from Spain, below the limit, no option: taxed in Spain at the
  general rate, 1.000,00 base and 210,00 cuota in the repercutido general
  boxes, nothing in box 120;
- limit exceeded, option exercised, or dispatched from another Member State
  even below the limit: not subject, 1.000,00 in box 120 and no Spanish cuota;
- a needed fact unstated: held, with one missing input naming the facts and
  quoting the registry limit; no category is reached.

No mocks, stubs, skips or xfail.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource

from ....core.classifier_input_source import ClassifierInputSource
from ....core.decimal.formatting import format_decimal
from ....core.iva_category_resolution import IvaCategoryOutcome
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import IvaRate, PaymentStatus, invoice_class_simplificada
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.classification import CustomerTaxStatus, DistanceSalePlace, distance_sale_place
from ....domain.iva.schema import (
    InvoiceKind,
    IvaCategory,
    IvaRateKind,
    IvaTerritorialScope,
    require_eu_member_state,
)
from ....domain.iva.supply_nature import SupplyNature
from ....domain.modelos.invoice_fingerprint import InvoiceFingerprintSnapshot
from ....domain.modelos.work_unit import WorkUnit, derive_work_unit_id
from ....domain.transactions.models import TransactionCatalogue
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...ledger.classification_assembly import (
    ClassificationAssembly,
    DeclaredFact,
    DeclaredFacts,
    assemble_classification_criteria,
    classify_from_assembled_criteria,
    distance_sales_threshold,
)
from ...ledger.classification_category_resolution import resolve_ingestion_iva_category
from ...ledger.classifier_inputs import ClassifierInputs
from ...ledger.confirm_establishment import filer_distance_sale_place
from ..invoice_filing_fingerprint import CURRENT_INVOICE_FIELD_SET_VERSION, fingerprint_scope_is_narrower
from ..renta_imputation import ImputationCriteria
from ..source_mesh import CalculationSourceContext, CalculationSourceResolution
from .ledger_source_mesh_support import (
    BUCKET_ID,
    InMemoryInvoiceCatalogueRepository,
    InMemoryTransactionCatalogueRepository,
    empty_prorrata_repository,
    ledger_iva_resolver,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_YEARS = tuple(filing_year_envelope().years)
_BASE = Decimal("1000.00")
_CUOTA = Decimal("210.00")
_BOX_120 = "modelo-303-casilla-120-no-sujetas-reglas-localizacion-base"
_GENERAL_BASE = "modelo-303-iva-repercutido-general-base"
_GENERAL_CUOTA = "modelo-303-iva-repercutido-general-cuota"

#: (dispatched from Spain, threshold exceeded, destination option) -> where art. 68 places the sale.
_STATED: dict[str, tuple[bool | None, bool | None, bool | None, DistanceSalePlace]] = {
    "below-limit-no-option": (True, False, False, DistanceSalePlace.IN_SPAIN),
    "limit-exceeded": (True, True, False, DistanceSalePlace.AT_DESTINATION),
    "option-exercised": (True, False, True, DistanceSalePlace.AT_DESTINATION),
    "dispatched-from-another-state": (False, False, False, DistanceSalePlace.AT_DESTINATION),
    "dispatched-elsewhere-nothing-else-stated": (False, None, None, DistanceSalePlace.AT_DESTINATION),
}
_UNSTATED: dict[str, tuple[bool | None, bool | None, bool | None]] = {
    "nothing-stated": (None, None, None),
    "option-unstated": (True, False, None),
    "limit-unstated": (True, None, False),
    "dispatch-unstated": (None, False, False),
    "limit-exceeded-dispatch-unstated": (None, True, None),
    "option-exercised-dispatch-unstated": (None, None, True),
}


def _assemble(on: date, place: DistanceSalePlace | None, operation: PinnedAuthorityOperation) -> ClassificationAssembly:
    profile = ClassifierInputSource.PROFILE_AUTHORITY
    return assemble_classification_criteria(
        operation=operation,
        transaction_date=on,
        direction=InvoiceKind.ISSUED,
        inputs=ClassifierInputs(),
        declared=DeclaredFacts(
            supply_nature=DeclaredFact(value=SupplyNature.GOODS, source=ClassifierInputSource.OPERATOR_ASSERTION),
            customer_tax_status=DeclaredFact(
                value=CustomerTaxStatus.from_registry("b2c_consumer"),
                source=ClassifierInputSource.OPERATOR_ASSERTION,
            ),
            issuer_scope=DeclaredFact(value=IvaTerritorialScope.from_registry("es_mainland"), source=profile),
            customer_scope=DeclaredFact(
                value=IvaTerritorialScope.from_registry("eu_member"),
                source=ClassifierInputSource.DOCUMENT_EVIDENCE,
            ),
            distance_sale_place=None if place is None else DeclaredFact(value=place, source=profile),
        ),
        rate_tier=IvaRateKind("general"),
    )


def _sale(on: date, category: IvaCategory, *, taxed_here: bool, authority: GovernedFactSource) -> Invoice:
    cuota = _CUOTA if taxed_here else Decimal("0")
    line = InvoiceLine(
        description="Lámpara de mesa",
        quantity=Decimal("1"),
        unit_price=_BASE,
        subtotal=_BASE,
        iva_rate=IvaRate.from_registry("RATE_21" if taxed_here else "EXEMPT"),
        iva_amount=cuota,
    )
    return Invoice.model_validate(
        {
            "bucket_id": BUCKET_ID,
            "kind": InvoiceKind.ISSUED,
            "invoice_number": "VD-1",
            # A consumer has no tax identifier to print, so the sale is a factura simplificada.
            "invoice_class": invoice_class_simplificada(authority=authority),
            "issued_at": on,
            "counterparty_name": "Consumidor final",
            "counterparty_country": "FR",
            "base_total": _BASE,
            "iva_total": cuota,
            "grand_total": _BASE + cuota,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": category,
        }
    )


def _resolve(year: int, invoice: Invoice, *, operation: PinnedAuthorityOperation) -> CalculationSourceResolution:
    invoice_repository = InMemoryInvoiceCatalogueRepository()
    invoice_repository.save(InvoiceCatalogue(invoices={invoice.invoice_id: invoice}), operation=operation)
    transaction_repository = InMemoryTransactionCatalogueRepository(bucket_id=BUCKET_ID)
    transaction_repository.save(TransactionCatalogue.from_transactions((), authority=operation), operation=operation)
    with bundled_indexed_authority().operation() as operation:
        return ledger_iva_resolver(
            transaction_repository=transaction_repository,
            invoice_repository=invoice_repository,
            prorrata_register_repository=empty_prorrata_repository(),
        ).resolve(
            CalculationSourceContext(
                bucket_id=BUCKET_ID,
                modelo="303",
                filing_year=year,
                period=Period.from_year_and_code(year, "2T"),
                revision=published_snapshot("303", filing_year=year, period="2T").revision,
                operation=operation,
            ),
        )


def _value(resolution: CalculationSourceResolution, binding: str) -> Decimal:
    return resolution.binding_values.get(binding, Decimal("0"))


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("case", sorted(_STATED))
def test_a_stated_art_73_position_places_the_sale_and_its_boxes(
    year: int, case: str, operation: PinnedAuthorityOperation
) -> None:
    dispatched_from_spain, exceeded, option, expected_place = _STATED[case]
    on = date(year, 5, 12)
    place = distance_sale_place(
        dispatched_from_spain=dispatched_from_spain, threshold_exceeded=exceeded, destination_option=option
    )
    assembly = _assemble(on, place, operation)
    result = classify_from_assembled_criteria(assembly, operation=operation)

    assert place is expected_place
    assert assembly.missing == (), assembly.missing
    assert result is not None
    taxed_here = expected_place is DistanceSalePlace.IN_SPAIN
    if taxed_here:
        assert result.matched_rule_id == "R14_distance_sales_b2c_in_spain", result
        assert result.category == IvaCategory("domestic_general"), result
    else:
        assert result.matched_rule_id == "R15_distance_sales_b2c", result
        assert result.category == IvaCategory("operacion_no_sujeta"), result

    quarter = _resolve(
        year, _sale(on, result.category, taxed_here=taxed_here, authority=operation), operation=operation
    )

    if taxed_here:
        assert _value(quarter, _GENERAL_BASE) == _BASE, quarter.binding_values
        assert _value(quarter, _GENERAL_CUOTA) == _CUOTA, quarter.binding_values
        assert _value(quarter, _BOX_120) == Decimal("0"), quarter.binding_values
    else:
        assert _value(quarter, _BOX_120) == _BASE, quarter.binding_values
        assert _value(quarter, _GENERAL_BASE) == Decimal("0"), quarter.binding_values
        assert _value(quarter, _GENERAL_CUOTA) == Decimal("0"), quarter.binding_values


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("case", sorted(_UNSTATED))
def test_an_unstated_art_73_position_holds_the_sale_with_a_named_reason(
    year: int, case: str, operation: PinnedAuthorityOperation
) -> None:
    dispatched_from_spain, exceeded, option = _UNSTATED[case]
    on = date(year, 5, 12)
    place = distance_sale_place(
        dispatched_from_spain=dispatched_from_spain, threshold_exceeded=exceeded, destination_option=option
    )
    assembly = _assemble(on, place, operation)

    assert place is None
    assert assembly.criteria is None
    assert classify_from_assembled_criteria(assembly, operation=operation) is None
    assert [gap.field for gap in assembly.missing] == ["distance_sale_place"], assembly.missing
    resolution = resolve_ingestion_iva_category(
        assembly, operation=operation, declared=DeclaredFacts(), rate_tier=IvaRateKind("general")
    )
    assert resolution.outcome is IvaCategoryOutcome.UNRESOLVED
    assert resolution.category is None
    threshold = format_decimal(distance_sales_threshold(on=on, operation=operation), normalize=True)
    assert threshold in assembly.missing[0].reason, assembly.missing[0]


@pytest.mark.parametrize("year", _YEARS)
def test_the_stated_dispatch_state_is_compared_with_spain_on_the_sale_date(
    year: int, operation: PinnedAuthorityOperation
) -> None:
    on = date(year, 5, 12)

    from_germany = filer_distance_sale_place(
        None, on=on, dispatch_member_state=require_eu_member_state("DE", authority=operation), operation=operation
    )
    from_spain = filer_distance_sale_place(
        None, on=on, dispatch_member_state=require_eu_member_state("ES", authority=operation), operation=operation
    )

    # No profile: the limit and the option are unstated. Dispatch from Germany
    # settles the place without them; dispatch from Spain cannot.
    assert from_germany is DistanceSalePlace.AT_DESTINATION
    assert from_spain is None


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.parametrize("changed_fact", ["threshold_exceeded", "destination_option"])
def test_art_73_profile_answers_are_read_on_the_sale_date(
    year: int, changed_fact: str, operation: PinnedAuthorityOperation
) -> None:
    path = f"iva.distance_sales_art_73_{changed_fact}"
    other = "destination_option" if changed_fact == "threshold_exceeded" else "threshold_exceeded"
    record = create_user_profile_record(
        profile_id=BUCKET_ID,
        setup_state=ProfileSetupState.INCOMPLETE,
        facts=(
            UserProfileFact(path=path, value=False, valid_to=date(year, 6, 30)),
            UserProfileFact(path=path, value=True, valid_from=date(year, 7, 1)),
            UserProfileFact(path=f"iva.distance_sales_art_73_{other}", value=False),
        ),
        context=operation.profile_create_context(),
    )
    spain = require_eu_member_state("ES", authority=operation)
    assert (
        filer_distance_sale_place(record, on=date(year, 6, 30), dispatch_member_state=spain, operation=operation)
        is DistanceSalePlace.IN_SPAIN
    )
    assert (
        filer_distance_sale_place(record, on=date(year, 7, 1), dispatch_member_state=spain, operation=operation)
        is DistanceSalePlace.AT_DESTINATION
    )
    assert (
        filer_distance_sale_place(record, on=date(year, 7, 1), dispatch_member_state=None, operation=operation) is None
    )


@pytest.mark.parametrize("year", _YEARS)
@pytest.mark.usefixtures("operation")
def test_an_invoice_fingerprint_without_dispatch_cannot_prove_iva_current(year: int) -> None:
    snapshot = published_snapshot("303", filing_year=year, period="2T")
    period = Period.from_year_and_code(year, "2T")
    stamp = datetime(year, 6, 30, tzinfo=UTC)
    work_unit = WorkUnit.model_validate(
        {
            "work_unit_id": derive_work_unit_id(
                bucket_id=BUCKET_ID, modelo="303", filing_year=year, period=period, revision_id=snapshot.revision.id
            ),
            "bucket_id": BUCKET_ID,
            "modelo": "303",
            "filing_year": year,
            "period": period,
            "revision_id": snapshot.revision.id,
            "name": "Distance sale currentness",
            "created_at": stamp,
            "updated_at": stamp,
        }
    )
    before_dispatch = InvoiceFingerprintSnapshot(
        rows=(), snapshot_fingerprint="a" * 64, captured_at=stamp, field_set_version=5
    )
    assert fingerprint_scope_is_narrower(
        before_dispatch,
        revision=snapshot.revision,
        work_unit=work_unit,
        criteria=ImputationCriteria(),
        authority=_pinned_operation(),
    )
    assert not fingerprint_scope_is_narrower(
        before_dispatch.model_copy(update={"field_set_version": CURRENT_INVOICE_FIELD_SET_VERSION}),
        revision=snapshot.revision,
        work_unit=work_unit,
        criteria=ImputationCriteria(),
        authority=_pinned_operation(),
    )
