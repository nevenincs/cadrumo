"""Build-time rejection tests for the single binding validator contract.

The binding-interface hardening collapsed the three
incompatible binding-validation conventions onto one per-family
``validate(binding) -> list[str]`` accumulating validator, registered in the
single source-family dispatch table and run by the
registry-build section validator for EVERY family.

This file proves the build gate is live for every source family: a malformed
binding (a bad op/fact pairing or a missing required selector field) is REJECTED
at registry-build (``RegistryValidator.validate_modelo`` — snapshot construction
validation), not only when a taxpayer calculation invokes the resolver. Before this
hardening, the four detail-record families and ``previous_filing`` enforced their
op/fact invariants ONLY at resolve time, so a malformed binding of those families
shipped clean through build and failed only on a calculation. This consolidation
made the build gate uniform across every family.

Anti-tautology proofs (the gate is not trivially rejecting everything):

  * a WELL-FORMED binding of each family passes the dispatch validator
    (``validate_binding_selector_shape`` returns ``[]``); and
  * the malformed binding is a CONSTRUCTIBLE
    :class:`BindingDefinition` — pydantic accepts the model, so the
    rejection is the build GATE's lifted op/fact invariant, not a schema-level
    refusal that would fire regardless of the build path.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from cadrumo.core.aggregation import BindingAggregation, BindingAggregationOp
from cadrumo.core.casilla_id import CasillaId, validated_casilla_id
from cadrumo.domain.calculations.registry.authority import (
    PinnedAuthorityOperation,
    ValidatedRegistryAuthority,
    bundled_indexed_authority,
)
from cadrumo.domain.calculations.registry.bindings import validate_binding_selector_shape
from cadrumo.domain.calculations.registry.errors import RegistryValidationError
from cadrumo.domain.calculations.registry.schema import BindingDefinition, ModeloDefinition, ModeloRevision
from cadrumo.domain.calculations.registry.schema_catalogues import RegistryCatalogues
from cadrumo.domain.calculations.registry.tests.authored_editions import open_ended_revision

from ..conformance.registry_schema_support import committed_modelo
from .profile_schema_support import committed_registry_validator

_REVISION_130 = str(open_ended_revision("130").id)

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain, pytest.mark.usefixtures("governed_fact_scope")]


@pytest.fixture(autouse=True)
def _pinned_authority() -> Iterator[PinnedAuthorityOperation]:
    """Hold the authority the runtime holds, so code that reads a form fact has it."""
    with bundled_indexed_authority().operation() as operation:
        yield operation


_M130_INGRESOS_CASILLA: CasillaId = validated_casilla_id("01", surface="_M130_INGRESOS_CASILLA")
_M130_GASTOS_CASILLA: CasillaId = validated_casilla_id("02", surface="_M130_GASTOS_CASILLA")
_M130_PAGOS_FRACCIONADOS_CASILLA: CasillaId = validated_casilla_id(
    "05",
    surface="_M130_PAGOS_FRACCIONADOS_CASILLA",
)
_M130_RESULTADO_PREVIO_CASILLA: CasillaId = validated_casilla_id("07", surface="_M130_RESULTADO_PREVIO_CASILLA")


def _committed_modelo_130() -> tuple[ModeloDefinition, RegistryCatalogues]:
    """Load the committed Modelo 130 modelo plus catalogues for the build path."""
    return committed_modelo("130")


def _inject_binding(modelo: ModeloDefinition, replacement: BindingDefinition) -> ModeloDefinition:
    """Replace the first M130 binding with ``replacement`` and return the mutated modelo.

    Reusing an existing binding's id, legal_refs, and source_refs keeps the
    surrounding registry-build invariants (legal-authority coverage, evidence
    tiers) satisfied so the only thing the build can reject is the lifted
    binding op/fact invariant.
    """
    revision = modelo.revisions[_REVISION_130]
    bindings = tuple(replacement if item.id == revision.bindings[0].id else item for item in revision.bindings)
    mutated = revision.model_copy(update={"bindings": bindings})
    return modelo.model_copy(update={"revisions": {**modelo.revisions, mutated.id: mutated}})


_FamilyCase = tuple[
    str, str, dict[str, object], BindingAggregationOp | None, dict[str, object], BindingAggregationOp | None
]
"""One family: label, source, well-formed selector and op, malformed selector and op.

