"""Real-behavior tests for ``build_overview_explain``.

The ``applicable`` flag is derived from the three-axis taxpayer model
(see :mod:`.applicability`), not from the deadline engine. These
tests pin the verdict for a declared autónomo and assert the service
boundary refusals; the per-persona derivation matrix lives in
:mod:`.test_applicability`.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from cadrumo.domain.contribuyente.entity_type import EntityType
from cadrumo.domain.deadlines.models import IrpfIncomeCategory, IVARegime

from ....core.aggregation import ThirdPartyDeclarationRole
from ....core.calendar_shift import shift_by_calendar_years
from ....domain.calculations.registry.applicability_models import (
    ApplicabilityVerdict,
    ModeloApplicabilityExclusion,
    ModeloApplicabilityRule,
)
from ....domain.calculations.registry.applicability_payer_facts import PayerFactProjection
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.tests.authored_editions import latest_period_end
from ....domain.contribuyente.entity_type import LegalEntityForm
from ....domain.deadlines.models import (
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloEnrollment,
    ModeloIVAProfile,
    TaxpayerProfile,
)
from ....domain.deadlines.recargo import twelve_month_anniversary
from ....domain.retention.floor import retention_floor_years
from ..errors import OverviewExplainError
from ..explain import (
    OverviewExplain,
    applicability_profile_fact_keys,
    build_overview_explain,
    explain_out_of_plazo_warning,
)
from .calendar_test_support import profile as calendar_autonomo_profile

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]


def _undeclared_profile() -> TaxpayerProfile:
    """A profile with no taxpayer model declared at all."""

    return TaxpayerProfile(tax_id="X0001500M", iva_regime=IVARegime("GENERAL"))


def test_explain_returns_typed_envelope_for_applicable_modelo() -> None:
    """A modelo the autónomo's taxpayer model triggers yields
    applicable=True, an APPLICABLE verdict, and grounded legal_refs."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(calendar_autonomo_profile(), modelo="303", year=2026, operation=operation)

    assert isinstance(result, OverviewExplain)
    assert result.modelo == "303"
    assert result.year == 2026
    assert result.applicable is True
    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.rationale
    assert result.legal_refs  # applicability is registry-grounded.
    assert result.profile_facts["tax_id"] == "X0001500M"
    assert result.profile_facts["iva_regime"] == "GENERAL"
    assert result.profile_facts["entity_type"] == "natural_person"


def test_explain_rejects_blank_legal_ref_payload() -> None:
    """OverviewExplain keeps applicability grounding on the typed registry-id contract."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(calendar_autonomo_profile(), modelo="303", year=2026, operation=operation)
    payload = result.model_dump(mode="json")
    payload["legal_refs"] = [" "]

    with pytest.raises(ValidationError, match="legal_refs"):
        OverviewExplain.model_validate(payload)


def test_explain_refuses_unknown_modelo() -> None:
    """A modelo identifier the registry has no knowledge of surfaces as
    OverviewExplainError rather than an undeclared-profile case."""

    with bundled_indexed_authority().operation() as operation, pytest.raises(OverviewExplainError):
        build_overview_explain(calendar_autonomo_profile(), modelo="999999", year=2026, operation=operation)


def test_explain_refuses_blank_modelo() -> None:
    """A blank modelo identifier is refused at the service boundary."""

    with bundled_indexed_authority().operation() as operation, pytest.raises(OverviewExplainError) as excinfo:
        build_overview_explain(calendar_autonomo_profile(), modelo="  ", year=2026, operation=operation)
    assert excinfo.value.translated_message == "application.overview.explain.errors.modelo_blank"


def test_explain_profile_facts_surface_taxpayer_model_axes() -> None:
    """The profile_facts dict must include every taxpayer-model axis the
    applicability answer depends on, so the operator can audit them."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(calendar_autonomo_profile(), modelo="303", year=2026, operation=operation)

    for field in (
        "tax_id",
        "entity_type",
        "irpf_income_categories",
        "irpf_estimation_regime",
        "iva_regime",
        "has_employees",
    ):
        assert field in result.profile_facts, f"profile_facts missing {field}"
    # The income-category set is surfaced as a stable comma-joined token.
    assert result.profile_facts["irpf_income_categories"] == "actividad_economica"
    # Nested IVA sub-model facts must also be flattened.
    assert "iva.roi_enrolled" in result.profile_facts
    assert "iva.oss_enrolled" in result.profile_facts
    assert "iva.group_member_enrolled" in result.profile_facts
    assert "iva.group_dominant_entity_enrolled" in result.profile_facts


