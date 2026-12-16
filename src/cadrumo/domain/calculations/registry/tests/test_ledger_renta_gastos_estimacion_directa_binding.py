"""Tests for ledger-backed Renta estimación directa gastos registry bindings."""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from .....core.casilla_id import CasillaId, validated_casilla_id
from .....core.resources.bundled_data import bundled_path
from ....categories.registry import resolve_category_profiles
from ....categories.spending_category import SpendingCategory
from ....renta.first_slice_routing_integrity import check_first_slice_routing
from ....renta.ledger_expenses import (
    RentaDeductibilityContext,
    RentaDeductibleExpenseFact,
    RentaExpenseDirection,
    build_renta_deductible_expense_observation,
    evaluate_renta_deductibility,
)
from ..authority import PinnedAuthorityOperation
from ..binding_selector_utils import selector_as_dict
from ..formula_runtime import calculate_registry_snapshot
from ..ledger_renta_gastos_estimacion_directa_bindings import (
    renta_first_slice_binding_target_casillas,
    resolve_ledger_renta_gastos_estimacion_directa_aggregation_binding_values,
    unsupported_ledger_renta_gastos_estimacion_directa_observations,
)
from ..relations import relation_prefill_bindings_for_period
from ..schema import BindingDefinition, ModeloRevision, RegistrySnapshot
from .authored_editions import newest_authored_edition
from .modelo_100_registry_support import M100_NO_DESCENDANT_MATERNIDAD_BINDINGS, M100_NO_LET_PROPERTY_BINDINGS
from .registry_tree import bundled_modelo_components
from .snapshot_support import build_snapshot

pytestmark = [pytest.mark.usefixtures("authority_operation"), pytest.mark.unit, pytest.mark.hex_domain]

# The newest Modelo 100 edition the registry authors; its ledger expense bindings
# are the ones resolved here.
_REVIEWED_EDITION = newest_authored_edition("100")

_M100_GASTO_SS_CASILLA: CasillaId = validated_casilla_id(
    "0186",
    surface="_M100_GASTO_SS_CASILLA",
)
_M100_GASTO_ARRENDAMIENTOS_CASILLA: CasillaId = validated_casilla_id(
    "0192",
    surface="_M100_GASTO_ARRENDAMIENTOS_CASILLA",
)
_M100_GASTO_OTROS_CONCEPTOS_CASILLA: CasillaId = validated_casilla_id(
    "0199",
    surface="_M100_GASTO_OTROS_CONCEPTOS_CASILLA",
)
_M100_GASTO_AMORTIZACIONES_CASILLA: CasillaId = validated_casilla_id(
    "0203",
    surface="_M100_GASTO_AMORTIZACIONES_CASILLA",
)


def _modelo_100_snapshot(filing_year: int):
    modelo, catalogues = bundled_modelo_components("100")
    return build_snapshot(
        modelo,
        catalogues,
        source_root=bundled_path(),
        filing_year=filing_year,
        period="0A",
    )


def _reviewed_edition_snapshot():
    return _modelo_100_snapshot(_REVIEWED_EDITION)


def _readable_transaction_id(label: str) -> str:
    """Return the 64-hex ``TransactionId`` a readable fixture label stands for.

    ``TransactionId`` is content-addressed -- exactly 64 hex characters -- and
    these fixtures passed labels like ``"tx-ss"``, which the type now refuses.
    Deriving the id from the label keeps the call sites readable while producing
    a real one, and the derivation is clock-free so a fixture is the same id on
    every run. No assertion here compares an id, so nothing depends on the shape
    beyond its validity.
    """
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _expense_observation(
    transaction_id: str,
    *,
    operation: PinnedAuthorityOperation,
    category: SpendingCategory,
    gross_amount: Decimal,
    taxable_base: Decimal | None = None,
    iva_amount: Decimal | None = None,
):
    fact = RentaDeductibleExpenseFact(
        transaction_id=_readable_transaction_id(transaction_id),
        catalogue_id="ledger",
        operation_date=date(_REVIEWED_EDITION, 4, 5),
        gross_amount=gross_amount,
        taxable_base=taxable_base,
        iva_amount=iva_amount,
        direction=RentaExpenseDirection.OUTGOING_EXPENSE,
        category=category,
    )
    profile = resolve_category_profiles(_REVIEWED_EDITION, operation=operation)[category]
    result = evaluate_renta_deductibility(
        fact, profile, RentaDeductibilityContext(profile_year=_REVIEWED_EDITION), authority=operation
    )
    return build_renta_deductible_expense_observation(fact, result, tax_year=_REVIEWED_EDITION, authority=operation)


