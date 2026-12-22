"""A linked sales invoice supplies the income row's base, cuota and retención.

``link_invoice`` attaches a foreign key and carries no fiscal content, so before
this evidence path a matched, reciprocal sales invoice still left casilla 01 on
the bank credit: 1060 instead of the 1000 base, with the 150 retención credit
lost. The operator had done everything the product asks.

Derive-on-read, mirroring the expense pipeline: nothing is copied at link time,
so a corrected invoice is reflected on the next aggregation and no stale figure
can outlive it, and a link whose amounts do not correspond is refused rather
than applied.

The figures are invoice arithmetic -- 1000 base, 210 cuota at 21 %, 150
retención at 15 %, so 1060 reaches the bank -- not the output of any registry
formula under test.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.calculations.registry.governed_fact_scope import GovernedFactSource
from cadrumo.domain.invoices.tests.catalogue_support import build_invoice_catalogue

from ....core.aggregation import LedgerIncomeGrounding, LedgerWithholdingDerivation
from ....core.casilla_id import validated_casilla_id
from ....core.period import Period
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.enums import InvoiceClass, IvaRate, PaymentStatus, iva_rate_percentage
from ....domain.invoices.models import Invoice, InvoiceLine
from ....domain.iva.schema import InvoiceKind, IvaCategory
from ....domain.transactions.enums import BusinessClassification, TransactionDirection, TransactionLifecycleState
from ....domain.transactions.models import Transaction, TransactionCatalogue
from ....domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ....domain.transactions.retencion_facts import statutory_activity_retencion_rates
from ....domain.transactions.service import link_invoice
from ..named_movement import NamedMovement
from ..renta_income_evidence import (
    SalesInvoiceEvidenceRefusal,
    income_withheld_amount,
    sales_invoice_evidence_payload,
)
from ..renta_income_ledger import aggregate_renta_income_ledger, aggregate_renta_m100_income_ledger
from ..renta_income_models import RentaIncomeLedgerAggregationIssueReason
from ..retencion_rate_advisory import (
    conforms_to_fixed_rate,
    inferred_actividad_retencion_rate_advisory_observations,
)
from .renta_income_aggregation_support import (
    m130_activity_category_matcher,
    m130_employment_category_matcher,
)


def _pinned_operation() -> PinnedAuthorityOperation:
    """The leased authority operation this test runs under."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation)
    return scoped


_YEAR = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_OTHER_BUCKET = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_QUARTER = Period.from_year_and_code(_YEAR, "1T")
_ANNUAL = Period.from_year_and_code(_YEAR, "0A")
M130_INGRESOS_CASILLA = validated_casilla_id("01")
_M100_ACTIVIDAD_INGRESOS_CASILLA = validated_casilla_id("0171")
_is_activity_income = m130_activity_category_matcher
_is_employment_income = m130_employment_category_matcher
_DEFAULT_IVA_CATEGORY = IvaCategory("domestic_general")


def _transaction(*, cash: str, provider_id: str = "cobro-1") -> Transaction:
    raw = RawTransaction(
        provider_transaction_id=provider_id,
        booked_date=date(_YEAR, 3, 15),
        value_date=date(_YEAR, 3, 15),
        amount=Decimal(cash),
        currency="EUR",
        counterparty="Cliente SL",
        description="cobro factura",
        provenance=RawProvenance(
            source_path=Path(__file__),
            source_sha256="d" * 64,
            source_row_index=1,
            source_format=SourceFormat.CSV,
            ingested_at=datetime(_YEAR, 4, 6, 12, 0, tzinfo=UTC),
            provider_name="CSV provider",
        ),
        raw_fields={},
    )
    return Transaction.model_validate(
        {
            "raw": raw,
            "direction": TransactionDirection.INCOMING,
            "group_label": None,
            "source_jurisdiction": "ES",
            "business_classification": BusinessClassification.BUSINESS,
            "irpf_category": "actividad_economica",
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "classified_at": datetime(_YEAR, 4, 6, 13, 0, tzinfo=UTC),
            "classified_by": "manual",
        },
    )