An op of ``None`` states that the family's resolver never reads an aggregation, so
none is authored.
"""


def _build_binding(
    *,
    source: str,
    selector: dict[str, object],
    op: BindingAggregationOp | None,
    base: BindingDefinition | None = None,
) -> BindingDefinition:
    """Build a binding of ``source`` reusing the first M130 binding's id and grounding."""
    if base is None:
        modelo, _catalogues = _committed_modelo_130()
        base = modelo.revisions[_REVISION_130].bindings[0]
    # The provider member is built from the kind and its keys, so a malformed
    # key set that the member still admits reaches the family gate as authored.
    value = (
        {"data_type": "money", "channel": "row_set", "row_grouping": _ROW_GROUPING_BY_SOURCE[source]}
        if op is BindingAggregationOp.ROWS
        else base.value
    )
    return BindingDefinition.model_validate(
        {
            "id": base.id,
            "provider": {"kind": source, **selector},
            "value": value,
            "aggregation": None if op is None else BindingAggregation(op=op),
            "legal_refs": base.legal_refs,
            "source_refs": base.source_refs,
            "source_citations": base.source_citations,
        },
    )


# The row grouping each row-emitting family declares on its value contract.
_ROW_GROUPING_BY_SOURCE: dict[str, str | None] = {
    "foreign_asset": "foreign_asset",
    "atribucion_member": "atribucion",
    "withholding": "withholding",
    "inventory": None,
}


# Per-family build-validation cases. Each case carries a well-formed selector
# (must pass the dispatch gate) and a malformed selector with a bad op/fact
# pairing or a missing required key (must be rejected at registry build).
_FAMILY_CASES: tuple[_FamilyCase, ...] = (
    (
        "invoice (collectible)",
        "collectible_invoice",
        {"fact": "base_sum"},
        BindingAggregationOp.SUM,
        # operator_count must pair with count_distinct, not sum.
        {"fact": "operator_count"},
        BindingAggregationOp.SUM,
    ),
    (
        "counterpart (ledger_transaction)",
        "ledger_transaction",
        {"fact": "base_sum"},
        BindingAggregationOp.SUM,
        {"fact": "operator_count"},
        BindingAggregationOp.SUM,
    ),
    (
        "ledger_oss_aggregation",
        "ledger_oss_aggregation",
        {
            "regime": "external_scheme",
            "destination_member_state": "de",
            "rate_kind": "general",
            "invoice_direction": "issued",
            "transaction_kinds": ("external_scheme_services",),
            "fact": "iva_amount_sum",
        },
        BindingAggregationOp.SUM,
        # A complete OSS selector with the wrong op: ledger OSS supports only the
        # sum op, so the copy op trips the lifted aggregation-op invariant (not
        # the selector-shape gate).
        {
            "regime": "external_scheme",
            "destination_member_state": "de",
            "rate_kind": "general",
            "invoice_direction": "issued",
            "transaction_kinds": ("external_scheme_services",),
            "fact": "iva_amount_sum",
        },
        BindingAggregationOp.COPY,
    ),
    (
        "foreign_asset",
        "foreign_asset",
        {"fact": "row_field", "row_field": "valuation_amount"},
        BindingAggregationOp.ROWS,
        # row_field fact without a row_field selector key.
        {"fact": "row_field"},
        BindingAggregationOp.ROWS,
    ),
    (
        "atribucion_member",
        "atribucion_member",
        {"fact": "row_field", "row_field": "base_imponible_assigned"},
        BindingAggregationOp.ROWS,
        {"fact": "row_field"},
        BindingAggregationOp.ROWS,
    ),
    (
        "withholding",
        "withholding",
        {"fact": "retencion_sum", "claves": ("A",)},
        BindingAggregationOp.SUM,
        # perceptor_count must pair with count_distinct, not sum.
        {"fact": "perceptor_count", "claves": ("A",)},
        BindingAggregationOp.SUM,
    ),
    (
        "previous_filing",
        "previous_filing",
        {
            "source_modelo": "130",
            "source_casilla_id": _M130_PAGOS_FRACCIONADOS_CASILLA,
            "temporal": {"kind": "target_period_offset", "periods": -1, "within_filing_year": True},
        },
        BindingAggregationOp.COPY,
        # copy requires exactly one source casilla; two violates the invariant.
        {
            "source_modelo": "130",
            "source_casilla_ids": (_M130_PAGOS_FRACCIONADOS_CASILLA, _M130_RESULTADO_PREVIO_CASILLA),
            "temporal": {"kind": "target_period_offset", "periods": -1, "within_filing_year": True},
        },
        BindingAggregationOp.COPY,
    ),
)