def test_modelo_100_renta_ledger_expense_bindings_resolve_to_bound_casillas(
    operation: PinnedAuthorityOperation,
) -> None:
    snapshot = _reviewed_edition_snapshot()
    revision = snapshot.revision
    casillas_by_id = {casilla.id: casilla for casilla in revision.casillas}

    assert casillas_by_id[_M100_GASTO_SS_CASILLA].binding == "renta-ledger-expense-0186-deductible"
    assert casillas_by_id[_M100_GASTO_ARRENDAMIENTOS_CASILLA].binding == ("renta-ledger-expense-0192-deductible")
    assert casillas_by_id[_M100_GASTO_OTROS_CONCEPTOS_CASILLA].binding == ("renta-ledger-expense-0199-deductible")
    assert casillas_by_id[_M100_GASTO_AMORTIZACIONES_CASILLA].binding == ("renta-ledger-expense-0203-deductible")

    observations = (
        _expense_observation(
            "tx-ss",
            operation=operation,
            category=SpendingCategory.from_registry("cuotas_autonomos_ss"),
            gross_amount=Decimal("300.00"),
        ),
        _expense_observation(
            "tx-fiscal",
            operation=operation,
            category=SpendingCategory.from_registry("asesoria_fiscal"),
            gross_amount=Decimal("121.00"),
        ),
        _expense_observation(
            "tx-contable",
            operation=operation,
            category=SpendingCategory.from_registry("asesoria_contable"),
            gross_amount=Decimal("79.00"),
        ),
        _expense_observation(
            "tx-software",
            operation=operation,
            category=SpendingCategory.from_registry("software_suscripcion"),
            gross_amount=Decimal("360.00"),
        ),
        _expense_observation(
            "tx-material",
            operation=operation,
            category=SpendingCategory.from_registry("material_oficina"),
            gross_amount=Decimal("240.00"),
        ),
        _expense_observation(
            "tx-marketing",
            operation=operation,
            category=SpendingCategory.from_registry("publicidad_marketing"),
            gross_amount=Decimal("180.00"),
        ),
    )

    binding_values = resolve_ledger_renta_gastos_estimacion_directa_aggregation_binding_values(revision, observations)
    casilla_inputs = {
        casilla.id: binding_values[casilla.binding]
        for casilla in revision.casillas
        if casilla.binding in binding_values
    }

    # Routing assertions — pin which observations land in which
    # binding. Single observation lands in 0186; both fiscal+contable
    # observations land in 0199 producing a non-zero aggregate;
    # untouched categories stay zero. Arithmetic correctness against
    # AEAT is NOT externally verified here or by the Renta WEB Open
    # replay-parity layer, which never drives this resolver; these
    # assertions pin the routing/aggregation wiring only.
    assert casilla_inputs[_M100_GASTO_SS_CASILLA] > Decimal("0"), (
        "single CUOTAS_AUTONOMOS_SS observation must route to 0186"
    )
    assert casilla_inputs[_M100_GASTO_ARRENDAMIENTOS_CASILLA] == Decimal("0"), (
        "no observation in 0192's category — must aggregate to zero"
    )
    assert casilla_inputs[_M100_GASTO_OTROS_CONCEPTOS_CASILLA] > Decimal("0"), (
        "ASESORIA, office, software, and marketing observations must route to 0199"
    )
    assert casilla_inputs[_M100_GASTO_AMORTIZACIONES_CASILLA] == Decimal("0"), (
        "no observation in 0203's category — must aggregate to zero"
    )

    # Single-observation identity check: 0186 receives one observation
    # and the binding's aggregate must equal that observation's
    # deductible amount. The expected value comes from the deductibility
    # evaluator on the same observation, not from a fresh computation.
    ss_observation = observations[0]
    assert casilla_inputs[_M100_GASTO_SS_CASILLA] == ss_observation.deductible_amount, (
        "0186 binding aggregate of one observation must equal that observation's deductible amount"
    )
    otros_observations = observations[1:]
    assert casilla_inputs[_M100_GASTO_OTROS_CONCEPTOS_CASILLA] == sum(
        (observation.deductible_amount for observation in otros_observations),
        start=Decimal("0"),
    )

    calculation = calculate_registry_snapshot(
        snapshot,
        operation=pinned_operation_for_tests(),
        inputs=casilla_inputs,
        binding_values={
            **binding_values,
            # Ledger renta expenses arise from económica activity; the production
            # profile resolver supplies this predicate as 1/0 from
            # taxpayer_type.irpf_income_categories.
            "renta-profile-has-economic-activity": Decimal("1"),
            "renta-profile-income-family-excluded-capital-mobiliario": Decimal("0"),
            "renta-profile-income-family-excluded-capital-inmobiliario": Decimal("0"),
            **M100_NO_LET_PROPERTY_BINDINGS,
            "renta-profile-income-family-excluded-ganancias-patrimoniales": Decimal("0"),
            "renta-profile-estimacion-directa": Decimal("1"),
            "renta-modelo-100-estimacion-directa-es-normal": Decimal("1"),
            # declaration-type=1 → individual filing (per Orden HAC/277/2026 art. 3
            # TIPOTRIBUTACION code 1; the joint-filing code is 2)
            "renta-profile-declaration-type": Decimal("1"),
            # Neutral not-married marriage axis (peer contract made these required;
            # mirrors the convention in test_renta_chain_behaviour and
            # test_registry_scenarios).
            "renta-profile-marriage-full-year": Decimal("0"),
            "renta-profile-marriage-month-start": Decimal("0"),
            "renta-profile-marriage-month-end": Decimal("0"),
            # Casilla 1388 is a previous-filing carry. This isolated
            # ledger-expense binding test has no prior filing fixture, so
            # provide the same explicit neutral opening balance used by the
            # Renta chain tests.
            "renta-base-liquidable-negativa-general-anterior": Decimal("0"),
            "renta-base-liquidable-negativa-general-em4-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-gyp-ahorro-em4-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-gyp-ahorro-em3-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-gyp-ahorro-em2-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-gyp-ahorro-em1-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-rcm-ahorro-em4-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-rcm-ahorro-em3-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-rcm-ahorro-em2-pendiente-inicio": Decimal("0"),
            "renta-saldo-negativo-rcm-ahorro-em1-pendiente-inicio": Decimal("0"),
            "renta-base-liquidable-negativa-general-em3-pendiente-inicio": Decimal("0"),
            "renta-base-liquidable-negativa-general-em2-pendiente-inicio": Decimal("0"),
            "renta-retencion-soportada-arrendamiento-actividad": Decimal("0"),
            # Madrid nacimiento/adopción deducción (casilla 1039) profile-derived
            # facts; neutral zero when the chain under test is unrelated.
            "renta-profile-madrid-nacimiento-adopcion-eligible-count": Decimal("0"),
            # Art. 75 Ley 19/1994 / Art. 7.p) LIRPF maritime-worker exemption operands;
            # neutral zero when the chain under test is unrelated (the path itself is false).
            "renta-maritime-gross-navigation-income": Decimal("0"),
            "renta-maritime-annual-salary": Decimal("0"),
            "renta-maritime-qualifying-days": Decimal("0"),
            # The Art. 81.1 maternidad deducción of an edition that computes casilla 0611;
            # neutral zero for a scenario with no descendants.
            **M100_NO_DESCENDANT_MATERNIDAD_BINDINGS,
            # Art. 81.2 guarderia increment (casilla 0613); neutral zero for a scenario with no descendants.
            "renta-profile-incremento-guarderia": Decimal("0"),
            "renta-profile-unidad-familiar-otros-miembros-base": Decimal("0"),
            # Childless profile: Art. 58/61 LIRPF mínimo por descendientes
            # aggregate is zero (Option A engine) for both estatal and
            # autonómico halves, regardless of the Madrid tax residence below.
            "renta-profile-minimo-descendientes-estatal": Decimal("0"),
            "renta-profile-minimo-descendientes-autonomico": Decimal("0"),
            # No ascendant rows: the mínimo por ascendientes aggregates and the Madrid count are zero.
            "renta-profile-minimo-ascendientes-estatal": Decimal("0"),
            "renta-profile-minimo-ascendientes-autonomico": Decimal("0"),
            "renta-profile-deduccion-madrid-cuidado-ascendientes-count": Decimal("0"),
        },
        boolean_binding_values={"renta-maritime-path-rebeca": False},
        enum_binding_values={"renta-profile-tax-residence-ccaa": "madrid"},
        relation_values={
            binding.id: Decimal("0")
            for binding, _provider in relation_prefill_bindings_for_period(revision, period=snapshot.period)
        },
        date_binding_values={"renta-profile-taxpayer-birth-date": date(_REVIEWED_EDITION - 45, 1, 1)},
        date_context={"filing_period": date(_REVIEWED_EDITION, 12, 31)},
    )

    # Calculation threading: the snapshot calculator must thread
    # binding values into casilla.values rather than computing fresh
    # aggregates.
    assert calculation.values[_M100_GASTO_SS_CASILLA] == binding_values["renta-ledger-expense-0186-deductible"]
    assert (
        calculation.values[_M100_GASTO_OTROS_CONCEPTOS_CASILLA]
        == binding_values["renta-ledger-expense-0199-deductible"]
    )