def _invoice(
    *,
    linked_transaction_ids: tuple[str, ...],
    kind: InvoiceKind = InvoiceKind.ISSUED,
    bucket_id: str = _BUCKET,
    retention_amount: str | None = "150.00",
    retention_rate: str = "0.15",
    number: str = "F-2024-001",
    iva_category: IvaCategory | None = _DEFAULT_IVA_CATEGORY,
    authority: GovernedFactSource,
) -> Invoice:
    rate = iva_rate_percentage(IvaRate.from_registry("RATE_21"), date(_YEAR, 1, 1), authority=authority)
    assert rate is not None
    line = InvoiceLine(
        description="Servicios profesionales",
        quantity=Decimal("1"),
        unit_price=Decimal("1000.00"),
        subtotal=Decimal("1000.00"),
        iva_rate=IvaRate.from_registry("RATE_21"),
        iva_amount=Decimal("1000.00") * rate,
    )
    return Invoice.model_validate(
        {
            "invoice_class": InvoiceClass.from_registry("ORDINARIA"),
            "kind": kind,
            "invoice_number": number,
            "issued_at": date(_YEAR, 3, 15),
            "counterparty_name": "Cliente SL",
            "counterparty_tax_id": "B00015016",
            "counterparty_country": "ES",
            "bucket_id": bucket_id,
            "base_total": Decimal("1000.00"),
            "iva_total": line.iva_amount,
            "grand_total": Decimal("1000.00") + line.iva_amount,
            "currency": "EUR",
            "lines": (line,),
            "payment_status": PaymentStatus.PAID,
            "iva_category": iva_category,
            "retention_rate": None if retention_amount is None else Decimal(retention_rate),
            "retention_amount": None if retention_amount is None else Decimal(retention_amount),
            "linked_transaction_ids": linked_transaction_ids,
        },
    )


def _linked(
    *,
    cash: str = "1060.00",
    retention_rate: str = "0.15",
    authority: GovernedFactSource,
    **invoice_kwargs: Any,
) -> tuple[TransactionCatalogue, InvoiceCatalogue]:
    transaction = _transaction(cash=cash)
    invoice = _invoice(
        linked_transaction_ids=(transaction.transaction_id,),
        retention_rate=retention_rate,
        **invoice_kwargs,  # type: ignore[arg-type]
        authority=authority,
    )
    catalogue = link_invoice(
        TransactionCatalogue.from_transactions((transaction,), authority=authority),
        transaction.transaction_id,
        invoice.invoice_id,
    )
    return catalogue, build_invoice_catalogue((invoice,))


def test_a_linked_sales_invoice_puts_casilla_01_on_the_base_not_the_cash(operation: GovernedFactSource) -> None:
    """The defect this path closes: 1060 credited, 1000 declared."""
    transactions, invoices = _linked(authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.issues == ()
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")
    observation = aggregation.observations[0]
    assert observation.taxable_base_amount == Decimal("1000.00")
    assert observation.grounding is LedgerIncomeGrounding.SUBSTRATE_DECLARED


def test_the_declared_retencion_is_preferred_over_the_inference(operation: GovernedFactSource) -> None:
    """A figure the invoice states beats one reconstructed from the bank credit."""
    transactions, invoices = _linked(authority=operation)

    observation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    ).observations[0]

    assert observation.withheld_amount == Decimal("150.00")
    transaction = next(iter(transactions.values()))
    evidence, refusal = sales_invoice_evidence_payload(
        invoices=invoices,
        bucket_id=_BUCKET,
        transaction=transaction,
        authority=operation,
    )
    assert refusal is None
    assert income_withheld_amount(transaction, evidence=evidence, authority=operation).derivation is (
        LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE
    )


def test_a_declared_retencion_is_never_screened_by_the_rate_advisory(operation: GovernedFactSource) -> None:
    """The advisory discloses INFERENCES; it does not second-guess a document.

    The exclusion is implemented -- ``DECLARED_ON_LINKED_INVOICE`` is absent from
    the advisory's inferred-marker set -- and asserted in prose there, but no gate
    held it, so a marker-set edit could have widened the screen onto declared
    figures silently.

    123,45 on a 1.000,00 base is 12,345 %, which matches no RIRPF art. 95 rate.
    An inferred figure of that shape fires the advisory; this one must not, purely
    because the invoice STATES it. That is why the amount is deliberately
    non-conforming: a conforming figure would pass for the wrong reason and prove
    nothing about the exclusion.
    """
    transactions, invoices = _linked(
        cash="1086.55",
        retention_amount="123.45",
        retention_rate="0.12345",
        authority=operation,
    )

    observations = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    ).observations

    assert observations[0].withheld_amount == Decimal("123.45")
    transaction = next(iter(transactions.values()))
    evidence, refusal = sales_invoice_evidence_payload(
        invoices=invoices,
        bucket_id=_BUCKET,
        transaction=transaction,
        authority=operation,
    )
    assert refusal is None
    assert income_withheld_amount(transaction, evidence=evidence, authority=operation).derivation is (
        LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE
    )
    assert observations[0].taxable_base_amount == Decimal("1000.00")
    assert not any(
        conforms_to_fixed_rate(Decimal("1000.00"), observations[0].withheld_amount, rate)
        for rate in statutory_activity_retencion_rates(effective_date=_QUARTER.end_date, authority=operation)
    ), "the figure must match no statutory rate, or the silence below proves nothing"

    assert inferred_actividad_retencion_rate_advisory_observations(observations, authority=operation) == ()


