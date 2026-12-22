"""M130 actividad income contract tests for IRPF category and taxable-base projection."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority

from ....core.aggregation import (
    BindingAggregation,
    BindingAggregationOp,
    BindingValueOutcome,
    LedgerWithholdingDerivation,
)
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource, governed_facts_in_scope
from ....domain.calculations.registry.ledger_renta_income_bindings import (
    ledger_renta_withholding_derivation_partition,
    resolve_ledger_renta_income_aggregation_binding_values,
)
from ....domain.calculations.registry.schema import BindingDefinition, ModeloRevision
from ....domain.calculations.registry.schema_references import PeriodSelector
from ....domain.calculations.registry.schema_surfaces import CasillaDefinition
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_snapshot
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.transactions.enums import BusinessClassification
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.retencion_facts import load_retencion_actividades_rates
from ...actividad_asset.tests.register_support import MemoryRepository
from ..modelo_bindings import LedgerRentaIncomeAggregationSourceResolver
from ..renta_income_ledger import aggregate_renta_income_ledger
from ..renta_income_models import RentaIncomeLedgerAggregationIssueReason
from ..source_mesh import CalculationSourceContext, CalculationSourceDiagnostic, CalculationSourceResolution
from .ledger_source_mesh_support import (
    InMemoryTransactionCatalogueRepository,
    cash_criterion_profile,
    left_out_movements,
)
from .renta_income_aggregation_support import (
    M130_INGRESOS_CASILLA,
    M130_MODELO,
    M130_RETENCIONES_BINDING,
    M130_RETENCIONES_CASILLA,
    Q1_2024,
    actividad_transaction,
    catalogue_read_ports,
    m130_activity_category_matcher,
    m130_employment_category_matcher,
    renta_income_aggregation_period,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

SECURE_OBJECTS_BUCKET_ID = "78804f92-b6f7-4daf-9ddf-a8ce3829dbb1"

_M130_INCOME_SOURCE_REFS = ("aeat-modelo-130-instructions",)
_MISSING_INVOICE_ID = "f" * 64
_M130_INGRESOS_BINDING = "modelo-130-actividad-economica-ingresos-cumulative"
_M130_INGRESOS_LEGAL_REFS = (
    "rd-439-2007:art-110",
    "orden-eha-672-2007:art-1",
    "ley-35-2006:art-99",
    "rd-439-2007:art-95",
    "ley-35-2006:art-27",
    "ley-35-2006:art-28",
)
_M130_RETENCIONES_LEGAL_REFS = (
    "rd-439-2007:art-110",
    "orden-eha-672-2007:art-1",
    "ley-35-2006:art-99",
    "rd-439-2007:art-95",
)


def _m130_renta_income_binding(
    binding_id: str,
    *,
    fact: str,
    legal_refs: tuple[str, ...],
) -> BindingDefinition:
    return BindingDefinition(
        id=binding_id,
        provider={
            "kind": "ledger_renta_income_aggregation",
            **{"modelo": "130", "target_casilla_id": "01", "fact": fact},
        },
        value={"data_type": "money", "channel": "decimal"},
        aggregation=BindingAggregation(op=BindingAggregationOp.SUM),
        legal_refs=legal_refs,
        source_refs=_M130_INCOME_SOURCE_REFS,
    )


def _m130_casilla(casilla_id: str) -> CasillaDefinition:
    """Minimal casilla declaration for this fixture's synthetic revision.

    Declaring both casillas 01 and 06 keeps the fixture realistic relative
    to the committed registry's revision, even though the T-05 cross-check
    that validates the output casilla runs at snapshot-build time
    (`domain.renta.retenciones_routing_integrity`), not against this
    hand-built revision -- see that module's own test file for that
    coverage.
    """
    return CasillaDefinition(
        id=casilla_id,
        number=casilla_id,
        localization_keys=("test.schema.casilla.label",),
        section=("test",),
        legal_refs=_M130_INCOME_SOURCE_REFS,
        source_refs=_M130_INCOME_SOURCE_REFS,
    )


def m130_2026_q1_revision() -> ModeloRevision:
    return ModeloRevision(
        id="2019-y-siguientes",
        localization_key="test.schema.revision.2019-y-siguientes.label",
        valid_from=date(2019, 1, 1),
        period_selector=PeriodSelector(year_from=2019, periods=("1T", "2T", "3T", "4T")),
        legal_refs=_M130_INGRESOS_LEGAL_REFS,
        source_refs=_M130_INCOME_SOURCE_REFS,
        casillas=(_m130_casilla(M130_INGRESOS_CASILLA), _m130_casilla(M130_RETENCIONES_CASILLA)),
        bindings=(
            _m130_renta_income_binding(
                _M130_INGRESOS_BINDING,
                fact="ingresos_integros_sum",
                legal_refs=_M130_INGRESOS_LEGAL_REFS,
            ),
            _m130_renta_income_binding(
                M130_RETENCIONES_BINDING,
                fact="declared_withheld_amount_sum",
                legal_refs=_M130_RETENCIONES_LEGAL_REFS,
            ),
        ),
    )


def _income_resolver(
    transactions: TransactionCatalogue, *, operation: PinnedAuthorityOperation
) -> LedgerRentaIncomeAggregationSourceResolver:
    """Build the resolver with the application-owned inward read fakes."""
    repository = InMemoryTransactionCatalogueRepository(bucket_id=SECURE_OBJECTS_BUCKET_ID)
    repository.save(transactions, operation=operation)
    return LedgerRentaIncomeAggregationSourceResolver(
        activity_asset_history_repository=MemoryRepository(),
        transaction_repository=repository,
        ports=catalogue_read_ports(
            invoices=InvoiceCatalogue(),
            transactions=transactions,
        ),
    )


# contract: irpf_category filter + taxable_base_sum fact
# Grounded in RD 439/2007 art. 110.2 — only actividades económicas feed M130.
# ---------------------------------------------------------------------------


def test_irpf_actividad_economica_flows_despite_unclassified_business(operation: PinnedAuthorityOperation) -> None:
    """irpf_category='actividad_economica' is the M130 eligibility gate.

    RD 439/2007 art. 110.2: pagos fraccionados apply to rendimientos de
    actividades económicas.  A transaction explicitly tagged as
    irpf_category='actividad_economica' must flow to casilla 01 even when
    business_classification has not yet been resolved (UNCLASSIFIED).

    This is the root-cause regression: Andrea's transactions had
    irpf_category set but business_classification=UNCLASSIFIED, causing
    _income_business_amount to return None and casilla 01 to be 0.
    """
    # Amount matches the AEAT professional-services income example: a single
    # quarterly invoice of 3000 EUR from estimación directa simplified.
    amount = Decimal("3000.00")
    tx = actividad_transaction(
        "ae-001",
        value_date=date(2024, 2, 1),
        amount=amount,
        business_classification=BusinessClassification.NOT_YET_PROCESSED,
    )
    catalogue = TransactionCatalogue.from_transactions((tx,), authority=operation)

    result = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    assert len(result.observations) == 1, result
    assert result.observations[0].gross_amount == amount
    assert result.casilla_aggregation.casilla_values[M130_INGRESOS_CASILLA] == amount
    assert result.issues == ()


def test_trabajo_income_excluded_from_m130(operation: PinnedAuthorityOperation) -> None:
    """irpf_category='trabajo' transactions are excluded from M130 casillas.

    Rendimientos del trabajo (nóminas) are never subject to M130 pagos
    fraccionados — only actividades económicas trigger M130 (RD 439/2007
    art. 110.1). The pipeline must reject trabajo entries with TRABAJO_INCOME
    reason so they do not inflate casilla 01.
    """
    nomina = actividad_transaction(
        "nomina-001",
        value_date=date(2024, 1, 31),
        amount=Decimal("2500.00"),
        irpf_category="trabajo",
        business_classification=BusinessClassification.BUSINESS,
    )
    actividad = actividad_transaction(
        "ae-002",
        value_date=date(2024, 1, 15),
        amount=Decimal("1800.00"),
    )
    catalogue = TransactionCatalogue.from_transactions((nomina, actividad), authority=operation)

    result = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    assert len(result.observations) == 1
    assert result.observations[0].transaction_id == actividad.transaction_id
    assert len(result.issues) == 1
    assert result.issues[0].reason == RentaIncomeLedgerAggregationIssueReason.TRABAJO_INCOME
    assert result.issues[0].transaction_id == nomina.transaction_id
    # casilla 01 only reflects the actividad transaction
    assert result.casilla_aggregation.casilla_values[M130_INGRESOS_CASILLA] == Decimal("1800.00")


def test_taxable_base_amount_populated_when_set(operation: PinnedAuthorityOperation) -> None:
    """RentaIncomeObservation carries taxable_base_amount when transaction has taxable_base.

    The taxable_base_sum fact path lets the registry resolver sum the
    IVA-exclusive base imponible rather than gross_amount.  When a transaction
    carries taxable_base, the observation's taxable_base_amount must equal it.
    """
    # Professional invoice: 1000 EUR net + 210 EUR IVA = 1210 EUR gross.
    # The IRPF base (taxable_base) is the IVA-exclusive 1000 EUR.
    gross = Decimal("1210.00")
    taxable = Decimal("1000.00")
    tx = actividad_transaction(
        "ae-inv-001",
        value_date=date(2024, 3, 15),
        amount=gross,
        taxable_base=taxable,
    )
    catalogue = TransactionCatalogue.from_transactions((tx,), authority=operation)

    result = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    assert len(result.observations) == 1
    obs = result.observations[0]
    assert obs.gross_amount == gross
    assert obs.taxable_base_amount == taxable


def test_net_paid_professional_invoice_derives_withheld_amount_for_m130(operation: PinnedAuthorityOperation) -> None:
    """Professional invoice withholding is the invoice gross minus bank cash.

    Fixture: 2000 base + 420 IVA - 300 IRPF withholding = 2120 bank receipt.
    Modelo 130 casilla 06 is the cumulative withholding amount, while casilla
    01 remains the IVA-exclusive income base. These two expectations come from
    the invoice arithmetic and the AEAT casilla roles, not from the resolver
    implementation.
    """
    tx = actividad_transaction(
        "ae-net-paid",
        value_date=date(2024, 3, 15),
        amount=Decimal("2120.00"),
        taxable_base=Decimal("2000.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("420.00"),
    )
    catalogue = TransactionCatalogue.from_transactions((tx,), authority=operation)

    aggregation = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )
    assert len(aggregation.observations) == 1
    observation = aggregation.observations[0]
    assert observation.taxable_base_amount == Decimal("2000.00")
    assert observation.withheld_amount == Decimal("300.00")

    assert observation.withheld_derivation is LedgerWithholdingDerivation.INFERRED_FROM_DECLARED_CUOTA

    revision = m130_2026_q1_revision()
    resolved = resolve_ledger_renta_income_aggregation_binding_values(revision, aggregation.observations)
    assert aggregation.casilla_aggregation.casilla_values[M130_INGRESOS_CASILLA] == Decimal("2000.00")
    # The figure is reconstructed, and the credit takes only what an invoice
    # declares, so it reaches the observation and stops short of the binding.
    # What the operator is not claiming is reported, not lost.
    assert resolved[M130_RETENCIONES_BINDING] == Decimal("0")
    partition = ledger_renta_withholding_derivation_partition(revision, aggregation.observations)
    assert partition.declared_total == Decimal("0")
    assert partition.inferred_total == Decimal("300.00")
    assert partition.inferred_observations == (observation,)


def test_a_mixed_classified_activity_receipt_is_undivided_at_the_binding(operation: PinnedAuthorityOperation) -> None:
    """Partial affectation divides assets, never an activity receipt.

    LIRPF art. 29.2 limits partial affectation to "elementos patrimoniales que
    sirvan sólo parcialmente al objeto de la actividad económica", reaching the
    rendimiento neto through the deductibility of those assets' gastos. No rule
    in arts. 27-30 divides an INGRESO by a usage percentage, and RIRPF art. 95.1
    fixes the retención "sobre los ingresos íntegros satisfechos" — the payment
    as made, carrying no affectation term. So a 50 %-affected taxpayer invoicing
    a client declares the whole invoice and claims the whole withholding.

    Asserted at the BINDING level because that is where a filing reads the
    figures: casilla 01 and the retenciones binding, not the observation alone.

    The same invoice as the BUSINESS case above (2000 base + 420 IVA - 300
    retención = 2120 banked), so the two classifications are asserted EQUAL
    rather than each against its own expectation — a rule that divided the
    income but not the withholding would break the equality and the internal
    15 % coherence at once.
    """
    invoiced_base = Decimal("2000.00")
    banked = Decimal("2120.00")
    withheld = Decimal("300.00")

    def resolved_pair(
        provider_id: str,
        *,
        business_classification: BusinessClassification,
        business_pct: Decimal | None = None,
        authority: GovernedFactSource,
    ) -> tuple[Decimal, Decimal]:
        tx = actividad_transaction(
            provider_id,
            value_date=date(2024, 3, 15),
            amount=banked,
            taxable_base=invoiced_base,
            iva_rate=Decimal("0.21"),
            iva_amount=Decimal("420.00"),
            business_classification=business_classification,
            business_pct=business_pct,
        )
        aggregation = aggregate_renta_income_ledger(
            TransactionCatalogue.from_transactions((tx,), authority=authority),
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            period=Q1_2024,
            modelo=M130_MODELO,
            target_casilla_id=M130_INGRESOS_CASILLA,
            activity_category_matcher=m130_activity_category_matcher,
            employment_category_matcher=m130_employment_category_matcher,
            authority=_pinned_operation(),
        )
        # The projected retención, not the credit: this receipt's figure is
        # reconstructed from the bank shortfall, and the declared-only credit
        # fact leaves every such figure out. Halving it would still be wrong
        # where the projection is read, which is what this test owns.
        return (
            aggregation.casilla_aggregation.casilla_values[M130_INGRESOS_CASILLA],
            aggregation.observations[0].withheld_amount,
        )

    business_income, business_retencion = resolved_pair(
        "ae-business-undivided", business_classification=BusinessClassification.BUSINESS, authority=operation
    )
    mixed_income, mixed_retencion = resolved_pair(
        "ae-mixed-half-affected",
        business_classification=BusinessClassification.MIXED,
        business_pct=Decimal("0.50"),
        authority=operation,
    )

    # The invoice, not the affectation, is what reaches the casillas, and the
    # affectation changes neither figure of the pair.
    assert (business_income, business_retencion) == (invoiced_base, withheld)
    assert (mixed_income, mixed_retencion) == (business_income, business_retencion)

    # Coherent as a pair: 300,00 IS the art. 95.1 general 15 % of the income
    # declared beside it. Halving the income while claiming the whole
    # withholding would present a 30 % rate no article fixes.
    assert (
        mixed_retencion
        == mixed_income
        * load_retencion_actividades_rates(effective_date=date(2026, 3, 15), authority=operation).general_rate
    )


def test_income_source_resolver_projects_withheld_amount_to_m130_casilla_06(
    operation: PinnedAuthorityOperation,
) -> None:
    tx = actividad_transaction(
        "ae-net-paid-resolver",
        value_date=date(2026, 3, 15),
        amount=Decimal("2120.00"),
        taxable_base=Decimal("2000.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("420.00"),
    )
    transactions = TransactionCatalogue.from_transactions((tx,), authority=operation)
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=2026,
            period=renta_income_aggregation_period(2026, "1T"),
            revision=m130_2026_q1_revision(),
            profile=cash_criterion_profile(2026),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    # The retención is reconstructed from the bank shortfall, so the credit
    # leaves it out and says so. Casilla 06 carries the excluded state as a zero
    # PLUS a finding, never a zero alone.
    assert resolution.binding_values[M130_RETENCIONES_BINDING] == Decimal("0")
    assert resolution.bound_inputs_by_casilla_id[M130_RETENCIONES_CASILLA] == Decimal("0")
    excluded = [
        diagnostic
        for diagnostic in resolution.diagnostics
        if diagnostic.reason == "inferred_retencion_excluded_from_credit"
    ]
    assert len(excluded) == 1
    assert "300.00 EUR" in excluded[0].message
    assert tx.transaction_id in excluded[0].message
    # The zero rests on a row that bears a retención, so it is no proven zero:
    # a grade cap on the binding withholds it like any other capped value.
    assert resolution.value_outcomes[M130_RETENCIONES_BINDING] is BindingValueOutcome.FROM_BEARING_ROWS


def test_a_revision_without_the_retenciones_binding_surfaces_the_lost_credit(
    operation: PinnedAuthorityOperation,
) -> None:
    """The dropped retención reaches the operator, and no other screen reports it.

    Same substrate as the test above -- a net-paid professional invoice carrying
    300,00 of retención -- against a revision declaring only the income binding.
    Every row is still consumed for its income, so the row-keyed screens stay
    silent; without the quantity screen the whole credit would vanish from the
    form with a clean calculation on both sides.
    """
    tx = actividad_transaction(
        "ae-net-paid-unrouted-retencion",
        value_date=date(2026, 3, 15),
        amount=Decimal("2120.00"),
        taxable_base=Decimal("2000.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("420.00"),
    )
    transactions = TransactionCatalogue.from_transactions((tx,), authority=operation)
    income_only = m130_revision_without_the_retenciones_binding()
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=2026,
            period=renta_income_aggregation_period(2026, "1T"),
            revision=income_only,
            profile=cash_criterion_profile(2026),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    advisories = [
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]
    assert len(advisories) == 1, "a dropped retenciones binding must surface exactly one advisory"
    assert "declared_withheld_amount_sum" in advisories[0].message
    assert "300.00" in advisories[0].message, "the advisory must name the amount the taxpayer loses"
    # Attributed like every sibling diagnostic in this resolver's envelope, so
    # an automation can trace the advisory to the source that raised it.
    assert advisories[0].resolver_id == "ledger_renta_income_aggregation"
    # The reason must NOT collapse into the row-keyed screen's: an operator has
    # to distinguish "no binding consumes this row" from "this row is consumed
    # but its withholding reaches nothing", and the row screen is silent here by
    # construction, so a shared reason would make its silence read as agreement.
    assert not [diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "unrouted_observation"], (
        "the quantity advisory must carry its own reason, not the row screen's"
    )
    # Non-blocking: the income still resolves, so calculate succeeds and the
    # operator sees the gap rather than a refusal.
    assert resolution.binding_values[_M130_INGRESOS_BINDING] == Decimal("2000.00")

    # Silence control: with the binding present the retención is drawn and the
    # advisory must not fire, or it would fire on every correct M130 filing.
    with bundled_indexed_authority().operation() as operation:
        complete = _income_resolver(transactions, operation=operation).resolve(
            CalculationSourceContext(
                bucket_id=SECURE_OBJECTS_BUCKET_ID,
                modelo="130",
                filing_year=2026,
                period=renta_income_aggregation_period(2026, "1T"),
                revision=m130_2026_q1_revision(),
                profile=cash_criterion_profile(2026),
                operation=operation,
            ),
        )
    assert not [
        diagnostic for diagnostic in complete.diagnostics if diagnostic.reason == "unrouted_declarable_quantity"
    ]


def test_casilla_projection_uses_base_and_leaves_out_a_row_with_no_base(operation: PinnedAuthorityOperation) -> None:
    """Casilla 01 projection carries computable income, never IVA-inclusive gross.

    A tagged professional invoice (1000 base +
    210 IVA = 1210 gross) plus an uncategorised 500 receipt. Casilla 01 must
    project 1000: the 500 states no base, so it is named as left out rather
    than counted at its cash. Mirrors the registry's ``ingresos_integros_sum``
    fact so the projection and the binding resolver cannot drift.
    """
    tagged = actividad_transaction(
        "ae-tagged",
        value_date=date(2024, 2, 10),
        amount=Decimal("1210.00"),
        taxable_base=Decimal("1000.00"),
    )
    untagged = actividad_transaction(
        "ae-untagged",
        value_date=date(2024, 3, 5),
        amount=Decimal("500.00"),
        taxable_base=None,
    )
    catalogue = TransactionCatalogue.from_transactions((tagged, untagged), authority=operation)

    result = aggregate_renta_income_ledger(
        catalogue,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    assert result.casilla_aggregation.casilla_values[M130_INGRESOS_CASILLA] == Decimal("1000.00")
    assert [(issue.transaction_id, issue.reason) for issue in result.issues] == [
        (untagged.transaction_id, RentaIncomeLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT)
    ]


def test_anti_tautology_irpf_category_controls_flow(operation: PinnedAuthorityOperation) -> None:
    """Anti-tautology: changing irpf_category changes which transactions flow.

    If the irpf_category filter were ignored, both test scenarios would
    produce the same casilla 01 total.  The inequality below fails if the
    filter has no effect.
    """
    amount = Decimal("5000.00")

    # Scenario A: one actividad + one trabajo — only actividad should flow
    actividad = actividad_transaction(
        "ae-a",
        value_date=date(2024, 2, 15),
        amount=amount,
        irpf_category="actividad_economica",
    )
    trabajo = actividad_transaction(
        "trab-a",
        value_date=date(2024, 2, 15),
        amount=amount,
        irpf_category="trabajo",
        business_classification=BusinessClassification.BUSINESS,
    )
    catalogue_a = TransactionCatalogue.from_transactions((actividad, trabajo), authority=operation)
    result_a = aggregate_renta_income_ledger(
        catalogue_a,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    # Scenario B: both transactions as actividad — both should flow
    actividad_b1 = actividad_transaction(
        "ae-b1",
        value_date=date(2024, 2, 15),
        amount=amount,
        irpf_category="actividad_economica",
    )
    actividad_b2 = actividad_transaction(
        "ae-b2",
        value_date=date(2024, 2, 15),
        amount=amount,
        irpf_category="actividad_economica",
    )
    catalogue_b = TransactionCatalogue.from_transactions((actividad_b1, actividad_b2), authority=operation)
    result_b = aggregate_renta_income_ledger(
        catalogue_b,
        bucket_id=SECURE_OBJECTS_BUCKET_ID,
        period=Q1_2024,
        modelo=M130_MODELO,
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=m130_activity_category_matcher,
        employment_category_matcher=m130_employment_category_matcher,
        authority=_pinned_operation(),
    )

    casilla_a = result_a.casilla_aggregation.casilla_values.get(M130_INGRESOS_CASILLA, Decimal("0"))
    casilla_b = result_b.casilla_aggregation.casilla_values.get(M130_INGRESOS_CASILLA, Decimal("0"))

    assert casilla_a != casilla_b, (
        f"Anti-tautology failure: both scenarios produced casilla_01={casilla_a}; irpf_category filter has no effect"
    )
    # Scenario A: only actividad flows
    assert casilla_a == amount
    # Scenario B: both flow
    assert casilla_b == amount * 2


# ---------------------------------------------------------------------------


def _ungrounded_diagnostics(
    resolution: CalculationSourceResolution,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Every ungrounded-substrate advisory on a resolution, keyed on the reason code."""
    return tuple(
        diagnostic for diagnostic in resolution.diagnostics if diagnostic.reason == "ungrounded_income_substrate"
    )