@pytest.mark.parametrize(
    ("filing_year", "manual_source_ref", "manual_heading", "fase_heading"),
    [
        (
            2024,
            "aeat-renta-2024-manual-parte1",
            "Concepto y ámbito de aplicación del método de estimación directa",
            "Fase 1ª. Determinación del rendimiento neto",
        ),
        (
            2025,
            "aeat-renta-2025-manual-parte1",
            "Concepto y ambito de aplicacion del metodo de estimacion directa",
            "Fase 1ª. Determinacion del rendimiento neto",
        ),
    ],
)
def test_modelo_100_renta_ledger_expense_bindings_cite_year_manual(
    filing_year: int,
    manual_source_ref: str,
    manual_heading: str,
    fase_heading: str,
) -> None:
    """First-slice expense bindings must cite the AEAT manual for their filing year."""
    revision = _modelo_100_snapshot(filing_year).revision
    expected_targets = {
        _M100_GASTO_SS_CASILLA,
        _M100_GASTO_ARRENDAMIENTOS_CASILLA,
        _M100_GASTO_OTROS_CONCEPTOS_CASILLA,
        _M100_GASTO_AMORTIZACIONES_CASILLA,
    }
    bindings = {
        selector_as_dict(binding)["target_casilla_id"]: binding
        for binding in revision.bindings
        if binding.source == "ledger_renta_gastos_estimacion_directa_aggregation"
    }

    assert expected_targets <= set(bindings)
    for target in expected_targets:
        binding = bindings[target]
        assert manual_source_ref in binding.source_refs, f"{binding.id} is missing {manual_source_ref}"
        manual_citations = [
            citation for citation in binding.source_citations if citation.source_ref == manual_source_ref
        ]
        assert manual_citations, f"{binding.id} must carry required_text for {manual_source_ref}"
        required_text = set(manual_citations[0].required_text)
        assert manual_heading in required_text
        assert fase_heading in required_text