def test_the_annual_m100_path_grounds_identically_to_the_quarterly_one(operation: GovernedFactSource) -> None:
    """Both entry points must ground the same row the same way.

    The single production call site chooses between them by modelo, so a row
    grounded on one path and not the other would declare different income on
    the annual return than the quarterly payments it reconciles against.
    """
    transactions, invoices = _linked(authority=operation)

    quarterly = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )
    annual = aggregate_renta_m100_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_ANNUAL,
        modelo="100",
        target_casilla_id=_M100_ACTIVIDAD_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert quarterly.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")
    assert annual.casilla_aggregation.casilla_values["0171"] == Decimal("1000.00")
    assert quarterly.observations[0].withheld_amount == annual.observations[0].withheld_amount
    assert quarterly.observations[0].grounding is annual.observations[0].grounding


def test_an_unlinked_row_with_no_base_is_left_out_and_named(operation: PinnedAuthorityOperation) -> None:
    """The common case -- a bank credit with no invoice -- never counts at its cash."""
    transaction = _transaction(cash="1060.00")
    transactions = TransactionCatalogue.from_transactions((transaction,), authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        InvoiceCatalogue(),
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=_pinned_operation(),
    )

    assert aggregation.observations == ()
    assert "01" not in aggregation.casilla_aggregation.casilla_values
    (issue,) = aggregation.issues
    assert issue.transaction_id == transaction.transaction_id
    assert issue.reason is RentaIncomeLedgerAggregationIssueReason.UNCATEGORISED_MOVEMENT
    assert issue.movement == NamedMovement(
        on=date(_YEAR, 3, 15), description="cobro factura", amount=Decimal("1060.00"), currency="EUR"
    )