def test_explain_undeclared_profile_yields_incomplete_verdict() -> None:
    """An undeclared taxpayer model yields an explicit INCOMPLETE
    verdict — never a confident wrong obligation."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(_undeclared_profile(), modelo="130", year=2026, operation=operation)

    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert result.applicable is False
    # The rationale is the "declare your taxpayer type first" guidance, as
    # prose only: the remedy command travels as a typed recovery precondition.
    assert "tipo de contribuyente" in result.rationale
    assert "config profile edit" not in result.rationale
    # The verdict still carries grounding refs.
    assert result.legal_refs


def test_explain_degrades_gracefully_for_modelo_without_deadline_windows() -> None:
    """A known registry modelo with no deadline windows for the year
    still answers: the applicability verdict is derived from the
    taxpayer model and the scheduling rationale degrades to None.

    Modelo 100 (Renta) is a real registry modelo whose annual filing
    window is not registered for every year (registry-track gap R1).
    The applicability answer is unaffected — a natural person owes the
    Renta regardless of whether the deadline window is registered.
    """

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(calendar_autonomo_profile(), modelo="100", year=2026, operation=operation)

    assert isinstance(result, OverviewExplain)
    assert result.modelo == "100"
    # An autónomo is a natural person — Modelo 100 applies.
    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.applicable is True
    assert result.rationale
    # The scheduling rationale degrades to None when no window data exists.
    assert result.scheduling_rationale is None
    assert "tax_id" in result.profile_facts


def test_explain_historical_modelo_100_carries_out_of_plazo_warning() -> None:
    """A historical applicable return must say its voluntary filing window is closed.

    M100 for tax year 2022, evaluated in 2026, is still applicable for a
    natural person, but it is no longer an ordinary in-window filing. The warning
    is derived from the real registered Modelo 100 2022 deadline window.
    """

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(
            calendar_autonomo_profile(), modelo="100", year=2022, today=date(2026, 7, 7), operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.applicable is True
    assert result.out_of_plazo_warning is not None
    assert "out_of_plazo" in result.out_of_plazo_warning
    assert "voluntary filing window closed on 2023-" in result.out_of_plazo_warning
    assert "four-year LGT arts. 66-67 prescription horizon" in result.out_of_plazo_warning


def test_explain_historical_warning_uses_the_recargo_anniversary_with_its_inclusive_boundary() -> None:
    """Overview warning starts on the same legal anniversary that recargo resolves."""
    closes_on = date(2023, 6, 30)
    anniversary = twelve_month_anniversary(closes_on)

    with bundled_indexed_authority().operation() as operation:
        before = build_overview_explain(
            calendar_autonomo_profile(),
            modelo="100",
            year=2022,
            today=anniversary - timedelta(days=1),
            operation=operation,
        )
    with bundled_indexed_authority().operation() as operation:
        on_anniversary = build_overview_explain(
            calendar_autonomo_profile(), modelo="100", year=2022, today=anniversary, operation=operation
        )

    assert anniversary == date(2024, 6, 30)
    assert before.out_of_plazo_warning is None
    assert on_anniversary.out_of_plazo_warning is not None


def test_explain_historical_warning_uses_the_retention_prescription_boundary(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    closes_on = date(2023, 6, 30)
    floor_years = retention_floor_years(effective_date=date.today(), authority=authority_operation)
    prescription_boundary = shift_by_calendar_years(closes_on, floor_years)

    with bundled_indexed_authority().operation() as operation:
        on_boundary = build_overview_explain(
            calendar_autonomo_profile(), modelo="100", year=2022, today=prescription_boundary, operation=operation
        )
    with bundled_indexed_authority().operation() as operation:
        after_boundary = build_overview_explain(
            calendar_autonomo_profile(),
            modelo="100",
            year=2022,
            today=prescription_boundary + timedelta(days=1),
            operation=operation,
        )

    assert prescription_boundary == date(2027, 6, 30)
    assert "inside the ordinary four-year" in (on_boundary.out_of_plazo_warning or "")
    assert "after the ordinary four-year" in (after_boundary.out_of_plazo_warning or "")


def test_explain_recent_modelo_100_does_not_emit_out_of_plazo_warning() -> None:
    """A just-closed M100 window is not the historical stale-year case."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(
            calendar_autonomo_profile(), modelo="100", year=2025, today=date(2026, 7, 7), operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.out_of_plazo_warning is None