def test_a_binding_target_is_checked_against_the_revision_it_belongs_to(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    revision = _reviewed_edition_snapshot().revision
    targets = renta_first_slice_binding_target_casillas(revision)
    declared = frozenset(casilla.id for casilla in revision.casillas)

    assert {_M100_GASTO_AMORTIZACIONES_CASILLA, "0208", "0227"} <= targets
    assert (
        check_first_slice_routing(
            "100", declared, targets, filing_year=_REVIEWED_EDITION, authority=authority_operation
        )
        == []
    )

    failures = check_first_slice_routing(
        "100", declared - {"0227"}, targets, filing_year=_REVIEWED_EDITION, authority=authority_operation
    )
    assert len(failures) == 1
    assert "0227" in failures[0]


def test_renta_ledger_expense_binding_rejects_legacy_target_casilla_key() -> None:
    # The legacy ``target_casilla`` key is a selector-SHAPE violation (the strict
    # ``LedgerRentaGastosEstimacionDirectaProvider`` forbids the extra key), so under the F8
    # construction-time selector gate the binding is refused the moment it is
    # built — the diagnostic still names both the canonical and legacy key.
    with pytest.raises(ValidationError) as exc_info:
        BindingDefinition.model_validate(
            {
                "id": "bad-renta-binding-legacy-target-key",
                "provider": {
                    "kind": "ledger_renta_gastos_estimacion_directa_aggregation",
                    "modelo": "100",
                    "period": "0A",
                    "target_casilla": _M100_GASTO_SS_CASILLA,
                    "fact": "deductible_amount_sum",
                },
                "value": {"data_type": "money", "channel": "decimal"},
                "aggregation": {"op": "sum"},
                "legal_refs": ("ley-35-2006:art-28",),
                "source_refs": ("aeat-renta-2025-manual-parte1",),
            },
        )

    detail = str(exc_info.value)
    assert "target_casilla_id" in detail
    assert "target_casilla" in detail


def _single_expense_binding_revision(snapshot: RegistrySnapshot, target_casilla_id: CasillaId) -> ModeloRevision:
    """A revision carrying only the one renta-expense binding for ``target_casilla_id``."""
    revision = snapshot.revision
    binding = next(
        item
        for item in revision.bindings
        if item.source == "ledger_renta_gastos_estimacion_directa_aggregation"
        and getattr(item.provider, "target_casilla_id", None) == target_casilla_id
    )
    return revision.model_copy(update={"bindings": (binding,)})


def test_unsupported_renta_expense_flags_observation_routed_to_no_binding(
    operation: PinnedAuthorityOperation,
) -> None:
    """A non-zero deductible whose target_casilla_id matches no binding is surfaced.

    The revision carries only the 0186 binding; a 0199-routed deductible
    observation reaches no binding and would silently vanish from the filing,
    so the fail-closed screen MUST report it (no-silent-under-declaration).
    """
    snapshot = _reviewed_edition_snapshot()
    revision = _single_expense_binding_revision(snapshot, "0186")

    routed = _expense_observation(
        "tx-ss",
        operation=operation,
        category=SpendingCategory.from_registry("cuotas_autonomos_ss"),  # routes to 0186 (the only binding)
        gross_amount=Decimal("300.00"),
    )
    unrouted = _expense_observation(
        "tx-fiscal",
        operation=operation,
        category=SpendingCategory.from_registry("asesoria_fiscal"),  # routes to 0199 — no binding on this revision
        gross_amount=Decimal("121.00"),
    )
    assert routed.target_casilla_id == _M100_GASTO_SS_CASILLA
    assert unrouted.target_casilla_id == _M100_GASTO_OTROS_CONCEPTOS_CASILLA
    assert unrouted.deductible_amount > Decimal("0")

    result = unsupported_ledger_renta_gastos_estimacion_directa_observations(revision, (routed, unrouted))
    assert result == (unrouted,)


def test_unsupported_renta_expense_does_not_flag_zero_deductible(
    operation: PinnedAuthorityOperation,
) -> None:
    """A zero-deductible observation routed to no binding must NOT false-fire.

    A zero deductible contributes nothing whether or not it is routed, so the
    false-fire guard (the ledger-iva-advisory cuota-bearing precedent) excludes
    it even when its target_casilla_id matches no binding on the revision.
    """
    snapshot = _reviewed_edition_snapshot()
    revision = _single_expense_binding_revision(snapshot, "0186")

    zero_unrouted = _expense_observation(
        "tx-zero-ratio",
        operation=operation,
        category=SpendingCategory.from_registry("asesoria_fiscal"),
        gross_amount=Decimal("121.00"),
        taxable_base=Decimal("0"),
        iva_amount=Decimal("121.00"),
    )
    assert zero_unrouted.target_casilla_id == _M100_GASTO_OTROS_CONCEPTOS_CASILLA
    assert zero_unrouted.deductible_amount == Decimal("0")

    result = unsupported_ledger_renta_gastos_estimacion_directa_observations(revision, (zero_unrouted,))
    assert result == ()
