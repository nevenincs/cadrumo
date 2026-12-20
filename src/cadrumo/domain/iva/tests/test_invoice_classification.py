"""Tests for the reusable IVA classification record."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from operator import methodcaller
from pathlib import Path
from typing import Any, cast, override

import pytest
from pydantic import ValidationError

from ....core.directory_scan import scan_directory
from ....core.iva_deduction_fact import IvaDeductionEvidenceAuthority, IvaDeductionFactKind
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.ledger_iva_bindings import IvaLedgerObservation
from ...calculations.registry.tests.authored_editions import filing_year_envelope
from ...invoices.enums import IvaRate
from ...invoices.errors import InvoiceValidationError
from ..deduction_facts import IvaDeductionClassificationProvenance
from ..flow import IvaFlowDirection, IvaSettlementSide
from ..invoice_classification import (
    IvaInvoiceClassification,
    classify_invoice_line_for_iva,
)
from ..schema import InvoiceKind, IvaCashAccountingTreatment, IvaCategory, IvaLedgerObservationRole, IvaRateKind

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(scope="module", autouse=True)
def authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


def test_classify_issued_invoice_at_each_rate_slot_resolves_to_repercutido(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    cases: tuple[tuple[IvaRate, IvaCategory, IvaRateKind], ...] = (
        (IvaRate.from_registry("RATE_0"), IvaCategory("domestic_zero"), IvaRateKind("zero")),
        (IvaRate.from_registry("RATE_4"), IvaCategory("domestic_super_reduced"), IvaRateKind("super_reduced")),
        (IvaRate.from_registry("RATE_10"), IvaCategory("domestic_reduced"), IvaRateKind("reduced")),
        (IvaRate.from_registry("RATE_21"), IvaCategory("domestic_general"), IvaRateKind("general")),
        (IvaRate.from_registry("EXEMPT"), IvaCategory("domestic_exempt"), IvaRateKind("exempt")),
    )

    for iva_rate, expected_category, expected_kind in cases:
        classification = classify_invoice_line_for_iva(
            iva_rate=iva_rate, invoice_kind=InvoiceKind.ISSUED, on_date=_ON_DATE, operation=authority_operation
        )
        assert classification is not None, iva_rate
        assert classification.category == expected_category, iva_rate
        assert classification.rate_kind == expected_kind, iva_rate
        assert classification.flow_direction == IvaFlowDirection.from_registry("repercutido"), iva_rate
        assert classification.settlement_sides == frozenset({IvaSettlementSide.from_registry("devengada")}), iva_rate


def test_classify_received_invoice_resolves_to_soportado(authority_operation: PinnedAuthorityOperation) -> None:
    for iva_rate in (
        IvaRate.from_registry("RATE_0"),
        IvaRate.from_registry("RATE_4"),
        IvaRate.from_registry("RATE_10"),
        IvaRate.from_registry("RATE_21"),
        IvaRate.from_registry("EXEMPT"),
    ):
        classification = classify_invoice_line_for_iva(
            iva_rate=iva_rate, invoice_kind=InvoiceKind.RECEIVED, on_date=_ON_DATE, operation=authority_operation
        )
        assert classification is not None, iva_rate
        assert classification.flow_direction == IvaFlowDirection.from_registry("soportado"), iva_rate
        assert classification.settlement_sides == frozenset({IvaSettlementSide.from_registry("deducible")}), iva_rate


def test_classify_invoice_gives_no_standard_classification_for_the_not_subject_slot(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The not-subject slot has no rate tier, so the standard-case helper gives
    no classification; a caller declares such a line from the invoice's own
    category, and an issued not-subject invoice is not an error."""
    for invoice_kind in (InvoiceKind.ISSUED, InvoiceKind.RECEIVED):
        assert (
            classify_invoice_line_for_iva(
                iva_rate=IvaRate.from_registry("NOT_SUBJECT"),
                invoice_kind=invoice_kind,
                on_date=_ON_DATE,
                operation=authority_operation,
            )
            is None
        )


def test_classification_record_validates_settlement_sides_against_flow() -> None:
    """Constructor must reject inconsistent (flow_direction,
    settlement_sides) pairs — guards against drift between the two
    fields."""
    with pytest.raises(InvoiceValidationError, match="does not match flow_direction"):
        IvaInvoiceClassification(
            category=IvaCategory("domestic_general"),
            rate_kind=IvaRateKind("general"),
            flow_direction=IvaFlowDirection.from_registry("repercutido"),
            settlement_sides=frozenset(
                {IvaSettlementSide.from_registry("deducible")},  # ← doesn't match REPERCUTIDO
            ),
            effective_date=_ON_DATE,
        )