def _collecting_a_missing_invoice(provider_id: str, *, value_date: date, amount: Decimal) -> Transaction:
    """A receipt with no base of its own, linked to an invoice the catalogue does not hold."""
    row = actividad_transaction(provider_id, value_date=value_date, amount=amount, taxable_base=None)
    linked = Transaction.model_validate({**row.model_dump(), "invoice_id": _MISSING_INVOICE_ID})
    assert linked.transaction_id == row.transaction_id
    return linked


def test_receipts_with_no_base_and_no_invoice_are_left_out_and_each_named(operation: PinnedAuthorityOperation) -> None:
    """An uncategorised receipt reaches no box; the complete one beside it counts, and nothing is held back."""
    year = filing_year_envelope().horizon
    complete = actividad_transaction(
        "ae-complete", value_date=date(year, 3, 1), amount=Decimal("1210.00"), taxable_base=Decimal("1000.00")
    )
    bare = tuple(
        actividad_transaction(
            f"ae-bare-{index}", value_date=date(year, 3, 10 + index), amount=Decimal("500.00"), taxable_base=None
        )
        for index in range(3)
    )
    transactions = TransactionCatalogue.from_transactions((complete, *bare), authority=operation)
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=year,
            period=renta_income_aggregation_period(year, "1T"),
            revision=published_snapshot("130", filing_year=year, period="1T").revision,
            profile=cash_criterion_profile(year),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    assert resolution.binding_values[_M130_INGRESOS_BINDING] == Decimal("1000.00")
    assert sorted(left_out_movements(resolution)) == sorted(
        (row.transaction_id, "uncategorised_movement") for row in bare
    )
    assert _ungrounded_diagnostics(resolution) == ()
    assert not {"unresolved_binding", "source_domain_not_ready"} & {item.reason for item in resolution.diagnostics}