def test_explain_applicable_flag_matches_derived_verdict() -> None:
    """The applicable flag must equal the verdict-derived value: True
    only for an APPLICABLE verdict. explain and the operational views
    cannot diverge because both derive from the same rule table."""

    from ....domain.calculations.registry.applicability import derive_modelo_applicability

    profile = calendar_autonomo_profile()
    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(profile, modelo="303", year=2026, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        derived = derive_modelo_applicability(profile, "303", reference_date=latest_period_end(), operation=operation)

    assert result.applicable == derived.applicable
    assert result.verdict is derived.verdict


def test_explain_721_depends_on_crypto_abroad_threshold_fact() -> None:
    profile = TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("trabajo")}),
        iva_regime=IVARegime("GENERAL"),
        bienes_extranjero_above_threshold=False,
        monedas_virtuales_extranjero_above_threshold=True,
    )

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(profile, modelo="721", year=2024, operation=operation)

    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.applicable is True
    assert result.profile_facts["bienes_extranjero_above_threshold"] is False
    assert result.profile_facts["monedas_virtuales_extranjero_above_threshold"] is True


def test_out_of_plazo_warning_delegates_its_date_arithmetic() -> None:
    """DISCRIMINATING: the warning must reach the canonical date helpers.

    Both retired local helpers AGREED with their canonical replacements on
    every date the suite exercises -- `_add_years(x, 1)` matches
    `twelve_month_anniversary` away from the leap edge, and `_add_years(x, 4)`
    matches `shift_by_calendar_years` at four years everywhere. Re-inlining the
    retired arithmetic therefore leaves every outcome assertion in this module
    green (measured: 14 passed with the duplicate restored), so no assertion on
    the warning's TEXT or its boundaries can defend this consolidation.

    The compiled name references can. A restated implementation names its own
    local helper and neither canonical one.
    """
    referenced = explain_out_of_plazo_warning.__code__.co_names

    assert "twelve_month_anniversary" in referenced, (
        "the twelve-month boundary must come from domain.deadlines."
        f"twelve_month_anniversary; referenced names were {referenced}"
    )
    assert "shift_by_calendar_years" in referenced, (
        "the prescription boundary must come from core.calendar_shift."
        f"shift_by_calendar_years; referenced names were {referenced}"
    )
    assert "retention_floor_years" in referenced, (
        "the four-year horizon must be read from the grounded retention "
        f"constant, not written as a literal; referenced names were {referenced}"
    )


_SII_PAYER_FACT = PayerFactProjection(
    "iva_books_kept_through_sii",
    profile_keys=("iva.sii_enrolled", "iva.voluntary_sii_enrolled", "enrollment.large_company"),
    label="lleva los libros registro del IVA a través del SII",
    legal_refs=("rd-1065-2007:art-32",),
    three_state=True,
)


_THRESHOLD_PAYER_FACT = PayerFactProjection(
    "exceeds_third_party_threshold",
    profile_keys=("third_party_transactions_above_347_threshold",),
    label="supera el umbral de operaciones con terceros",
    legal_refs=("rd-1065-2007:art-31",),
    three_state=True,
)


def _rule_with(
    *exclusions: ModeloApplicabilityExclusion,
    required_payer_fact: PayerFactProjection | None = None,
) -> ModeloApplicabilityRule:
    return ModeloApplicabilityRule(
        modelo="347",
        applicable_entity_types=frozenset({EntityType.from_registry("legal_entity")}),
        required_payer_fact=required_payer_fact,
        applicable_reason="applies",
        not_applicable_reason="does not apply",
        exclusions=exclusions,
        legal_refs=("rd-1065-2007:art-31",),
    )


def _sii_exclusion() -> ModeloApplicabilityExclusion:
    return ModeloApplicabilityExclusion(
        id="sii",
        outcome=ApplicabilityVerdict.NOT_APPLICABLE,
        payer_fact=_SII_PAYER_FACT,
        reason="excluded",
        legal_refs=("rd-1065-2007:art-32",),
    )