def test_classification_record_is_frozen(authority_operation: PinnedAuthorityOperation) -> None:
    classification = classify_invoice_line_for_iva(
        iva_rate=IvaRate.from_registry("RATE_21"),
        invoice_kind=InvoiceKind.ISSUED,
        on_date=_ON_DATE,
        operation=authority_operation,
    )
    assert classification is not None
    with pytest.raises(ValidationError, match=r"frozen|Instance is frozen"):
        classification.flow_direction = IvaFlowDirection.from_registry("soportado")


def test_classification_for_reverse_charge_category_with_inconsistent_flow_rejected() -> None:
    """Even if the IvaCategory says reverse-charge, the constructor
    only accepts INVERSION_SUJETO_PASIVO when settlement_sides has both — the
    cross-check is on (flow, sides), not on category."""
    with pytest.raises(InvoiceValidationError, match="does not match flow_direction"):
        IvaInvoiceClassification(
            category=IvaCategory("domestic_reverse_charge"),
            rate_kind=IvaRateKind("general"),
            flow_direction=IvaFlowDirection.from_registry("inversion_sujeto_pasivo"),
            settlement_sides=frozenset({IvaSettlementSide.from_registry("devengada")}),
            effective_date=_ON_DATE,  # missing deducible
        )


# ---------------------------------------------------------------------------
# Ledger → modelo bridge: invoice_line_to_iva_observation
# ---------------------------------------------------------------------------


