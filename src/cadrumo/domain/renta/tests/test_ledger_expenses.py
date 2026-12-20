"""Tests for Renta ledger-derived deductible expense observations."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any, cast

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from ....core.aggregation import BindingSourceKind
from ....core.errors.hierarchy import InternalInvariantError
from ....core.i18n.translatable import Translatable as tr
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....tests.aeat_literal_fixtures import RENTA_DEDUCIBILIDAD_CITATION_URL_FIXTURE
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.errors import RegistryValidationError
from ...calculations.registry.tests.fact_scope import outside_governed_fact_validation
from ...calculations.registry.tests.published_authority import published_supported_filing_years
from ...categories.profile import CategoryProfile
from ...categories.proportionality import (
    CategoryCitation,
    CategoryCitationSource,
    ProportionalityRule,
    StatutoryCapAmount,
    parse_http_url,
)
from ...categories.proportionality_catalogue import require_proportionality_kind, require_statutory_cap_period
from ...categories.registry import resolve_category_profiles
from ...categories.spending_category import SpendingCategory, SpendingCategoryFamily
from ...categories.spending_category_catalogue import resolve_spending_category_catalogue
from ..errors import RentaValidationError
from ..ledger_expenses import (
    RentaDeductibilityContext,
    RentaDeductibilityRefusal,
    RentaDeductibilityResult,
    RentaDeductibilityStatus,
    RentaDeductibleExpenseFact,
    RentaDeductibleExpenseObservation,
    RentaExpenseDirection,
    RentaInvoiceEvidenceStatus,
    RentaReconciliationStatus,
    build_renta_deductible_expense_observation,
    evaluate_renta_deductibility,
    load_renta_deductibility_result,
    load_renta_deductible_expense_observation,
    normalize_spending_category,
    renta_first_slice_expense_routing,
    resolve_region_category_profiles,
    validate_renta_deductibility_result,
    validate_renta_deductible_expense_observation,
)

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def _supported_years() -> tuple[int, ...]:
    support = published_supported_filing_years()
    assert support is not None, "the published authority declares no support envelope"
    return support.years


@pytest.fixture(scope="module")
def category_profiles(
    operation: PinnedAuthorityOperation,
) -> Mapping[SpendingCategory, CategoryProfile]:
    """Resolve the selected filing-year profiles from the injected operation."""
    return resolve_category_profiles(_HORIZON - 1, operation=operation)


def _fact(
    *,
    category: SpendingCategory,
    amount: Decimal = Decimal("100.00"),
    taxable_base: Decimal | None = None,
    iva_amount: Decimal | None = None,
    invoice_id: str | None = "inv-1",
    direction: RentaExpenseDirection = RentaExpenseDirection.OUTGOING_EXPENSE,
) -> RentaDeductibleExpenseFact:
    default_has_iva = amount >= Decimal("21.00")
    default_taxable_base = amount - Decimal("21.00") if default_has_iva else amount
    default_iva_amount = Decimal("21.00") if default_has_iva else Decimal("0.00")
    base = taxable_base if taxable_base is not None else default_taxable_base
    iva = iva_amount if iva_amount is not None else default_iva_amount
    return RentaDeductibleExpenseFact(
        transaction_id="a" * 64,
        invoice_id=invoice_id,
        catalogue_id="ledger-2025",
        operation_date=date(_HORIZON - 1, 3, 8),
        invoice_issue_date=date(_HORIZON - 1, 3, 7) if invoice_id is not None else None,
        posting_date=date(_HORIZON - 1, 3, 9),
        payment_date=date(_HORIZON - 1, 3, 10),
        gross_amount=amount,
        taxable_base=base,
        iva_amount=iva,
        direction=direction,
        category=category,
        activity_key="main",
    )


def _context(**overrides: object) -> RentaDeductibilityContext:
    payload: dict[str, object] = {"profile_year": _HORIZON - 1}
    payload.update(overrides)
    return RentaDeductibilityContext.model_validate(payload)


def _citation() -> CategoryCitation:
    return CategoryCitation(
        source=CategoryCitationSource.MANUAL_RENTA,
        reference="Manual practico Renta 2025",
        locator="test",
        url=parse_http_url(RENTA_DEDUCIBILIDAD_CITATION_URL_FIXTURE),
        quote=tr("Texto de prueba para una regla de deducibilidad."),
        source_ref="aeat-renta-2025-manual-parte1",
        valid_from=date(_HORIZON - 1, 1, 1),
        valid_to=date(_HORIZON - 1, 12, 31),
    )


def _profile(category: SpendingCategory, rule: ProportionalityRule) -> CategoryProfile:
    return CategoryProfile(
        category=category,
        display_label=tr(f"Perfil de prueba {category.value}"),
        proportionality=rule,
    )


def test_full_deductible_first_slice_fact_builds_binding_ready_observation(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    fact = _fact(
        category=SpendingCategory.from_registry("cuotas_autonomos_ss"),
        amount=Decimal("294.00"),
        taxable_base=Decimal("273.00"),
        iva_amount=Decimal("21.00"),
    )
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("cuotas_autonomos_ss")],
        _context(),
        authority=pinned_operation_for_tests(),
    )

    observation = build_renta_deductible_expense_observation(
        fact, result, tax_year=_HORIZON - 1, authority=pinned_operation_for_tests()
    )

    assert result.status is RentaDeductibilityStatus.ELIGIBLE
    assert observation.source_kind is BindingSourceKind.LEDGER_RENTA_GASTOS_ESTIMACION_DIRECTA_AGGREGATION
    assert observation.target_casilla_id == "0186"
    assert observation.filing_date == date(_HORIZON - 1, 3, 7)
    assert observation.gross_amount == Decimal("294.00")
    assert observation.taxable_base == Decimal("273.00")
    assert observation.iva_amount == Decimal("21.00")
    assert observation.deductible_amount == Decimal("273.00")
    assert observation.non_deductible_amount == Decimal("21.00")
    assert observation.invoice_evidence_status is RentaInvoiceEvidenceStatus.LINKED
    assert observation.reconciliation_status is RentaReconciliationStatus.LINKED_INVOICE
    assert observation.legal_references


def test_transaction_only_fact_uses_operation_date_and_prevents_invoice_evidence(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    fact = _fact(
        category=SpendingCategory.from_registry("gastos_bancarios"),
        amount=Decimal("48.00"),
        invoice_id=None,
    )
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
        _context(),
        authority=pinned_operation_for_tests(),
    )

    observation = build_renta_deductible_expense_observation(
        fact, result, tax_year=_HORIZON - 1, authority=pinned_operation_for_tests()
    )

    assert observation.target_casilla_id == "0203"
    assert observation.filing_date == date(_HORIZON - 1, 3, 8)
    assert observation.invoice_id is None
    assert observation.invoice_evidence_status is RentaInvoiceEvidenceStatus.NONE
    assert observation.reconciliation_status is RentaReconciliationStatus.TRANSACTION_ONLY


def test_linked_refund_preserves_category_and_becomes_negative_observation(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    fact = _fact(
        category=SpendingCategory.from_registry("gastos_financieros"),
        amount=Decimal("35.00"),
        taxable_base=Decimal("14.00"),
        iva_amount=Decimal("21.00"),
        direction=RentaExpenseDirection.REFUND,
    )
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_financieros")],
        _context(),
        authority=pinned_operation_for_tests(),
    )

    observation = build_renta_deductible_expense_observation(
        fact, result, tax_year=_HORIZON - 1, authority=pinned_operation_for_tests()
    )

    assert observation.sign == -1
    assert observation.target_casilla_id == "0203"
    assert observation.gross_amount == Decimal("-35.00")
    assert observation.taxable_base == Decimal("-14.00")
    assert observation.iva_amount == Decimal("-21.00")
    assert observation.deductible_amount == Decimal("-14.00")
    assert observation.non_deductible_amount == Decimal("-21.00")


def test_unlinked_refund_is_rejected_before_it_can_enter_calculation() -> None:
    with pytest.raises(ValidationError, match="refund and reversal facts must be linked"):
        _fact(
            category=SpendingCategory.from_registry("gastos_financieros"),
            invoice_id=None,
            direction=RentaExpenseDirection.REFUND,
        )


def test_wholly_exempt_activity_joins_the_full_iva_amount_to_the_deductible_cost(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """A médico radiólogo's non-deductible input IVA becomes part of the gasto.

    AEAT Manual práctico de Renta 2024, Parte 1, Capítulo 7, caso práctico
    "determinación del rendimiento neto derivado de actividad profesional en
    estimación directa, modalidad simplificada" (extracted markdown
    L19807-L19965). The "Gastos" table lists "IVA soportado" as its own line,
    unchanged between "valores registrados" and "valores fiscales" (1.600 -> 1.600,
    L19900), and nota (7) (L19946-19947) states why: "Se deduce como gasto el IVA
    soportado por tratarse de una actividad exenta de este impuesto que no da
    derecho a deducir las cuotas soportadas." A radiólogo's clinical activity is
    exempt (LIVA art. 20.Uno.3.º), so it has NO right to deduct any of its input
    IVA: the whole 1.600 EUR is fiscally deductible cost, not the base alone.

    The 1.600 IVA figure is AEAT's own; the base is an arbitrary fixture amount
    (the manual aggregates a year of "gastos corrientes" into one IVA figure with
    no per-purchase base), so only the addition itself -- not this specific
    base+IVA total -- is checked against the manual.
    """
    fact = _fact(
        category=SpendingCategory.from_registry("material_oficina"),
        amount=Decimal("9600.00"),
        taxable_base=Decimal("8000.00"),
        iva_amount=Decimal("1600.00"),
    )

    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("material_oficina")],
        _context(iva_deduction_ratio=Decimal("0")),
        authority=pinned_operation_for_tests(),
    )

    assert result.status is RentaDeductibilityStatus.ELIGIBLE
    assert result.deductible_amount == Decimal("9600.00")
    assert result.non_deductible_amount == Decimal("0.00")


def test_prorrata_rationed_activity_joins_only_the_non_deductible_iva_share(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """A prorrata-general taxpayer joins only the non-recoverable IVA fraction.

    LIVA art. 104.Uno: under prorrata general a single percentage governs how
    much soportado is deductible; the rest is not recoverable through the IVA
    return and is PGC NRV 12.ª acquisition cost, same as the wholly-exempt case
    above but scaled by the non-deductible share instead of the whole cuota.
    """
    fact = _fact(
        category=SpendingCategory.from_registry("material_oficina"),
        amount=Decimal("1210.00"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
    )

    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("material_oficina")],
        _context(iva_deduction_ratio=Decimal("0.70")),
        authority=pinned_operation_for_tests(),
    )

    assert result.status is RentaDeductibilityStatus.ELIGIBLE
    # 30% of the 210.00 cuota (63.00) has no right to deduct and joins the cost.
    assert result.deductible_amount == Decimal("1063.00")
    assert result.non_deductible_amount == Decimal("147.00")


def test_full_deduction_right_and_unevaluated_ratio_both_leave_the_base_untouched(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """A ratio of 1 (full right to deduct) and the unset default agree with the historic base-only result."""
    fact = _fact(
        category=SpendingCategory.from_registry("material_oficina"),
        amount=Decimal("1210.00"),
        taxable_base=Decimal("1000.00"),
        iva_amount=Decimal("210.00"),
    )
    profile = category_profiles[SpendingCategory.from_registry("material_oficina")]

    full_right = evaluate_renta_deductibility(
        fact, profile, _context(iva_deduction_ratio=Decimal("1")), authority=pinned_operation_for_tests()
    )
    unevaluated = evaluate_renta_deductibility(fact, profile, _context(), authority=pinned_operation_for_tests())

    assert full_right.deductible_amount == Decimal("1000.00")
    assert unevaluated.deductible_amount == Decimal("1000.00")


def test_iva_deduction_ratio_is_inert_without_an_invoice_evidenced_base_split(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """A fact with no ``taxable_base``/``iva_amount`` split is unaffected by the ratio.

    ``gross_amount`` is already IVA-inclusive when no invoice evidence split it
    into a net base plus a cuota, so folding in a non-deductible IVA share would
    double-count: there is no separately-known ``iva_amount`` to fold.
    """
    fact = RentaDeductibleExpenseFact(
        transaction_id="a" * 64,
        catalogue_id="ledger-2025",
        operation_date=date(_HORIZON - 1, 3, 8),
        posting_date=date(_HORIZON - 1, 3, 9),
        gross_amount=Decimal("48.00"),
        category=SpendingCategory.from_registry("gastos_bancarios"),
        activity_key="main",
    )
    assert fact.taxable_base is None
    assert fact.iva_amount is None

    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
        _context(iva_deduction_ratio=Decimal("0")),
        authority=pinned_operation_for_tests(),
    )

    assert result.deductible_amount == Decimal("48.00")


def test_arrendamiento_vivienda_afecto_is_ineligible_until_user_ratio_exists(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """arrendamiento_vivienda_afecto is ineligible until the operator declares a ratio.

    It is the renter's parallel to amortizacion / ibi / comunidad
    vivienda_afecto (HOME_OFFICE_OWNERSHIP siblings): the raw affectación
    ratio must come from the operator, at no statutory multiplier. No
    registry value stands in for it.
    """
    fact = _fact(
        category=SpendingCategory.from_registry("arrendamiento_vivienda_afecto"),
        amount=Decimal("1000.00"),
        taxable_base=Decimal("979.00"),
        iva_amount=Decimal("21.00"),
    )

    missing = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("arrendamiento_vivienda_afecto")],
        _context(),
        authority=pinned_operation_for_tests(),
    )
    with_ratio = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("arrendamiento_vivienda_afecto")],
        _context(usage_ratios={SpendingCategory.from_registry("arrendamiento_vivienda_afecto"): Decimal("0.30")}),
        authority=pinned_operation_for_tests(),
    )

    assert missing.status is RentaDeductibilityStatus.INELIGIBLE
    assert missing.reason == "missing usage ratio"
    assert missing.deductible_amount == Decimal("0.00")

    assert with_ratio.status is RentaDeductibilityStatus.ELIGIBLE
    assert with_ratio.applied_ratio == Decimal("0.30")
    assert with_ratio.deductible_amount == Decimal("293.7000")
    assert with_ratio.non_deductible_amount == Decimal("706.3000")


def test_a_dwelling_ownership_expense_applies_the_ownership_share(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """DISCRIMINATING. A co-owner deducts by the affected area AND by the share of the dwelling owned.

    The Manual práctico de Renta 2025 states that the ownership expenses of a
    partly affected dwelling (amortización, IBI, comunidad) deduct "en proporción a
    la parte de la vivienda afectada al desarrollo de la actividad y a su
    porcentaje de titularidad en el inmueble referido". A half owner of a dwelling
    whose office is a quarter of it deducts one eighth.
    """
    category = SpendingCategory.from_registry("ibi_vivienda_afecto")
    fact = _fact(category=category, amount=Decimal("800.00"), taxable_base=Decimal("800.00"), iva_amount=Decimal("0"))
    ratios = {category: Decimal("0.25")}

    unknown_share = evaluate_renta_deductibility(
        fact, category_profiles[category], _context(usage_ratios=ratios), authority=pinned_operation_for_tests()
    )
    half_owner = evaluate_renta_deductibility(
        fact,
        category_profiles[category],
        _context(usage_ratios=ratios, ownership_share=Decimal("0.5")),
        authority=pinned_operation_for_tests(),
    )

    assert unknown_share.status is RentaDeductibilityStatus.INELIGIBLE
    assert unknown_share.refusal is RentaDeductibilityRefusal.MISSING_OWNERSHIP_SHARE
    assert unknown_share.deductible_amount == Decimal("0")
    assert half_owner.status is RentaDeductibilityStatus.ELIGIBLE
    assert half_owner.applied_ratio == Decimal("0.125")
    assert half_owner.deductible_amount == Decimal("100.00")


def test_statutory_annual_cap_limits_health_insurance_amount(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    fact = _fact(category=SpendingCategory.from_registry("seguros_salud_autonomo"), amount=Decimal("800.00"))

    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("seguros_salud_autonomo")],
        _context(statutory_cap_person_count=1),
        authority=pinned_operation_for_tests(),
    )

    assert result.status is RentaDeductibilityStatus.ELIGIBLE
    # One insured person and nothing declared about discapacidad: the ordinary limb
    # applies, which is what shipped before the higher limb existed. The lawful sum
    # over both limbs is covered in test_seguro_cap_sums_both_limbs.
    assert result.statutory_cap_applied == Decimal("500")
    assert result.deductible_amount == Decimal("500")
    assert result.non_deductible_amount == Decimal("300.00")


def test_a_dieta_row_claims_one_day_at_the_limit_without_an_overnight_stay(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    """A dieta is one day's meal; without a stated overnight stay the lower daily limit applies.

    RIRPF art. 9.A.3.a sets 26,67 EUR a day in Spain without an overnight stay and
    53,34 EUR with one. Nothing on a ledger row states the stay, so a row claims one
    day at the limit that needs no further condition. A caller that knows the days
    and the stay still selects them.
    """
    fact = _fact(category=SpendingCategory.from_registry("manutencion_dietas_nacional"), amount=Decimal("80.00"))
    profile = category_profiles[SpendingCategory.from_registry("manutencion_dietas_nacional")]

    one_day = evaluate_renta_deductibility(fact, profile, _context(), authority=pinned_operation_for_tests())
    two_days = evaluate_renta_deductibility(
        fact,
        profile,
        _context(statutory_cap_days=Decimal("2"), statutory_cap_variant_id="sin-pernocta"),
        authority=pinned_operation_for_tests(),
    )

    assert one_day.status is RentaDeductibilityStatus.ELIGIBLE
    assert one_day.statutory_cap_applied == Decimal("26.67")
    assert one_day.deductible_amount == Decimal("26.67")
    assert two_days.status is RentaDeductibilityStatus.ELIGIBLE
    assert two_days.statutory_cap_applied == Decimal("53.34")
    assert two_days.deductible_amount == Decimal("53.34")
    assert two_days.non_deductible_amount == Decimal("26.66")


def test_fixed_percentage_profiles_are_supported_by_the_evaluator(
    operation: PinnedAuthorityOperation,
) -> None:
    fact = _fact(
        category=SpendingCategory.from_registry("material_oficina"),
        amount=Decimal("200.00"),
        taxable_base=Decimal("179.00"),
        iva_amount=Decimal("21.00"),
    )
    profile = _profile(
        SpendingCategory.from_registry("material_oficina"),
        ProportionalityRule(
            kind=require_proportionality_kind("fixed_percentage", authority=operation),
            fixed_pct=Decimal("0.40"),
            citations=(_citation(),),
            notes=tr("Regla de porcentaje fijo."),
        ),
    )

    result = evaluate_renta_deductibility(fact, profile, _context(), authority=operation)

    assert result.status is RentaDeductibilityStatus.ELIGIBLE
    assert result.deductible_amount == Decimal("71.6000")
    assert result.non_deductible_amount == Decimal("128.4000")


@pytest.mark.parametrize(
    "year, expected", [(_HORIZON - 1, Decimal("75")), (_HORIZON, Decimal("100")), (_HORIZON - 2, None)]
)
def test_evaluator_uses_the_declared_cap_for_the_requested_year(
    operation: PinnedAuthorityOperation, year: int, expected: Decimal | None
) -> None:
    category = SpendingCategory.from_registry("material_oficina")
    profile = _profile(
        category,
        ProportionalityRule(
            kind=require_proportionality_kind("statutory_cap", authority=operation),
            statutory_cap_period=require_statutory_cap_period("year_per_person", authority=operation),
            statutory_cap_schedule=(
                StatutoryCapAmount(
                    value=Decimal("75"), valid_from=date(_HORIZON - 1, 1, 1), valid_to=date(_HORIZON - 1, 12, 31)
                ),
                StatutoryCapAmount(
                    value=Decimal("100"), valid_from=date(_HORIZON, 1, 1), valid_to=date(_HORIZON, 12, 31)
                ),
            ),
            citations=(_citation(),),
            notes=tr("Regla de prueba con límites anuales."),
        ),
    )

    result = evaluate_renta_deductibility(
        _fact(category=category, amount=Decimal("200")), profile, _context(profile_year=year), authority=operation
    )

    assert result.statutory_cap_applied == expected
    if expected is None:
        assert result.status is RentaDeductibilityStatus.INELIGIBLE
        assert result.deductible_amount == Decimal("0")
    else:
        assert result.status is RentaDeductibilityStatus.ELIGIBLE
        assert result.deductible_amount == expected


def test_non_deductible_profiles_cannot_become_observations(operation: PinnedAuthorityOperation) -> None:
    fact = _fact(category=SpendingCategory.from_registry("material_oficina"), amount=Decimal("200.00"))
    profile = _profile(
        SpendingCategory.from_registry("material_oficina"),
        ProportionalityRule(
            kind=require_proportionality_kind("non_deductible", authority=operation),
            citations=(_citation(),),
            notes=tr("Regla no deducible."),
        ),
    )

    result = evaluate_renta_deductibility(fact, profile, _context(), authority=operation)

    assert result.status is RentaDeductibilityStatus.INELIGIBLE
    with pytest.raises(RentaValidationError, match="ineligible deductibility result"):
        build_renta_deductible_expense_observation(fact, result, tax_year=_HORIZON - 1, authority=operation)


def test_exclusive_use_profiles_require_exclusive_business_use(operation: PinnedAuthorityOperation) -> None:
    """Exclusive use gates deductibility; it does not widen the basis to the gross.

    The fixture's 200.00 gross is a 179.00 base plus 21.00 of input IVA. That
    IVA is recovered as cuota soportada on Modelo 303, so it is not an IRPF
    gasto: the expected 179.00 is the fact's own IVA-exclusive base, which is
    what every sibling proportionality branch deducts. Asserting the gross here
    would claim the 21.00 twice.
    """
    fact = _fact(category=SpendingCategory.from_registry("material_oficina"), amount=Decimal("200.00"))
    profile = _profile(
        SpendingCategory.from_registry("material_oficina"),
        ProportionalityRule(
            kind=require_proportionality_kind("requires_exclusive_use", authority=operation),
            citations=(_citation(),),
            notes=tr("Regla que requiere afectacion exclusiva."),
        ),
    )

    missing = evaluate_renta_deductibility(fact, profile, _context(), authority=operation)
    confirmed = evaluate_renta_deductibility(
        fact.model_copy(update={"exclusive_business_use": True}), profile, _context(), authority=operation
    )

    assert missing.status is RentaDeductibilityStatus.INELIGIBLE
    assert missing.refusal is RentaDeductibilityRefusal.EXCLUSIVE_USE_REQUIRED
    assert confirmed.status is RentaDeductibilityStatus.ELIGIBLE
    assert confirmed.deductible_amount == fact.taxable_base == Decimal("179.00")
    # The 21.00 of input IVA stays out of the gasto rather than vanishing.
    assert confirmed.non_deductible_amount == Decimal("21.00")


@pytest.mark.parametrize("year", _supported_years())
def test_every_category_is_routed_or_left_to_the_activity_asset_register(
    operation: PinnedAuthorityOperation,
    year: int,
) -> None:
    """The first slice routes every category except the amortizable ones, which route nothing."""
    effective_date = date(year, 12, 31)
    catalogue = resolve_spending_category_catalogue(effective_date=effective_date, authority=operation)

    routing = renta_first_slice_expense_routing(effective_date=effective_date, authority=operation)

    assert catalogue.amortizable
    assert set(routing) == set(catalogue.categories) - set(catalogue.amortizable)
    assert not {category for category in routing if category in catalogue.amortizable}
    assert not {casilla for casilla in routing.values() if casilla in {"0208", "0227"}}


@pytest.mark.parametrize("category", ["hardware_amortizable", "mobiliario_amortizable", "amortizacion_vivienda_afecto"])
@pytest.mark.parametrize("year", _supported_years())
def test_an_amortizable_category_deducts_nothing_and_builds_no_observation(
    operation: PinnedAuthorityOperation,
    category: str,
    year: int,
) -> None:
    """A purchase, however small, is acquisition evidence: only the register deducts its amortization."""
    token = SpendingCategory.from_registry(category)
    profile = resolve_category_profiles(year, operation=operation)[token]
    fact = _fact(category=token, amount=Decimal("55.00")).model_copy(
        update={
            "operation_date": date(year, 3, 8),
            "invoice_issue_date": date(year, 3, 7),
            "posting_date": date(year, 3, 9),
            "payment_date": date(year, 3, 10),
        },
    )

    result = evaluate_renta_deductibility(fact, profile, _context(profile_year=year), authority=operation)

    assert profile.proportionality.kind.is_non_deductible
    assert result.status is RentaDeductibilityStatus.INELIGIBLE
    assert result.deductible_amount == Decimal("0")
    with pytest.raises(RentaValidationError, match="ineligible deductibility result"):
        build_renta_deductible_expense_observation(fact, result, tax_year=year, authority=operation)


def test_tax_year_mismatch_is_rejected_before_observation_creation(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
) -> None:
    fact = _fact(category=SpendingCategory.from_registry("asesoria_fiscal"), amount=Decimal("120.00"))
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("asesoria_fiscal")],
        _context(),
        authority=pinned_operation_for_tests(),
    )

    with pytest.raises(RentaValidationError, match="outside the requested tax year"):
        build_renta_deductible_expense_observation(
            fact, result, tax_year=_HORIZON - 2, authority=pinned_operation_for_tests()
        )


@pytest.mark.usefixtures("operation")
def test_category_normalization_accepts_closed_values_and_rejects_unknowns(operation: PinnedAuthorityOperation) -> None:
    assert normalize_spending_category("gastos_bancarios", authority=operation) == SpendingCategory.from_registry(
        "gastos_bancarios"
    )
    assert normalize_spending_category(
        SpendingCategory.from_registry("gastos_bancarios"), authority=operation
    ) == SpendingCategory.from_registry("gastos_bancarios")
    with pytest.raises(RegistryValidationError, match=r"SpendingCategory|not a valid|gastos_sin_catalogo"):
        normalize_spending_category("gastos_sin_catalogo", authority=operation)


def test_fact_model_rejects_boolean_and_float_amounts() -> None:
    payload = _fact(category=SpendingCategory.from_registry("asesoria_contable")).model_dump()
    payload["gross_amount"] = 100.0
    with pytest.raises(ValidationError, match=r"gross_amount|Decimal|decimal"):
        RentaDeductibleExpenseFact.model_validate(payload)


def test_result_model_rejects_mismatched_category_family(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
    operation: PinnedAuthorityOperation,
) -> None:
    fact = _fact(category=SpendingCategory.from_registry("gastos_bancarios"))
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
        _context(),
        authority=operation,
    )
    payload = result.model_dump()
    payload["category_family"] = SpendingCategoryFamily.PREMISES

    with outside_governed_fact_validation(), pytest.raises(RentaValidationError, match="category_family must match"):
        load_renta_deductibility_result(payload, authority=operation)


def test_observation_model_rejects_mismatched_first_slice_casilla(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
    operation: PinnedAuthorityOperation,
) -> None:
    fact = _fact(category=SpendingCategory.from_registry("gastos_bancarios"))
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
        _context(),
        authority=operation,
    )
    observation = build_renta_deductible_expense_observation(fact, result, tax_year=_HORIZON - 1, authority=operation)
    payload = observation.model_dump()
    payload["target_casilla_id"] = "0199"

    with outside_governed_fact_validation(), pytest.raises(RentaValidationError, match="target_casilla_id must match"):
        load_renta_deductible_expense_observation(payload, authority=operation)


def test_observation_model_rejects_legacy_target_casilla_key(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
    operation: PinnedAuthorityOperation,
) -> None:
    fact = _fact(category=SpendingCategory.from_registry("gastos_bancarios"))
    result = evaluate_renta_deductibility(
        fact,
        category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
        _context(),
        authority=operation,
    )
    observation = build_renta_deductible_expense_observation(fact, result, tax_year=_HORIZON - 1, authority=operation)
    payload = observation.model_dump()
    payload["target_casilla"] = payload.pop("target_casilla_id")

    with outside_governed_fact_validation(), pytest.raises(ValidationError) as exc_info:
        type(observation).model_validate(payload)

    detail = str(exc_info.value)
    assert "target_casilla_id" in detail
    assert "target_casilla" in detail


def test_renta_models_governed_boundaries_run_outside_ambient_scope(
    category_profiles: Mapping[SpendingCategory, CategoryProfile],
    operation: PinnedAuthorityOperation,
) -> None:
    """Explicit authority evaluates, validates, loads JSON, and rejects malformed modelo/None authority."""
    fact = _fact(category=SpendingCategory.from_registry("gastos_bancarios"))
    with outside_governed_fact_validation():
        assert normalize_spending_category("gastos_bancarios", authority=operation) == SpendingCategory.from_registry(
            "gastos_bancarios"
        )
        assert dict(resolve_region_category_profiles(_HORIZON - 1, authority=operation)) == {}
        assert renta_first_slice_expense_routing(effective_date=date(_HORIZON - 1, 3, 8), authority=operation)
        result = evaluate_renta_deductibility(
            fact,
            category_profiles[SpendingCategory.from_registry("gastos_bancarios")],
            _context(),
            authority=operation,
        )
        assert isinstance(result, RentaDeductibilityResult)
        assert validate_renta_deductibility_result(result, authority=operation) is result

        observation = build_renta_deductible_expense_observation(
            fact, result, tax_year=_HORIZON - 1, authority=operation
        )
        assert isinstance(observation, RentaDeductibleExpenseObservation)
        assert validate_renta_deductible_expense_observation(observation, authority=operation) is observation
        reloaded = load_renta_deductible_expense_observation(observation.model_dump(), authority=operation)
        assert reloaded == observation

        wrong_modelo = observation.model_copy(update={"modelo": "303"})
        with pytest.raises(RentaValidationError, match="modelo must equal"):
            validate_renta_deductible_expense_observation(wrong_modelo, authority=operation)

        with pytest.raises(InternalInvariantError, match="explicit GovernedFactSource"):
            observation.validate_governed_facts(cast(Any, None))