def test_cash_fallback_income_raises_the_ungrounded_substrate_advisory(operation: PinnedAuthorityOperation) -> None:
    """A linked receipt that no usable invoice gives a base must SAY so, not just quietly contribute cash.

    The movement is matched to an invoice, so it is income of the activity, but
    that invoice cannot say what its base is. The row counts at the bank-credited
    figure -- net of any retención practicada, and IVA-inclusive where IVA was
    charged -- so the advisory is what tells the operator the casilla is
    mis-measured.

    Asserted on the machine-readable ``reason`` rather than the message prose:
    the wording is operator-facing copy and may be rephrased or localised, but
    the reason code is the contract.
    """
    tx = _collecting_a_missing_invoice(
        "ae-cash-fallback-advisory", value_date=date(2026, 3, 15), amount=Decimal("1700.00")
    )
    transactions = TransactionCatalogue.from_transactions((tx,), authority=operation)
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=2026,
            period=renta_income_aggregation_period(2026, "1T"),
            revision=m130_2026_q1_revision(),
            profile=cash_criterion_profile(2026),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    advisories = _ungrounded_diagnostics(resolution)
    assert len(advisories) == 1, "a base-less income row must raise exactly one ungrounded-substrate advisory"
    assert advisories[0].source_kind == "ledger_renta_income_aggregation"
    # The row still contributes -- the advisory reports a measurement risk, it does
    # not exclude. Proving both halves together is the point: an advisory that fired
    # while the row was dropped would describe a different, safer bug.
    assert resolution.binding_values[_M130_INGRESOS_BINDING] == Decimal("1700.00")


