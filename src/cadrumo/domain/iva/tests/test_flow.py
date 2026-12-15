"""Tests for the IVA flow-direction and settlement-side codification.

The suite pins :class:`~domain.iva.IvaFlowDirection`,
:class:`~domain.iva.IvaSettlementSide`,
:func:`~domain.iva.derive_flow_for_classification`, and the Modelo 303
devengada binding formula against the LIVA-backed flow taxonomy. It verifies
that repercutido, soportado, and inversión del sujeto pasivo stay aligned across
the domain substrate, registry legal excerpts, and modelo aggregation bindings.

See Also:
    :mod:`~domain.iva.flow`
        Flow-direction enum, settlement-side mapping, and canonical predicates
        under test.
    :mod:`~application.aggregation.iva_ledger`
        Ledger aggregation consumer that recomputes effective IVA flow for
        modelo observations.
    :mod:`~domain.calculations.registry._bindings`
        Registry binding resolver layer that consumes typed IVA aggregation
        dimensions.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.iva.flow import IvaSettlementSide

from ....core.resources.bundled_data import bundled_path
from ....core.toml import load_toml
from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ...calculations.registry.binding_selector_utils import selector_as_dict
from ...calculations.registry.governed_fact_scope import validating_governed_facts
from ...calculations.registry.iva_flow_catalogue import resolve_iva_flow_direction_catalogue
from ...calculations.registry.tests.published_authority import published_legal_references, published_revision
from ..flow import (
    IvaFlowDirection,
    derive_flow_for_classification,
    is_deducible_flow,
    is_devengada_flow,
    settlement_sides_for_flow,
)
from ..schema import InvoiceKind, IvaCategory

_ON_DATE = date(filing_year_envelope().horizon, 6, 15)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture(scope="module", autouse=True)
def flow_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation, validating_governed_facts(operation):
        yield operation


def test_iva_flow_direction_enum_has_four_closed_members(flow_operation: PinnedAuthorityOperation) -> None:
    """The axis carries both sides of a reverse-charge operation, not just one.

    The fourth member is the SUPPLIER's side. Before it existed the axis could
    not express "turnover bearing no cuota on either side", so a supplier's own
    reverse-charge invoice was routed to the recipient's member and self-assessed
    as though the supplier owed the cuota it had deliberately not charged.
    """
    catalogue = resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation)
    assert set(catalogue.choices) == {
        IvaFlowDirection.from_registry("repercutido"),
        IvaFlowDirection.from_registry("soportado"),
        IvaFlowDirection.from_registry("inversion_sujeto_pasivo"),
        IvaFlowDirection.from_registry("operacion_con_inversion"),
    }


def test_iva_flow_direction_string_values_are_kebab_case() -> None:
    assert IvaFlowDirection.from_registry("repercutido").value == "repercutido"
    assert IvaFlowDirection.from_registry("soportado").value == "soportado"
    assert IvaFlowDirection.from_registry("inversion_sujeto_pasivo").value == "inversion_sujeto_pasivo"
    assert IvaFlowDirection.from_registry("operacion_con_inversion").value == "operacion_con_inversion"


@pytest.mark.parametrize(
    ("category", "direction", "expected"),
    (
        pytest.param(
            IvaCategory("domestic_general"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-general",
        ),
        pytest.param(
            IvaCategory("domestic_reduced"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-reduced",
        ),
        pytest.param(
            IvaCategory("domestic_super_reduced"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-super-reduced",
        ),
        pytest.param(
            IvaCategory("domestic_zero"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-zero",
        ),
        pytest.param(
            IvaCategory("domestic_exempt"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-exempt",
        ),
        pytest.param(
            IvaCategory("recargo_equivalencia"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-recargo",
        ),
        pytest.param(
            IvaCategory("intra_community_supply"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-intracom-supply",
        ),
        pytest.param(
            IvaCategory("export_third_country_zero_rated"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-export-third-country",
        ),
        pytest.param(
            IvaCategory("export_assimilated_zero_rated"),
            InvoiceKind.ISSUED,
            IvaFlowDirection.from_registry("repercutido"),
            id="issued-export-assimilated",
        ),
        pytest.param(
            IvaCategory("domestic_general"),
            InvoiceKind.RECEIVED,
            IvaFlowDirection.from_registry("soportado"),
            id="received-general",
        ),
        pytest.param(
            IvaCategory("domestic_reduced"),
            InvoiceKind.RECEIVED,
            IvaFlowDirection.from_registry("soportado"),
            id="received-reduced",
        ),
        pytest.param(
            IvaCategory("domestic_super_reduced"),
            InvoiceKind.RECEIVED,
            IvaFlowDirection.from_registry("soportado"),
            id="received-super-reduced",
        ),
        pytest.param(
            IvaCategory("import_third_country"),
            InvoiceKind.RECEIVED,
            IvaFlowDirection.from_registry("soportado"),
            id="received-import-third-country",
        ),
        pytest.param(
            IvaCategory("recargo_equivalencia"),
            InvoiceKind.RECEIVED,
            IvaFlowDirection.from_registry("soportado"),
            id="received-recargo",
        ),
    ),
)
def test_derive_flow_classifies_non_reverse_charge_categories(
    category: IvaCategory,
    direction: InvoiceKind,
    expected: IvaFlowDirection,
    flow_operation: PinnedAuthorityOperation,
) -> None:
    assert (
        derive_flow_for_classification(
            category=category, invoice_direction=direction, effective_date=_ON_DATE, authority=flow_operation
        )
        == expected
    )


def test_received_domestic_reverse_charge_self_assesses(flow_operation: PinnedAuthorityOperation) -> None:
    """The RECIPIENT of a domestic art. 84.Uno.2 operation is the sujeto pasivo."""
    assert derive_flow_for_classification(
        category=IvaCategory("domestic_reverse_charge"),
        invoice_direction=InvoiceKind.RECEIVED,
        effective_date=_ON_DATE,
        authority=flow_operation,
    ) == IvaFlowDirection.from_registry("inversion_sujeto_pasivo")


def test_issued_domestic_reverse_charge_is_the_suppliers_side_not_a_self_assessment(
    flow_operation: PinnedAuthorityOperation,
) -> None:
    """A domestic RC supply the taxpayer MADE settles on neither side.

    This assertion previously held the OPPOSITE — that both directions route to
    INVERSION_SUJETO_PASIVO — and encoded a live mis-declaration as the contract.
    A Spanish construction subcontractor invoicing under LIVA art. 84.Uno.2.f
    charges no IVA and bears none; the recipient self-assesses. Booking the
    supplier's own invoice as a self-assessment inflated Modelo 303 box [13] and
    both cuota totals, and claimed a deduction of input IVA the supplier never
    bore. The two errors cancel in the resultado, which is why nothing caught it.
    """
    assert derive_flow_for_classification(
        category=IvaCategory("domestic_reverse_charge"),
        invoice_direction=InvoiceKind.ISSUED,
        effective_date=_ON_DATE,
        authority=flow_operation,
    ) == IvaFlowDirection.from_registry("operacion_con_inversion")


def test_a_supplier_side_reverse_charge_operation_reaches_no_settlement_side(
    flow_operation: PinnedAuthorityOperation,
) -> None:
    """The tripwire for the whole ruling: neither cuota total may claim it.

    Routing this flow to DEVENGADA invents an output cuota never charged; routing
    it to DEDUCIBLE invents a deduction of input IVA never borne. Both are money
    the taxpayer would file. This test reds if a later change puts the supplier's
    side back on either side of the settlement.
    """
    assert (
        settlement_sides_for_flow(
            IvaFlowDirection.from_registry("operacion_con_inversion"), effective_date=_ON_DATE, authority=flow_operation
        )
        == frozenset()
    )
    assert not is_devengada_flow(
        IvaFlowDirection.from_registry("operacion_con_inversion"), effective_date=_ON_DATE, authority=flow_operation
    )
    assert not is_deducible_flow(
        IvaFlowDirection.from_registry("operacion_con_inversion"), effective_date=_ON_DATE, authority=flow_operation
    )


@pytest.mark.parametrize(
    "direction",
    (
        pytest.param(InvoiceKind.ISSUED, id="issued"),
        pytest.param(InvoiceKind.RECEIVED, id="received"),
    ),
)
def test_derive_flow_classifies_intracomm_acquisition_rc_as_autorepercutido(
    direction: InvoiceKind, flow_operation: PinnedAuthorityOperation
) -> None:
    """Intra-community acquisition reverse-charge (LIVA art 84.Uno.2.e)
    self-assesses both the repercutido and soportado entries on the
    same operation."""
    assert derive_flow_for_classification(
        category=IvaCategory("intra_community_acquisition_reverse_charge"),
        invoice_direction=direction,
        effective_date=_ON_DATE,
        authority=flow_operation,
    ) == IvaFlowDirection.from_registry("inversion_sujeto_pasivo")


@pytest.mark.parametrize(
    "direction",
    (
        pytest.param(InvoiceKind.ISSUED, id="issued"),
        pytest.param(InvoiceKind.RECEIVED, id="received"),
    ),
)
def test_derive_flow_classifies_intracomm_service_acquisition_rc_as_autorepercutido(
    direction: InvoiceKind,
    flow_operation: PinnedAuthorityOperation,
) -> None:
    """A B2B service received from an EU supplier self-assesses like the goods case.

    Art. 69.Uno.1.o locates the service in Spain because the recipient is
    established here, and art. 84.Uno.2.o makes that recipient the sujeto
    pasivo -- the same position as the intra-community goods acquisition
    above, so the same flow.
    """
    assert derive_flow_for_classification(
        category=IvaCategory("intra_community_service_acquisition_reverse_charge"),
        invoice_direction=direction,
        effective_date=_ON_DATE,
        authority=flow_operation,
    ) == IvaFlowDirection.from_registry("inversion_sujeto_pasivo")


def test_received_eu_service_reaches_the_devengada_side_not_only_the_deducible(
    flow_operation: PinnedAuthorityOperation,
) -> None:
    """The under-declaration this guards is silent, so name it explicitly.

    Falling through to SOPORTADO would reach DEDUCIBLE alone, so the taxpayer
    would deduct the input IVA while the matching self-assessed output IVA
    never lands on the devengada side at all. That is a structural
    under-declaration on Modelo 303, not a casilla mix-up, and it is invisible
    from the value of any single casilla.
    """
    from ..flow import is_deducible_flow, is_devengada_flow, settlement_sides_for_flow

    flow = derive_flow_for_classification(
        category=IvaCategory("intra_community_service_acquisition_reverse_charge"),
        invoice_direction=InvoiceKind.RECEIVED,
        effective_date=_ON_DATE,
        authority=flow_operation,
    )
    assert settlement_sides_for_flow(flow, effective_date=_ON_DATE, authority=flow_operation) == frozenset(
        {
            IvaSettlementSide.from_registry("devengada"),
            IvaSettlementSide.from_registry("deducible"),
        },
    )
    assert is_devengada_flow(flow, effective_date=_ON_DATE, authority=flow_operation), (
        "the self-assessed cuota must be declared, not only deducted"
    )
    assert is_deducible_flow(flow, effective_date=_ON_DATE, authority=flow_operation)


def test_intracomm_service_supply_is_not_a_reverse_charge_for_the_spanish_supplier(
    flow_operation: PinnedAuthorityOperation,
) -> None:
    """The supply counterpart must NOT self-assess, and the asymmetry is the point.

    Sweeping both service categories into the reverse-charge set would be the
    obvious over-correction: here the operation is not located in Spain at all
    (art. 69.Uno.1.o places it where the recipient is established), so no
    Spanish cuota arises for the supplier to self-assess. The recipient
    self-assesses in their own Member State.
    """
    assert derive_flow_for_classification(
        category=IvaCategory("intra_community_service_supply"),
        invoice_direction=InvoiceKind.ISSUED,
        effective_date=_ON_DATE,
        authority=flow_operation,
    ) == IvaFlowDirection.from_registry("repercutido")


def test_iva_flow_legal_articles_present_in_registry_toml() -> None:
    """The three LIVA articles backing the flow taxonomy must be in the registry."""
    path = bundled_path("registry", "aeat", "legal", "iva-flow.toml")
    with path.open("rb") as handle:
        data = load_toml(handle)
    legal = data.get("legal", {})
    assert "ley-37-1992:art-84" in legal
    assert "ley-37-1992:art-88" in legal
    assert "ley-37-1992:art-92" in legal


def test_iva_flow_legal_articles_carry_required_text_quotes() -> None:
    """The three LIVA articles must declare required_text quotes that match
    the BOE-cited content (so the registry validator's text gate fires
    on drift)."""
    path = bundled_path("registry", "aeat", "legal", "iva-flow.toml")
    with path.open("rb") as handle:
        data = load_toml(handle)
    legal = data["legal"]
    assert any("Sujetos pasivos" in entry for entry in legal["ley-37-1992:art-84"]["required_text"])
    assert any("Repercusión del impuesto" in entry for entry in legal["ley-37-1992:art-88"]["required_text"])
    assert any("Cuotas tributarias deducibles" in entry for entry in legal["ley-37-1992:art-92"]["required_text"])


def test_iva_flow_corpus_excerpts_present_with_boe_quotes() -> None:
    for art in ("84", "88", "92"):
        # corpus ships under the bundled data root (src/cadrumo/_data/);
        # resolve via bundled_path, not a CWD-relative path.
        excerpt = bundled_path("corpus", "normatives", "html", f"ley-37-1992-art-{art}.html")
        assert excerpt.exists()
        body = excerpt.read_text(encoding="utf-8")
        assert f"Artículo {art}." in body or f"Artículo&nbsp;{art}." in body


def test_iva_flow_load_registry_recognises_three_articles() -> None:
    """The registry tree loader must surface the three LIVA articles in
    the catalogue."""
    legal = published_legal_references(("ley-37-1992:art-84", "ley-37-1992:art-88", "ley-37-1992:art-92"))
    assert "ley-37-1992:art-84" in legal
    assert "ley-37-1992:art-88" in legal
    assert "ley-37-1992:art-92" in legal


# ---------------------------------------------------------------------------
# Devengada vs deducible cornerstone codification
# ---------------------------------------------------------------------------


def test_iva_settlement_side_enum_has_two_closed_members(flow_operation: PinnedAuthorityOperation) -> None:
    """IVA settlement rests on two cornerstones — devengada (output IVA
    owed to the Treasury) and deducible (input IVA reclaimable from the
    Treasury). The enum must be closed at exactly these two members."""
    from ..flow import IvaSettlementSide

    catalogue = resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation)
    assert set(catalogue.settlement_choices) == {
        IvaSettlementSide.from_registry("devengada"),
        IvaSettlementSide.from_registry("deducible"),
    }


def test_iva_settlement_side_string_values_are_kebab_case() -> None:

    assert IvaSettlementSide.from_registry("devengada").value == "devengada"
    assert IvaSettlementSide.from_registry("deducible").value == "deducible"


def test_repercutido_flow_contributes_to_devengada_only(flow_operation: PinnedAuthorityOperation) -> None:
    """LIVA art 88 — repercusión charges output IVA to the customer;
    nothing on the deducible side."""
    from ..flow import settlement_sides_for_flow

    sides = settlement_sides_for_flow(
        IvaFlowDirection.from_registry("repercutido"), effective_date=_ON_DATE, authority=flow_operation
    )
    assert sides == frozenset({IvaSettlementSide.from_registry("devengada")})


def test_soportado_flow_contributes_to_deducible_only(flow_operation: PinnedAuthorityOperation) -> None:
    """LIVA art 92 — cuotas tributarias deducibles; the sujeto pasivo
    bears IVA via direct repercusión and may deduct it."""
    from ..flow import settlement_sides_for_flow

    sides = settlement_sides_for_flow(
        IvaFlowDirection.from_registry("soportado"), effective_date=_ON_DATE, authority=flow_operation
    )
    assert sides == frozenset({IvaSettlementSide.from_registry("deducible")})


def test_autorepercutido_flow_contributes_to_both_sides(flow_operation: PinnedAuthorityOperation) -> None:
    """LIVA art 84.Uno.2 inversión del sujeto pasivo — the recipient
    self-assesses BOTH a devengada entry and a matching deducible entry
    on the same operation. The two cancel arithmetically inside Modelo
    303 but both must be booked."""
    from ..flow import settlement_sides_for_flow

    sides = settlement_sides_for_flow(
        IvaFlowDirection.from_registry("inversion_sujeto_pasivo"), effective_date=_ON_DATE, authority=flow_operation
    )
    assert sides == frozenset(
        {
            IvaSettlementSide.from_registry("devengada"),
            IvaSettlementSide.from_registry("deducible"),
        }
    )


def test_devengada_flow_predicate_matches_settlement_semantics(flow_operation: PinnedAuthorityOperation) -> None:
    from ..flow import is_devengada_flow

    expected = {
        IvaFlowDirection.from_registry("repercutido"),
        IvaFlowDirection.from_registry("inversion_sujeto_pasivo"),
    }
    for flow in resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation).choices:
        assert is_devengada_flow(flow, effective_date=_ON_DATE, authority=flow_operation) == (flow in expected)


def test_deducible_flow_predicate_matches_settlement_semantics(flow_operation: PinnedAuthorityOperation) -> None:
    from ..flow import is_deducible_flow

    expected = {
        IvaFlowDirection.from_registry("soportado"),
        IvaFlowDirection.from_registry("inversion_sujeto_pasivo"),
    }
    for flow in resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation).choices:
        assert is_deducible_flow(flow, effective_date=_ON_DATE, authority=flow_operation) == (flow in expected)


def test_settlement_sides_mapping_is_total_over_flow_directions(flow_operation: PinnedAuthorityOperation) -> None:
    """Every member is a KEY of the mapping — no flow falls through unclassified.

    Totality is asserted over the mapping's KEYS, not over the non-emptiness of
    its values. Those are different guarantees and only the first is the one
    worth having: a member missing from the mapping raises ``KeyError`` at a
    caller, while a member mapped to the empty set has been consciously declared
    to settle on neither side. Asserting non-emptiness conflated the two and
    would forbid ever recording an operation that bears no cuota.
    """
    from ..flow import settlement_sides_for_flow

    catalogue = resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation)
    assert len(catalogue.choices) > 0
    for flow in catalogue.choices:
        settlement_sides_for_flow(
            flow, effective_date=_ON_DATE, authority=flow_operation
        )  # raises KeyError if the member is unmapped
    sideless = {
        flow
        for flow in catalogue.choices
        if not settlement_sides_for_flow(flow, effective_date=_ON_DATE, authority=flow_operation)
    }
    assert sideless == {catalogue.supplier_reverse_charge_token}, (
        "exactly one flow settles on neither side — the supplier's own reverse-charge "
        f"supply. A second one appearing here is unreviewed: {sorted(f.value for f in sideless)}"
    )


def test_modelo_303_devengada_formula_matches_devengada_flow_set(flow_operation: PinnedAuthorityOperation) -> None:
    """Modelo 303 cuota-devengada-total formula sums repercutido (3 rate
    tiers) + INVERSION_SUJETO_PASIVO — the same flows as DEVENGADA_FLOW_DIRECTIONS.
    This test is a contract gate: if the substrate's devengada set ever
    changes, this test fires unless 303's formula updates in lockstep."""
    from ..flow import is_devengada_flow

    revision = published_revision("303", "2022")

    # Each ledger_iva_aggregation binding declares its flow direction in
    # the selector. Collect the flow directions of all bindings whose
    # cuota contributes to cuota-devengada-total via the formula.
    devengada_formula = next(f for f in revision.formulas if f.id == "modelo-303-iva-cuota-devengada-total")
    casilla_to_binding = {c.id: c.binding for c in revision.casillas if (c.binding is not None and c.binding)}
    binding_flows: set[IvaFlowDirection] = set()
    # Walk the formula expression to find casilla operands
    for arg in devengada_formula.expression.args or ():
        casilla_id = arg.casilla_id
        if casilla_id is None or casilla_id not in casilla_to_binding:
            continue
        binding_id = casilla_to_binding[casilla_id]
        binding = next(b for b in revision.bindings if b.id == binding_id)
        flow_value = selector_as_dict(binding)["flow_direction"]
        binding_flows.add(
            resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation).require(flow_value)
        )

    assert binding_flows == {
        flow
        for flow in resolve_iva_flow_direction_catalogue(effective_date=_ON_DATE, authority=flow_operation).choices
        if is_devengada_flow(flow, effective_date=_ON_DATE, authority=flow_operation)
    }