# Families whose provider member states the invariant itself: the malformed
# declaration is refused as the member is built, so it never reaches the gate.
_CONSTRUCTION_REFUSED_CASES: tuple[_FamilyCase, ...] = (
    (
        "m303_regimen_simplificado_annual_summary",
        "m303_regimen_simplificado_annual_summary",
        {
            "source_modelo": "303",
            "source_casilla_ids": ("51", "53", "52", "54", "55", "56", "57", "58"),
            "summary_casilla_id": "iva.anual.regimen-simplificado.cuota-resultante-no-agricola",
            "temporal": {"kind": "filed_current_period", "source_period": "4T"},
        },
        None,
        {
            "source_modelo": "303",
            "source_casilla_ids": ("51", "53", "52", "54", "55", "56", "57", "58"),
            "summary_casilla_id": "iva.anual.regimen-simplificado.cuota-resultante-no-agricola",
            "temporal": {"kind": "filed_current_period", "source_period": "3T"},
        },
        None,
    ),
)

_FAMILY_IDS = tuple(case[0] for case in _FAMILY_CASES)


@pytest.mark.parametrize("case", _FAMILY_CASES, ids=_FAMILY_IDS)
def test_binding_family_build_gate_contract(
    case: _FamilyCase,
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    """Each family accepts a good binding, constructs a bad one, and rejects it at build."""
    _label, source, well_formed_selector, well_formed_op, malformed_selector, malformed_op = case
    modelo, catalogues = _committed_modelo_130()
    base = modelo.revisions[_REVISION_130].bindings[0]

    well_formed = _build_binding(source=source, selector=well_formed_selector, op=well_formed_op, base=base)
    assert validate_binding_selector_shape(well_formed, authority=registry_authority) == [], (
        f"well-formed {source} binding must pass the build gate"
    )

    malformed = _build_binding(source=source, selector=malformed_selector, op=malformed_op, base=base)
    assert isinstance(malformed, BindingDefinition)
    assert str(malformed.source) == source
    mutated = _inject_binding(modelo, malformed)

    with pytest.raises(RegistryValidationError) as excinfo:
        committed_registry_validator(catalogues).validate_modelo(mutated)

    message = str(excinfo.value)
    assert malformed.id in message


_TYPED_FACT_CASES: tuple[_FamilyCase, ...] = (
    (
        "ledger_renta_income_aggregation",
        "ledger_renta_income_aggregation",
        {"modelo": "130", "target_casilla_id": _M130_INGRESOS_CASILLA, "fact": "cash_received_sum"},
        BindingAggregationOp.SUM,
        # The provider member types the fact, so an unknown one cannot be built.
        {"modelo": "130", "target_casilla_id": _M130_INGRESOS_CASILLA, "fact": "not_a_real_fact"},
        BindingAggregationOp.SUM,
    ),
    (
        "ledger_renta_gastos_pago_fraccionado_aggregation",
        "ledger_renta_gastos_pago_fraccionado_aggregation",
        {"modelo": "130", "target_casilla_id": _M130_GASTOS_CASILLA, "fact": "deductible_amount_sum"},
        BindingAggregationOp.SUM,
        {"modelo": "130", "target_casilla_id": _M130_GASTOS_CASILLA, "fact": "not_a_real_fact"},
        BindingAggregationOp.SUM,
    ),
    (
        "legacy target_casilla key",
        "ledger_renta_gastos_pago_fraccionado_aggregation",
        {"modelo": "130", "target_casilla_id": _M130_GASTOS_CASILLA, "fact": "deductible_amount_sum"},
        BindingAggregationOp.SUM,
        {"modelo": "130", "target_casilla": _M130_GASTOS_CASILLA, "fact": "deductible_amount_sum"},
        BindingAggregationOp.SUM,
    ),
)
_MEMBER_REFUSED_CASES = (*_CONSTRUCTION_REFUSED_CASES, *_TYPED_FACT_CASES)


@pytest.mark.parametrize("case", _MEMBER_REFUSED_CASES, ids=tuple(case[0] for case in _MEMBER_REFUSED_CASES))
def test_provider_member_refuses_a_malformed_declaration_at_construction(
    case: _FamilyCase,
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    """A well-formed declaration passes the gate; the malformed one cannot be built."""
    _label, source, well_formed_selector, well_formed_op, malformed_selector, malformed_op = case

    well_formed = _build_binding(source=source, selector=well_formed_selector, op=well_formed_op)
    assert validate_binding_selector_shape(well_formed, authority=registry_authority) == []
    with pytest.raises(ValidationError, match=f"provider.{source}"):
        _build_binding(source=source, selector=malformed_selector, op=malformed_op)


def test_the_build_gate_refuses_an_inventory_operation_on_another_casilla(
    registry_authority: ValidatedRegistryAuthority,
) -> None:
    """An increase cannot be projected into the decrease casilla; the registry's row codes decide."""
    selector = {
        "modelo": "100",
        "projection_grain": "taxpayer_year_activity",
        "fact": "row_field",
        "record": "inventory_activity",
        "grouping": "per_inventory_activity",
        "row_field": "closing_minus_opening_positive",
    }
    well_formed = _build_binding(
        source="inventory", selector=selector | {"target_casilla_id": "0177"}, op=BindingAggregationOp.ROWS
    )
    assert validate_binding_selector_shape(well_formed, authority=registry_authority) == []
    malformed = _build_binding(
        source="inventory", selector=selector | {"target_casilla_id": "0182"}, op=BindingAggregationOp.ROWS
    )
    assert any(
        "must target casilla" in failure
        for failure in validate_binding_selector_shape(malformed, authority=registry_authority)
    )


def test_isolated_revision_build_gate_runs_every_family(registry_authority: ValidatedRegistryAuthority) -> None:
    """A revision-level sanity check that the dispatch validator routes a member of each family.

    Builds a one-binding revision per family from the committed M130 binding and
    asserts the dispatch gate produces a failure for the malformed variant —
    exercising the single ``validate_binding_selector_shape`` path the build
    section validator runs for every binding.
    """
    for case in _FAMILY_CASES:
        _label, source, _good_selector, _good_op, malformed_selector, malformed_op = case
        malformed = _build_binding(source=source, selector=malformed_selector, op=malformed_op)
        failures = validate_binding_selector_shape(malformed, authority=registry_authority)
        assert failures, f"malformed {source} binding must fail the dispatch gate"
        # Sanity: a one-binding revision carrying the malformed binding is still
        # a constructible ModeloRevision (the gate, not schema, rejects it).
        revision = _committed_modelo_130()[0].revisions[_REVISION_130]
        one_binding = revision.model_copy(update={"bindings": (malformed,)})
        assert isinstance(one_binding, ModeloRevision)