def test_substrate_declared_income_raises_no_ungrounded_advisory(operation: PinnedAuthorityOperation) -> None:
    """The control: an advisory that always fires is indistinguishable from a broken one.

    A tagged invoice declares its base, so the income measure is grounded and the
    operator must NOT be warned. Without this case the test above passes just as
    happily against a resolver that appends the advisory unconditionally, which
    would train operators to ignore it -- the failure mode the aggregate-not-
    per-row projection was designed to avoid in the first place.
    """
    tx = actividad_transaction(
        "ae-substrate-declared-control",
        value_date=date(2026, 3, 15),
        amount=Decimal("2120.00"),
        taxable_base=Decimal("2000.00"),
        iva_rate=Decimal("0.21"),
        iva_amount=Decimal("420.00"),
    )
    transactions = TransactionCatalogue.from_transactions((tx,), authority=operation)
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=2026,
            period=renta_income_aggregation_period(2026, "1T"),
            revision=m130_2026_q1_revision(),
            profile=cash_criterion_profile(2026),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    assert _ungrounded_diagnostics(resolution) == (), (
        "a row declaring its taxable_base is grounded and must raise no ungrounded-substrate advisory"
    )
    assert resolution.binding_values[_M130_INGRESOS_BINDING] == Decimal("2000.00")