def _collector_exclusion() -> ModeloApplicabilityExclusion:
    return ModeloApplicabilityExclusion(
        id="collector",
        outcome=ApplicabilityVerdict.INCOMPLETE,
        declaration_roles=frozenset({ThirdPartyDeclarationRole.from_registry("third_party_fee_collector")}),
        reason="undetermined",
        legal_refs=("rd-1065-2007:art-32",),
    )


def test_rule_fact_keys_include_what_only_an_exclusion_reads() -> None:
    """An exclusion's payer-fact keys and its role condition are inputs to the verdict."""

    rule = _rule_with(_sii_exclusion(), _collector_exclusion())

    assert applicability_profile_fact_keys(rule) == (
        "entity_type",
        "declaration_roles",
        "iva.sii_enrolled",
        "iva.voluntary_sii_enrolled",
        "enrollment.large_company",
    )


def test_rule_fact_keys_name_the_rules_gating_payer_facts_in_order() -> None:
    """The payer-fact block is the rule's own ``gating_payer_facts``, required first.

    One enumeration decides which facts gate a modelo. The explain payload and
    the cleared-fact notice both read it, so a fact an exclusion alone consults
    cannot appear in one surface and be missing from the other.
    """
    rule = _rule_with(_sii_exclusion(), required_payer_fact=_THRESHOLD_PAYER_FACT)

    assert rule.gating_payer_facts == (_THRESHOLD_PAYER_FACT, _SII_PAYER_FACT)
    assert applicability_profile_fact_keys(rule) == (
        "entity_type",
        "third_party_transactions_above_347_threshold",
        "iva.sii_enrolled",
        "iva.voluntary_sii_enrolled",
        "enrollment.large_company",
    )


def test_rule_fact_keys_without_exclusions_name_no_exclusion_inputs() -> None:
    keys = applicability_profile_fact_keys(_rule_with())

    assert keys == ("entity_type",)


def _sii_sociedad(**facts: object) -> TaxpayerProfile:
    return TaxpayerProfile.model_validate(
        {
            "tax_id": "B00015016",
            "entity_type": EntityType.from_registry("legal_entity"),
            "legal_entity_form": LegalEntityForm.from_registry("sl"),
            "iva_regime": IVARegime("GENERAL"),
            "third_party_transactions_above_347_threshold": True,
            "iva": ModeloIVAProfile(
                tax_territory=M303TaxTerritory.from_registry("COMMON_REGIME"),
                regime_composition=M303RegimeComposition.from_registry("GENERAL"),
                sii_enrolled=True,
                redeme_enrolled=False,
                cash_accounting_regime_enrolled=False,
                voluntary_sii_enrolled=False,
                hydrocarbon_deposit_advance_payment_deduction_entitled=False,
            ),
            # The large-company condition is one of the art. 71.3 triggers the
            # Modelo 347 exclusion reads, and it is three-state, so this
            # filer states it; a caller override still wins.
            "enrollment": ModeloEnrollment(large_company=False),
            **facts,
        },
    )


def test_explain_lists_the_facts_that_decide_347_for_an_sii_filer() -> None:
    """RGAT art. 32.e excludes SII filers; explain must show every flag that establishes it."""

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(_sii_sociedad(), modelo="347", year=2025, operation=operation)

    assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    assert result.profile_facts["iva.sii_enrolled"] is True
    assert result.profile_facts["iva.voluntary_sii_enrolled"] is False
    assert result.profile_facts["iva.redeme_enrolled"] is False
    assert result.profile_facts["enrollment.large_company"] is False
    assert result.profile_facts["declaration_roles"] == ""
    assert result.profile_facts["third_party_transactions_above_347_threshold"] is True


def test_explain_renders_declared_347_roles_as_tokens() -> None:
    profile = _sii_sociedad(
        declaration_roles=frozenset({ThirdPartyDeclarationRole.from_registry("third_party_fee_collector")}),
        enrollment=ModeloEnrollment(large_company=True),
    )

    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(profile, modelo="347", year=2025, operation=operation)

    assert result.profile_facts["declaration_roles"] == "third_party_fee_collector"
    assert result.profile_facts["enrollment.large_company"] is True


def test_explain_of_a_modelo_without_exclusions_omits_347_exclusion_inputs() -> None:
    with bundled_indexed_authority().operation() as operation:
        result = build_overview_explain(_sii_sociedad(), modelo="303", year=2025, operation=operation)

    assert "iva.sii_enrolled" not in result.profile_facts
    assert "declaration_roles" not in result.profile_facts