def test_invoice_line_to_iva_observation_builds_repercutido_record_for_issued(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    from datetime import date
    from decimal import Decimal

    from ..invoice_classification import invoice_line_to_iva_observation

    obs = invoice_line_to_iva_observation(
        invoice_id="inv-001",
        issued_at=date(2025, 6, 15),
        invoice_kind=InvoiceKind.ISSUED,
        iva_rate=IvaRate.from_registry("RATE_21"),
        operation=authority_operation,
        base_amount=Decimal("1000"),
        iva_amount=Decimal("210"),
        deduction_fact_kind=None,
        deduction_provenance=None,
    )
    assert isinstance(obs, IvaLedgerObservation)
    assert obs.ledger_id == "inv-001"
    assert obs.transaction_date == date(2025, 6, 15)
    assert obs.category == IvaCategory("domestic_general")
    assert obs.rate_kind == IvaRateKind("general")
    assert obs.flow_direction == IvaFlowDirection.from_registry("repercutido")
    assert obs.base_amount == Decimal("1000")
    assert obs.iva_amount == Decimal("210")


def test_invoice_observation_carries_the_rate_the_line_charged_not_its_tier_default(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A 2 % foodstuffs line reaches the modelo bridge as 2 %, and is discriminable from 4 %.

    ``applied_rate`` was deliberately unset on this path while an invoice line
    carried a rate SLOT rather than a number. The RD-ley 4/2024 food slots ended
    that: ``RATE_2`` names its own rate, so the number is measured rather than
    inferred, and withholding it drops the line out of every rate-specific box
    on the annual return -- the 2 % line missing from the 2 % box.

    The 4 % case is the discriminator, not padding. Both slots share the
    super-reducido tier, so an implementation that resolved the TIER instead of
    the slot would return 4 % for both and this test would still see a populated
    field. Only the pair distinguishes "carries its own rate" from "carries
    something".
    """
    from datetime import date

    from ..invoice_classification import invoice_line_to_iva_observation

    in_window = date(2024, 11, 15)
    two_percent = invoice_line_to_iva_observation(
        invoice_id="inv-2pct",
        issued_at=in_window,
        invoice_kind=InvoiceKind.ISSUED,
        iva_rate=IvaRate.from_registry("RATE_2"),
        operation=authority_operation,
        base_amount=Decimal("100"),
        iva_amount=Decimal("2"),
        deduction_fact_kind=None,
        deduction_provenance=None,
    )
    four_percent = invoice_line_to_iva_observation(
        invoice_id="inv-4pct",
        issued_at=in_window,
        invoice_kind=InvoiceKind.ISSUED,
        iva_rate=IvaRate.from_registry("RATE_4"),
        operation=authority_operation,
        base_amount=Decimal("100"),
        iva_amount=Decimal("4"),
        deduction_fact_kind=None,
        deduction_provenance=None,
    )

    assert two_percent.applied_rate == Decimal("0.02")
    assert four_percent.applied_rate == Decimal("0.04")
    assert two_percent.rate_kind == four_percent.rate_kind == IvaRateKind("super_reduced")
    assert two_percent.applied_rate != four_percent.applied_rate, (
        "both slots share the super-reducido tier, so a tier-resolved applied_rate would collapse them "
        "and the 2 % line would be indistinguishable from a 4 % one at the annual return"
    )


def test_invoice_sourced_rows_reach_their_own_rate_specific_box(authority_operation: PinnedAuthorityOperation) -> None:
    """Mutation proof: an invoice-derived 2 % line lands in the 2 % box, not nowhere.

    Asserting ``applied_rate == 0.02`` says nothing about whether anything reads
    it. This drives the real production resolver over the real invoice bridge,
    against the per-rate box shape Modelo 390 uses, and separates the two
    outcomes that matter: each row reaching its own box, and neither absorbing
    the other's.

    The pre-change behaviour is what makes this load-bearing. Both observations
    carried ``applied_rate=None``, which matches NO rate-specific binding, so
    both boxes resolved to zero -- the lines vanished rather than being
    misfiled. A silent drop is invisible to every totals check, which is why
    nothing failed while it was happening.
    """
    from datetime import date

    from ....core.aggregation import BindingAggregation, BindingAggregationOp
    from ...calculations.registry.binding_value_contract import (
        BindingDataType,
        BindingValueChannel,
        BindingValueContract,
    )
    from ...calculations.registry.ledger_iva_bindings import (
        LedgerIvaProvider,
        resolve_ledger_iva_aggregation_binding_values,
    )
    from ...calculations.registry.schema import BindingDefinition, ModeloRevision
    from ...calculations.registry.schema_references import PeriodSelector
    from ..invoice_classification import invoice_line_to_iva_observation

    def _rate_box(binding_id: str, rate: Decimal) -> BindingDefinition:
        return BindingDefinition(
            id=binding_id,
            provider=LedgerIvaProvider.model_validate(
                {
                    "categories": (IvaCategory("domestic_super_reduced"),),
                    "rate_kinds": (IvaRateKind("super_reduced"),),
                    "flow_direction": IvaFlowDirection.from_registry("repercutido"),
                    "observation_roles": (IvaLedgerObservationRole.SETTLEMENT,),
                    "cash_accounting_treatments": (
                        IvaCashAccountingTreatment("none"),
                        IvaCashAccountingTreatment("supplier_regime"),
                    ),
                    "applied_rates": (rate,),
                    "fact": "base_amount_sum",
                },
            ),
            value=BindingValueContract(data_type=BindingDataType.MONEY, channel=BindingValueChannel.DECIMAL),
            aggregation=BindingAggregation(op=BindingAggregationOp.SUM),
            legal_refs=("ley-37-1992:art-91",),
            source_refs=("aeat-dr-390-2025",),
        )

    in_window = date(2024, 11, 15)
    rows = tuple(
        cast(Any, invoice_line_to_iva_observation)(
            invoice_id=f"inv-{slot.name}",
            issued_at=in_window,
            invoice_kind=InvoiceKind.ISSUED,
            iva_rate=slot,
            operation=authority_operation,
            base_amount=base,
            iva_amount=Decimal("1"),
            deduction_fact_kind=None,
            deduction_provenance=None,
        )
        for slot, base in (
            (IvaRate.from_registry("RATE_2"), Decimal("100.00")),
            (IvaRate.from_registry("RATE_4"), Decimal("250.00")),
        )
    )
    revision = ModeloRevision(
        id="2010-y-siguientes",
        localization_key="test.schema.revision.2010-y-siguientes.label",
        valid_from=date(2024, 1, 1),
        period_selector=PeriodSelector(year_from=2024, periods=("0A",)),
        legal_refs=("ley-37-1992:art-91",),
        source_refs=("aeat-dr-390-2025",),
        bindings=(
            _rate_box("m390-super-reducido-2pct", Decimal("0.02")),
            _rate_box("m390-super-reducido-4pct", Decimal("0.04")),
        ),
    )

    resolved = resolve_ledger_iva_aggregation_binding_values(revision, rows)

    assert resolved["m390-super-reducido-2pct"] == Decimal("100.00")
    assert resolved["m390-super-reducido-4pct"] == Decimal("250.00")

    # The pre-change arm, asserted rather than described: strip the rate the way
    # this path used to leave it and both boxes go to zero. Without this the
    # test above could pass against a resolver that ignored applied_rate
    # entirely and matched on tier alone -- it would then put 350 in each box,
    # which the equalities catch, but a resolver that dropped BOTH rows would
    # need this arm to be distinguishable from a genuine empty period.
    unrated = tuple(row.model_copy(update={"applied_rate": None}) for row in rows)
    dropped = resolve_ledger_iva_aggregation_binding_values(revision, unrated)

    assert dropped["m390-super-reducido-2pct"] == Decimal("0")
    assert dropped["m390-super-reducido-4pct"] == Decimal("0")


def test_invoice_line_to_iva_observation_builds_soportado_record_for_received(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    from datetime import date
    from decimal import Decimal

    from ..invoice_classification import invoice_line_to_iva_observation

    obs = invoice_line_to_iva_observation(
        invoice_id="bill-77",
        issued_at=date(2025, 7, 1),
        invoice_kind=InvoiceKind.RECEIVED,
        iva_rate=IvaRate.from_registry("RATE_10"),
        operation=authority_operation,
        base_amount=Decimal("500"),
        iva_amount=Decimal("50"),
        deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
        deduction_provenance=IvaDeductionClassificationProvenance(
            authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
            source_locator="invoice:bill-77",
            evidence_digest="a" * 64,
        ),
    )
    assert obs.flow_direction == IvaFlowDirection.from_registry("soportado")
    assert obs.category == IvaCategory("domestic_reduced")
    assert obs.rate_kind == IvaRateKind("reduced")
    assert obs.deduction_fact_kind == IvaDeductionFactKind.from_registry("domestic_current")


def test_invoice_line_to_iva_observation_refuses_received_input_without_exact_authority(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """A received invoice cannot become deductible IVA by a domestic-current default."""
    from datetime import date

    from ..invoice_classification import invoice_line_to_iva_observation

    with pytest.raises(TypeError, match=r"deduction_fact_kind|deduction_provenance"):
        cast(Any, invoice_line_to_iva_observation)(
            invoice_id="bill-without-authority",
            issued_at=date(2025, 7, 1),
            invoice_kind=InvoiceKind.RECEIVED,
            iva_rate=IvaRate.from_registry("RATE_10"),
            operation=authority_operation,
            base_amount=Decimal("500"),
            iva_amount=Decimal("50"),
        )
    with pytest.raises(ValidationError, match="exact deduction authority"):
        invoice_line_to_iva_observation(
            invoice_id="bill-explicitly-unclassified",
            issued_at=date(2025, 7, 1),
            invoice_kind=InvoiceKind.RECEIVED,
            iva_rate=IvaRate.from_registry("RATE_10"),
            operation=authority_operation,
            base_amount=Decimal("500"),
            iva_amount=Decimal("50"),
            deduction_fact_kind=None,
            deduction_provenance=None,
        )


def test_invoice_line_to_iva_observation_rejects_non_decimal_amounts(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    from datetime import date

    from ..invoice_classification import invoice_line_to_iva_observation

    with pytest.raises(ValidationError, match=r"base_amount|iva_amount|Decimal|decimal"):
        methodcaller(
            "__call__",
            invoice_id="inv-bad",
            issued_at=date(2025, 6, 15),
            invoice_kind=InvoiceKind.ISSUED,
            iva_rate=IvaRate.from_registry("RATE_21"),
            operation=authority_operation,
            base_amount="1000",
            iva_amount="210",
            deduction_fact_kind=None,
            deduction_provenance=None,
        )(invoice_line_to_iva_observation)


def test_invoice_line_observation_feeds_modelo_303_binding_resolver_end_to_end(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The full ledger → substrate → modelo registry chain: build
    observations from invoice metadata via invoice_line_to_iva_observation,
    feed them to resolve_ledger_iva_aggregation_binding_values, get
    binding totals back."""
    from datetime import date
    from decimal import Decimal

    from ...calculations.registry.ledger_iva_bindings import resolve_ledger_iva_aggregation_binding_values
    from ...calculations.registry.tests.published_authority import published_revision
    from ..invoice_classification import invoice_line_to_iva_observation

    revision = published_revision("303", "2022")

    # Two issued + one received line, all standard-case domestic
    observations = (
        invoice_line_to_iva_observation(
            invoice_id="inv-1",
            issued_at=date(2025, 1, 15),
            invoice_kind=InvoiceKind.ISSUED,
            iva_rate=IvaRate.from_registry("RATE_21"),
            operation=authority_operation,
            base_amount=Decimal("1000"),
            iva_amount=Decimal("210"),
            deduction_fact_kind=None,
            deduction_provenance=None,
        ),
        invoice_line_to_iva_observation(
            invoice_id="inv-2",
            issued_at=date(2025, 1, 20),
            invoice_kind=InvoiceKind.ISSUED,
            iva_rate=IvaRate.from_registry("RATE_10"),
            operation=authority_operation,
            base_amount=Decimal("500"),
            iva_amount=Decimal("50"),
            deduction_fact_kind=None,
            deduction_provenance=None,
        ),
        invoice_line_to_iva_observation(
            invoice_id="bill-1",
            issued_at=date(2025, 2, 10),
            invoice_kind=InvoiceKind.RECEIVED,
            iva_rate=IvaRate.from_registry("RATE_21"),
            operation=authority_operation,
            base_amount=Decimal("400"),
            iva_amount=Decimal("84"),
            deduction_fact_kind=IvaDeductionFactKind.from_registry("domestic_current"),
            deduction_provenance=IvaDeductionClassificationProvenance(
                authority=IvaDeductionEvidenceAuthority.from_registry("invoice_evidence"),
                source_locator="invoice:bill-1",
                evidence_digest="b" * 64,
            ),
        ),
    )
    result = resolve_ledger_iva_aggregation_binding_values(revision, observations)
    # Routing wiring: each per-rate single-observation result threads the
    # originating observation's iva_amount through the resolver. The
    # assertions read the iva_amount off the source observation rather
    # than carrying a hand-written literal, so a future author changing
    # a synthetic input cannot accidentally make the test agree with a
    # silently-broken resolver. Arithmetic of base_amount vs iva_amount
    # is verified against AEAT authority through the workbook parity
    # tests in the calculations registry.
    assert result["modelo-303-iva-repercutido-general-cuota"] == observations[0].iva_amount
    assert result["modelo-303-iva-repercutido-reducido-cuota"] == observations[1].iva_amount
    assert result["modelo-303-iva-soportado-interiores-cuota"] == observations[2].iva_amount


def test_invoice_iva_bridge_callers_supply_explicit_deduction_authority_or_refuse() -> None:
    """The invoice bridge may not regain an implicit received-IVA default."""
    source_root = Path(__file__).parents[3]
    intentional_refusals = {
        (
            "domain/iva/tests/test_invoice_classification.py",
            "test_invoice_line_to_iva_observation_refuses_received_input_without_exact_authority",
        )
    }
    bridge_calls: list[tuple[str, str | None, set[str]]] = []
    observation_calls: list[tuple[str, int, set[str]]] = []

    for path in scan_directory(source_root, pattern="*.py", recursive=True):
        source = path.read_text(encoding="utf-8")
        if "invoice_line_to_iva_observation" not in source and "IvaLedgerObservation(" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        relative_path = path.relative_to(source_root).as_posix()

        class Visitor(ast.NodeVisitor):
            current_function: str | None = None
            relative_path: str

            @override
            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                previous = self.current_function
                self.current_function = node.name
                self.generic_visit(node)
                self.current_function = previous

            @override
            def visit_Call(self, node: ast.Call) -> None:
                keyword_names = {keyword.arg for keyword in node.keywords if keyword.arg is not None}
                if isinstance(node.func, ast.Name) and node.func.id == "invoice_line_to_iva_observation":
                    bridge_calls.append((self.relative_path, self.current_function, keyword_names))
                if isinstance(node.func, ast.Name) and node.func.id == "IvaLedgerObservation":
                    observation_calls.append((self.relative_path, node.lineno, keyword_names))
                self.generic_visit(node)

        visitor = Visitor()
        visitor.relative_path = relative_path
        visitor.visit(tree)

    # Non-vacuity: prove the walk actually reached both the production bridge
    # caller and the exempted refusal proof, rather than pinning a tally that
    # every new call site would have to bump.
    scanned = {(relative_path, function_name) for relative_path, function_name, _ in bridge_calls}
    assert any(path == "application/aggregation/modelo_bindings_invoice_iva.py" for path, _ in scanned), (
        "the bridge scan never reached the production caller"
    )
    assert intentional_refusals <= scanned, "the exempted refusal proof was not scanned"
    for relative_path, function_name, keyword_names in bridge_calls:
        if (relative_path, function_name) in intentional_refusals:
            continue
        assert {"deduction_fact_kind", "deduction_provenance"} <= keyword_names, (
            f"{relative_path}:{function_name} constructs invoice IVA without explicit deduction authority"
        )
    production_observation_paths = {
        "domain/iva/invoice_classification.py",
        "application/aggregation/modelo_bindings_invoice_iva.py",
    }
    for relative_path, lineno, keyword_names in observation_calls:
        if relative_path in production_observation_paths:
            assert {"deduction_fact_kind", "deduction_provenance"} <= keyword_names, (
                f"{relative_path}:{lineno} constructs IVA without explicit deduction authority"
            )