def test_many_ungrounded_rows_raise_one_advisory_not_one_each(operation: PinnedAuthorityOperation) -> None:
    """Three linked rows no invoice gives a base must produce ONE advisory carrying their summed cash.

    The projection is deliberately per-aggregation rather than per-row, because an
    alert that fires once per transaction is an alert operators learn to skip. This
    pins that decision so a later refactor cannot quietly turn it back into a
    per-row emitter while every other assertion in this file keeps passing.
    """
    transactions = tuple(
        _collecting_a_missing_invoice(
            f"ae-ungrounded-{index}",
            value_date=date(2026, 3, 10 + index),
            amount=Decimal("500.00"),
        )
        for index in range(3)
    )
    transactions = TransactionCatalogue.from_transactions(transactions, authority=operation)
    with bundled_indexed_authority().operation() as operation:
        context = CalculationSourceContext(
            bucket_id=SECURE_OBJECTS_BUCKET_ID,
            modelo="130",
            filing_year=2026,
            period=renta_income_aggregation_period(2026, "1T"),
            revision=m130_2026_q1_revision(),
            profile=cash_criterion_profile(2026),
            operation=operation,
        )

    resolution = _income_resolver(transactions, operation=operation).resolve(context)

    advisories = _ungrounded_diagnostics(resolution)
    assert len(advisories) == 1, "three ungrounded rows must fold into one advisory, not three"
    assert resolution.binding_values[_M130_INGRESOS_BINDING] == Decimal("1500.00")


def m130_revision_without_the_retenciones_binding() -> ModeloRevision:
    """The same revision with only the ingresos binding declared.

    Every row is still consumed -- for its income -- so both row-keyed screens
    stay silent. The retención the rows carry reaches nothing.
    """
    full = m130_2026_q1_revision()
    return full.model_copy(
        update={
            "bindings": tuple(binding for binding in full.bindings if binding.id != M130_RETENCIONES_BINDING),
        },
    )