def test_a_credit_matching_the_gross_rather_than_the_net_is_refused(operation: GovernedFactSource) -> None:
    """The guard that must NOT be copied from the expense side.

    An expense pays the whole contraprestación, so that pipeline asserts the
    cash equals ``grand_total``. A sales invoice under retención is paid net, so
    a credit of the full 1210 does not describe this payment and the link is
    refused rather than applied.
    """
    transactions, invoices = _linked(cash="1210.00", authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.observations[0].sales_invoice_refusal is SalesInvoiceEvidenceRefusal.AMOUNT_MISMATCH
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1210.00")


def test_an_invoice_without_retencion_is_matched_on_its_gross(operation: GovernedFactSource) -> None:
    """With no retención declared, net and gross coincide and the row grounds."""
    transactions, invoices = _linked(cash="1210.00", retention_amount=None, authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.issues == ()
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")
    assert aggregation.observations[0].withheld_amount == Decimal("0")


def test_a_received_invoice_is_refused_as_income_evidence(operation: GovernedFactSource) -> None:
    """A purchase invoice is not this taxpayer's income, whatever it is linked to."""
    transactions, invoices = _linked(kind=InvoiceKind.RECEIVED, authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.observations[0].sales_invoice_refusal is SalesInvoiceEvidenceRefusal.UNSUPPORTED_KIND
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1060.00")


def test_an_invoice_from_another_bucket_is_refused(operation: GovernedFactSource) -> None:
    """Evidence must belong to the bucket whose return is being built."""
    transactions, invoices = _linked(bucket_id=_OTHER_BUCKET, authority=operation)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        invoices,
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.observations[0].sales_invoice_refusal is SalesInvoiceEvidenceRefusal.BUCKET_MISMATCH
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1060.00")


def test_a_link_held_on_the_movement_alone_still_pairs_the_receipt(operation: GovernedFactSource) -> None:
    """A link is one fact on two records, read from either side.

    The movement names its invoice while the invoice does not yet list the
    movement back, as a record written before both sides were kept together.
    The receipt is still that invoice's payment, so its stated base grounds
    casilla 01: hand-derived, 1000.00 rather than the 1060.00 cash.
    """
    transaction = _transaction(cash="1060.00")
    invoice = _invoice(linked_transaction_ids=(), authority=operation)
    transactions = link_invoice(
        TransactionCatalogue.from_transactions((transaction,), authority=operation),
        transaction.transaction_id,
        invoice.invoice_id,
    )

    aggregation = aggregate_renta_income_ledger(
        transactions,
        build_invoice_catalogue((invoice,)),
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.observations[0].sales_invoice_refusal is None
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")


def test_an_invoice_spanning_several_transactions_is_refused(operation: GovernedFactSource) -> None:
    """A part-paid invoice cannot attribute its whole base to one credit."""
    transaction = _transaction(cash="1060.00")
    invoice = _invoice(linked_transaction_ids=(transaction.transaction_id, "e" * 64), authority=operation)
    transactions = link_invoice(
        TransactionCatalogue.from_transactions((transaction,), authority=operation),
        transaction.transaction_id,
        invoice.invoice_id,
    )

    aggregation = aggregate_renta_income_ledger(
        transactions,
        build_invoice_catalogue((invoice,)),
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.observations[0].sales_invoice_refusal is (
        SalesInvoiceEvidenceRefusal.PARTIAL_OR_MULTI_TRANSACTION
    )
    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1060.00")


def test_each_guard_reports_its_own_reason(operation: GovernedFactSource) -> None:
    """Five distinct repairs must not present as one generic mismatch."""
    reasons = {
        aggregate_renta_income_ledger(
            *_linked(kind=InvoiceKind.RECEIVED, authority=operation),
            bucket_id=_BUCKET,
            period=_QUARTER,
            modelo="130",
            target_casilla_id=M130_INGRESOS_CASILLA,
            activity_category_matcher=_is_activity_income,
            employment_category_matcher=_is_employment_income,
            authority=operation,
        )
        .observations[0]
        .sales_invoice_refusal,
        aggregate_renta_income_ledger(
            *_linked(bucket_id=_OTHER_BUCKET, authority=operation),
            bucket_id=_BUCKET,
            period=_QUARTER,
            modelo="130",
            target_casilla_id=M130_INGRESOS_CASILLA,
            activity_category_matcher=_is_activity_income,
            employment_category_matcher=_is_employment_income,
            authority=operation,
        )
        .observations[0]
        .sales_invoice_refusal,
        aggregate_renta_income_ledger(
            *_linked(cash="1210.00", authority=operation),
            bucket_id=_BUCKET,
            period=_QUARTER,
            modelo="130",
            target_casilla_id=M130_INGRESOS_CASILLA,
            activity_category_matcher=_is_activity_income,
            employment_category_matcher=_is_employment_income,
            authority=operation,
        )
        .observations[0]
        .sales_invoice_refusal,
    }

    assert len(reasons) == 3, "distinct guards collapsed onto one reason"


def test_an_instalment_paid_invoice_still_declares_its_cash(operation: GovernedFactSource) -> None:
    """The regression that made this path degrade rather than exclude.

    One invoice settled in two instalments is ordinary for professional work.
    Returning an exclusion for the multi-transaction guard removed BOTH rows
    from the aggregation, so 1060 of real income declared zero -- a 100 %
    under-declaration, in the sanction direction, replacing an over-declaration
    of 60.

    The assertion that matters is the income figure. A test checking only that
    a refusal was recorded passes just as happily while the money disappears.
    """
    first = _transaction(cash="530.00", provider_id="instalment-1")
    second = _transaction(cash="530.00", provider_id="instalment-2")
    invoice = _invoice(linked_transaction_ids=(first.transaction_id, second.transaction_id), authority=operation)
    transactions = TransactionCatalogue.from_transactions((first, second), authority=operation)
    for transaction in (first, second):
        transactions = link_invoice(transactions, transaction.transaction_id, invoice.invoice_id)

    aggregation = aggregate_renta_income_ledger(
        transactions,
        build_invoice_catalogue((invoice,)),
        bucket_id=_BUCKET,
        period=_QUARTER,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    assert aggregation.casilla_aggregation.casilla_values["01"] == Decimal("1060.00")
    assert len(aggregation.observations) == 2
    assert aggregation.issues == ()
    assert all(
        observation.sales_invoice_refusal is SalesInvoiceEvidenceRefusal.PARTIAL_OR_MULTI_TRANSACTION
        for observation in aggregation.observations
    )
    assert all(observation.grounding is LedgerIncomeGrounding.CASH_FALLBACK for observation in aggregation.observations)


def test_no_evidence_guard_ever_removes_income_from_the_aggregation(operation: GovernedFactSource) -> None:
    """The contract the issue-reason enum already stated, now enforced.

    An unevidenced ingreso must still be declared -- only an unevidenced gasto
    may be dropped. Every guard is exercised here so a sixth one added later
    cannot quietly reintroduce an exclusion.
    """
    cases = (
        _linked(kind=InvoiceKind.RECEIVED, authority=operation),
        _linked(bucket_id=_OTHER_BUCKET, authority=operation),
        _linked(cash="1210.00", authority=operation),
    )
    for transactions, invoices in cases:
        aggregation = aggregate_renta_income_ledger(
            transactions,
            invoices,
            bucket_id=_BUCKET,
            period=_QUARTER,
            modelo="130",
            target_casilla_id=M130_INGRESOS_CASILLA,
            activity_category_matcher=_is_activity_income,
            employment_category_matcher=_is_employment_income,
            authority=operation,
        )
        assert len(aggregation.observations) == 1, "an evidence guard excluded a declarable income row"
        assert aggregation.issues == ()
        assert aggregation.casilla_aggregation.casilla_values["01"] > Decimal("0")


def test_an_uncategorised_invoice_grounds_its_irpf_base_and_retencion(operation: GovernedFactSource) -> None:
    """An undeclared IVA treatment is an IVA defect, not an IRPF one.

    This invoice satisfies every linkage guard: same bucket, ISSUED, reciprocal
    single link, and a credit matching its total net of retención exactly. It
    declares no IVA treatment, which keeps it out of the IVA source, but the
    base it states and the retención it says the client practised are IRPF
    facts that treatment does not change. Hand-derived: base 1000.00 enters
    casilla 01 and the stated 150.00 is a declared retención.
    """
    transactions, invoices = _linked(iva_category=None, authority=operation)

    result = aggregate_renta_income_ledger(
        transactions,
        period=Period.from_year_and_code(_YEAR, "1T"),
        bucket_id=_BUCKET,
        invoices=invoices,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    (observation,) = result.observations
    assert observation.sales_invoice_refusal is None
    assert result.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")
    assert observation.grounding is LedgerIncomeGrounding.SUBSTRATE_DECLARED
    assert observation.withheld_amount == Decimal("150.00")
    assert observation.withheld_derivation is LedgerWithholdingDerivation.DECLARED_ON_LINKED_INVOICE


def test_a_category_that_contradicts_its_cuota_is_still_refused(operation: GovernedFactSource) -> None:
    """The IRPF reading admits only the undeclared treatment, not every defect.

    An exempt category carries no cuota by law, so this invoice's 21 per cent
    cuota contradicts it: the record is not interpretable and the row degrades
    to its cash with the refusal named.
    """
    transactions, invoices = _linked(iva_category=IvaCategory("domestic_exempt"), authority=operation)

    result = aggregate_renta_income_ledger(
        transactions,
        period=Period.from_year_and_code(_YEAR, "1T"),
        bucket_id=_BUCKET,
        invoices=invoices,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    (observation,) = result.observations
    assert observation.sales_invoice_refusal is SalesInvoiceEvidenceRefusal.UNGROUNDED_DECOMPOSITION
    assert observation.grounding is LedgerIncomeGrounding.CASH_FALLBACK


def test_a_categorised_invoice_still_grounds_on_its_base(operation: GovernedFactSource) -> None:
    """The coherence check must not refuse the invoices this path exists to ground.

    The companion to the case above: identical in every respect except that the
    IVA treatment is declared. A guard that rejected both would look correct on
    the refusal test alone while destroying the feature.
    """
    transactions, invoices = _linked(authority=operation)

    result = aggregate_renta_income_ledger(
        transactions,
        period=Period.from_year_and_code(_YEAR, "1T"),
        bucket_id=_BUCKET,
        invoices=invoices,
        modelo="130",
        target_casilla_id=M130_INGRESOS_CASILLA,
        activity_category_matcher=_is_activity_income,
        employment_category_matcher=_is_employment_income,
        authority=operation,
    )

    (observation,) = result.observations
    assert observation.sales_invoice_refusal is None
    assert result.casilla_aggregation.casilla_values["01"] == Decimal("1000.00")
