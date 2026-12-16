"""Real-behaviour persona tests for the modelo-applicability engine.

Each test pins one operator persona and asserts the derived modelo
verdict. Expected modelo sets are taken from the taxpayer-type
applicability research grounding, not hand-invented:

* A pure landlord (capital inmobiliario only) → Modelo 100, NOT 130
  (research §1.1 — a pure landlord, the wrong-guidance defect).
* A salaried-only taxpayer → Modelo 100, no quarterly modelos
  (research §1.1 — rendimientos del trabajo).
* A pensioner → Modelo 100, no quarterly modelos (research §1.1 —
  pensión is a rendimiento del trabajo).
* An autónomo en estimación directa → 130 / 303 (research §1.1, §2.1 —
  the unchanged-by-design persona).
* A sociedad limitada → 200 / 202, NOT 100 / 130 (research §1.2).
* An attribution entity → ``attribution_pass_through`` for the cuota
  modelos 100 / 130 / 200 / 202 (it runs no IS and no IRPF cuota of
  its own) and ``applicable`` for its own informational Modelo 184
  (corporate-entity contract §2).
* An undeclared profile → ``incomplete`` with the undeclared rationale.
* A modelo with no seed rule → ``incomplete`` with the un-ruled
  rationale, distinct from the undeclared one even on a declared
  profile.

Every verdict is the real output of :func:`derive_modelo_applicability`
over a constructed profile, with no shortcut fixtures or circular assertions.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from cadrumo.domain.contribuyente.entity_type import EntityType, LegalEntityForm
from cadrumo.domain.deadlines.models import IrpfEstimationRegime, IrpfIncomeCategory, IVARegime

from ....domain.calculations.registry.applicability import (
    derive_modelo_applicability,
    derive_tax_route,
    iter_modelo_applicability_rules,
    taxpayer_model_is_declared,
)
from ....domain.calculations.registry.applicability_models import ApplicabilityVerdict
from ....domain.calculations.registry.applicability_routes import TaxRoute
from ....domain.calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority
from ....domain.calculations.registry.errors import RegistryFailureClassification, RegistryFailureCondition
from ....domain.calculations.registry.tests.authored_editions import latest_period_end
from ....domain.contribuyente.renta_codes import FiscalResidency
from ....domain.deadlines.models import (
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloEnrollment,
    ModeloIVAProfile,
    TaxpayerProfile,
)
from .calendar_test_support import profile as calendar_autonomo

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("authority_operation")]

_ProfileFactory = Callable[[], TaxpayerProfile]


# ---------------------------------------------------------------------
# Persona fixtures — each is a declared three-axis taxpayer model.
# ---------------------------------------------------------------------


def _landlord() -> TaxpayerProfile:
    """A pure landlord: rendimientos del capital inmobiliario only."""

    return TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("capital_inmobiliario")}),
        iva_regime=IVARegime("EXENTO"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _salaried_only() -> TaxpayerProfile:
    """A salaried-only taxpayer: rendimientos del trabajo only."""

    return TaxpayerProfile(
        tax_id="Y0001501C",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("trabajo")}),
        iva_regime=IVARegime("EXENTO"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _pensioner() -> TaxpayerProfile:
    """A pensioner: pensión only (a rendimiento del trabajo)."""

    return TaxpayerProfile(
        tax_id="Z0001502N",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("pension")}),
        iva_regime=IVARegime("EXENTO"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _sociedad_limitada() -> TaxpayerProfile:
    """A sociedad limitada: an Impuesto sobre Sociedades contribuyente."""

    return TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _undeclared() -> TaxpayerProfile:
    """A profile with no taxpayer model declared at all."""

    return TaxpayerProfile(tax_id="C0001503B", iva_regime=IVARegime("GENERAL"))


def _iva_block_without_sii() -> ModeloIVAProfile:
    """A declared IVA block outside the SII, the answer Modelo 347's exclusion reads."""

    return ModeloIVAProfile(
        tax_territory=M303TaxTerritory.from_registry("COMMON_REGIME"),
        regime_composition=M303RegimeComposition.from_registry("GENERAL"),
        redeme_enrolled=False,
        cash_accounting_regime_enrolled=False,
        voluntary_sii_enrolled=False,
        hydrocarbon_deposit_advance_payment_deduction_entitled=False,
        roi_enrolled=False,
        oss_enrolled=False,
        sii_enrolled=False,
        group_member_enrolled=False,
        group_dominant_entity_enrolled=False,
        intracommunity_operations_exceed_50000_eur=False,
    )


_OUTSIDE_SII_ENROLLMENT = ModeloEnrollment(large_company=False)
"""The censo half of the answer Modelo 347's SII exclusion reads.

RIVA art. 71.3.1 makes the volumen de operaciones one of the triggers that
puts a taxpayer on the mandatory SII, so a profile declared outside the SII
has to state it: unanswered, the derived fact stays undeclared and the
exclusion cannot be settled either way.
"""


def _attribution_entity() -> TaxpayerProfile:
    """An attribution entity: comunidad de bienes / sociedad civil.

    A third entity type — neither persona física nor entidad jurídica —
    under the régimen de atribución de rentas.
    """

    return TaxpayerProfile(
        tax_id="E00015008",
        entity_type=EntityType.from_registry("attribution_entity"),
        iva_regime=IVARegime("GENERAL"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


# ---------------------------------------------------------------------
# Landlord — Modelo 100, NOT 130 (wrong-guidance defect closed)
# ---------------------------------------------------------------------


def test_core_personas_route_to_expected_modelo_verdicts() -> None:
    """Core personas map to their expected Renta, IVA, and corporate modelo verdicts."""

    cases = (
        ("landlord-m100", _landlord, "100", ApplicabilityVerdict.APPLICABLE, True, None),
        ("landlord-m130", _landlord, "130", ApplicabilityVerdict.NOT_APPLICABLE, False, "actividades económicas"),
        ("landlord-m303", _landlord, "303", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("landlord-m200", _landlord, "200", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("landlord-m202", _landlord, "202", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("salaried-m100", _salaried_only, "100", ApplicabilityVerdict.APPLICABLE, True, None),
        ("salaried-m130", _salaried_only, "130", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("salaried-m303", _salaried_only, "303", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("salaried-m200", _salaried_only, "200", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("salaried-m202", _salaried_only, "202", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("pensioner-m100", _pensioner, "100", ApplicabilityVerdict.APPLICABLE, True, None),
        ("pensioner-m130", _pensioner, "130", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("pensioner-m303", _pensioner, "303", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("pensioner-m200", _pensioner, "200", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("pensioner-m202", _pensioner, "202", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("autonomo-m100", calendar_autonomo, "100", ApplicabilityVerdict.APPLICABLE, True, None),
        ("autonomo-m130", calendar_autonomo, "130", ApplicabilityVerdict.APPLICABLE, True, None),
        ("autonomo-m303", calendar_autonomo, "303", ApplicabilityVerdict.APPLICABLE, True, None),
        ("autonomo-m200", calendar_autonomo, "200", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("autonomo-m202", calendar_autonomo, "202", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("sl-m100", _sociedad_limitada, "100", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("sl-m130", _sociedad_limitada, "130", ApplicabilityVerdict.NOT_APPLICABLE, False, None),
        ("sl-m200", _sociedad_limitada, "200", ApplicabilityVerdict.APPLICABLE, True, None),
        ("sl-m202", _sociedad_limitada, "202", ApplicabilityVerdict.INCOMPLETE, False, "cifra de negocios"),
        ("sl-m303", _sociedad_limitada, "303", ApplicabilityVerdict.APPLICABLE, True, None),
    )

    for case_id, profile_factory, modelo, expected_verdict, expected_applicable, reason_fragment in cases:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile_factory(), modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is expected_verdict, case_id
        assert result.applicable is expected_applicable, case_id
        if expected_applicable:
            assert result.legal_refs, case_id
        if reason_fragment is not None:
            assert reason_fragment in result.reason, case_id


# ---------------------------------------------------------------------
# Undeclared profile — incomplete (the safe default)
# ---------------------------------------------------------------------


def test_undeclared_profile_is_not_declared(authority_operation: PinnedAuthorityOperation) -> None:
    """The taxpayer-model declared check is False for an undeclared profile."""

    assert taxpayer_model_is_declared(_undeclared(), authority=authority_operation) is False
    assert taxpayer_model_is_declared(calendar_autonomo(), authority=authority_operation) is True
    assert taxpayer_model_is_declared(_sociedad_limitada(), authority=authority_operation) is True


def test_undeclared_profile_yields_incomplete_for_every_modelo() -> None:
    """An undeclared taxpayer model yields an explicit incomplete
    verdict — never a confident wrong obligation, never the autónomo
    guess."""

    profile = _undeclared()
    for modelo in ("100", "130", "303", "200", "202"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.INCOMPLETE, modelo
        assert result.applicable is False
        assert "tipo de contribuyente" in result.reason
        assert "config profile edit" not in result.reason
        # The remedy travels as the typed failure the application projects
        # into a recovery action; the profile declared no entity type either.
        assert result.failure == RegistryFailureClassification(
            condition=RegistryFailureCondition.TAXPAYER_MODEL_DECLARED,
            facts={"modelo": modelo, "taxpayer_model_declared": False, "entity_type_declared": False},
        ), modelo


def test_natural_person_without_income_categories_is_incomplete(authority_operation: PinnedAuthorityOperation) -> None:
    """A natural person who declared no income category is undeclared:
    the engine cannot tell a landlord from an autónomo, so it refuses
    to guess rather than defaulting to autónomo."""

    profile = TaxpayerProfile(
        tax_id="D0001500H",
        entity_type=EntityType.from_registry("natural_person"),
        iva_regime=IVARegime("GENERAL"),
    )
    assert taxpayer_model_is_declared(profile, authority=authority_operation) is False
    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(profile, "130", reference_date=latest_period_end(), operation=operation)
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE


def _an_unruled_modelo(operation: PinnedAuthorityOperation) -> str:
    """Return a modelo the engine has no applicability rule for, chosen at run time.

    This was hardcoded as Modelo 232, and it rotted: 232's rule was authored in
    the registry and enrolled, so the test asserting the UN-RULED path began
    asserting it against a ruled modelo. The subject here is the un-ruled
    rationale, not any particular modelo, so the subject is selected from what
    the engine actually reports and cannot go stale the same way.
    """
    ruled = {rule.modelo for rule in iter_modelo_applicability_rules(operation=operation)}
    unruled = sorted(modelo_id for modelo_id in operation.modelo_ids() if modelo_id not in ruled)
    assert unruled, (
        "every modelo now carries an applicability rule, so the un-ruled rationale is "
        "unreachable and these two tests should be retired along with it"
    )
    return unruled[0]


def test_modelo_without_seed_rule_is_incomplete(authority_operation: PinnedAuthorityOperation) -> None:
    """A modelo outside the rule set has no derived rule yet.

    It reports incomplete -- the deferred expansion completes coverage -- rather
    than a confident guess.
    """

    result = derive_modelo_applicability(
        calendar_autonomo(),
        _an_unruled_modelo(authority_operation),
        reference_date=latest_period_end(),
        operation=authority_operation,
    )
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert "todavía no se ha derivado una regla de aplicabilidad" in result.reason


# ---------------------------------------------------------------------
# INCOMPLETE rationale split — un-ruled modelo vs undeclared profile
# ---------------------------------------------------------------------


def test_unruled_modelo_on_declared_profile_uses_unruled_reason(authority_operation: PinnedAuthorityOperation) -> None:
    """A fully declared profile asking about an un-ruled modelo gets the
    *un-ruled* rationale — a statement about rule coverage, not a wrong
    instruction to declare the taxpayer type the operator has already
    declared."""

    profile = _landlord()
    assert taxpayer_model_is_declared(profile, authority=authority_operation) is True

    result = derive_modelo_applicability(
        profile,
        _an_unruled_modelo(authority_operation),
        reference_date=latest_period_end(),
        operation=authority_operation,
    )
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert "todavía no se ha derivado una regla de aplicabilidad" in result.reason
    # The un-ruled rationale must NOT tell a declared operator to
    # declare their taxpayer type.
    assert "no está declarado" not in result.reason
    assert "config profile edit" not in result.reason
    # Missing rule coverage is not an operator-recoverable taxpayer failure.
    assert result.failure is None
    assert result.legal_refs


def test_unruled_modelo_reason_differs_from_undeclared_reason() -> None:
    """The two INCOMPLETE causes carry structurally distinct prose."""

    with bundled_indexed_authority().operation() as operation:
        unruled = derive_modelo_applicability(
            calendar_autonomo(), "232", reference_date=latest_period_end(), operation=operation
        )
    with bundled_indexed_authority().operation() as operation:
        undeclared = derive_modelo_applicability(
            _undeclared(), "100", reference_date=latest_period_end(), operation=operation
        )
    assert unruled.reason != undeclared.reason


def test_undeclared_profile_still_uses_undeclared_reason() -> None:
    """The undeclared-taxpayer path keeps the 'declare your taxpayer
    type first' rationale — that guidance is correct when the profile
    itself is incomplete. The rationale is prose only: the remedy command
    travels as a typed recovery precondition, never inside the reason."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _undeclared(), "100", reference_date=latest_period_end(), operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert "tipo de contribuyente" in result.reason
    assert "config profile edit" not in result.reason
    assert result.failure == RegistryFailureClassification(
        condition=RegistryFailureCondition.TAXPAYER_MODEL_DECLARED,
        facts={"modelo": "100", "taxpayer_model_declared": False, "entity_type_declared": False},
    )


def test_natural_person_no_income_categories_uses_undeclared_reason() -> None:
    """A natural person with a category-gated modelo but no declared
    income category is an undeclared taxpayer model — it keeps the
    undeclared rationale, not the un-ruled one."""

    profile = TaxpayerProfile(
        tax_id="F0001500H",
        entity_type=EntityType.from_registry("natural_person"),
        iva_regime=IVARegime("GENERAL"),
    )
    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(profile, "130", reference_date=latest_period_end(), operation=operation)
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    with bundled_indexed_authority().operation() as operation:
        assert (
            result.reason
            == derive_modelo_applicability(
                _undeclared(), "100", reference_date=latest_period_end(), operation=operation
            ).reason
        )
    # Same failed condition, but the entity type IS declared: the fact that
    # distinguishes this case from a fully undeclared profile survives.
    assert result.failure == RegistryFailureClassification(
        condition=RegistryFailureCondition.TAXPAYER_MODEL_DECLARED,
        facts={"modelo": "130", "taxpayer_model_declared": False, "entity_type_declared": True},
    )


# ---------------------------------------------------------------------
# not_applicable rationale — entity-type-neutral wording
# ---------------------------------------------------------------------


def test_attribution_entity_cuota_modelos_are_pass_through() -> None:
    """An attribution entity asked about a cuota self-assessment
    (Modelo 100 / 130 / 200 / 202) gets the ATTRIBUTION_PASS_THROUGH
    verdict — it runs no IS and no IRPF cuota of its own. This is the
    honest answer to 'what is my cuota': none, the income is taxed in
    the members' returns (corporate-entity contract §2)."""

    profile = _attribution_entity()
    for modelo in ("100", "130", "200", "202"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.ATTRIBUTION_PASS_THROUGH, modelo
        # A pass-through verdict is not an applicable obligation.
        assert result.applicable is False, modelo


def test_attribution_entity_pass_through_reason_is_honest() -> None:
    """The pass-through rationale states the entity runs no cuota of its
    own and the income is taxed in the members' returns — not a generic
    'modelo does not apply' line."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _attribution_entity(), "200", reference_date=latest_period_end(), operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.ATTRIBUTION_PASS_THROUGH
    assert "atribución de rentas" in result.reason
    assert "cada miembro" in result.reason
    # The pass-through verdict is grounded in the LIRPF attribution
    # articles, not the modelo-specific IS / IRPF refs.
    assert result.legal_refs == ("ley-35-2006:art-86", "ley-35-2006:art-87")


def test_attribution_entity_owes_modelo_184() -> None:
    """Modelo 184 (declaración informativa de atribución de rentas) is
    the attribution entity's OWN obligation — applicable, not a
    pass-through (corporate-entity contract §2)."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _attribution_entity(), "184", reference_date=latest_period_end(), operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.APPLICABLE
    assert result.applicable is True
    assert result.legal_refs


def test_non_attribution_entities_do_not_owe_modelo_184() -> None:
    """Modelo 184 is the attribution entity's own obligation only."""

    for case_id, profile_factory in (("natural-person", _landlord), ("legal-entity", _sociedad_limitada)):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile_factory(), "184", reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE, case_id
        assert result.applicable is False, case_id


def test_attribution_entity_modelo_100_reason_not_persona_fisica() -> None:
    """The Modelo 100 pass-through rationale for an attribution entity
    must not mislabel it a persona física or an entidad jurídica."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _attribution_entity(), "100", reference_date=latest_period_end(), operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.ATTRIBUTION_PASS_THROUGH
    assert "persona física" not in result.reason
    assert "entidad jurídica" not in result.reason


# ---------------------------------------------------------------------
# Tax-routing contract — entity_type selects the tax (contract §4)
# ---------------------------------------------------------------------


_TAX_ROUTE_CASES: tuple[tuple[str, _ProfileFactory, TaxRoute], ...] = (
    ("landlord-irpf", _landlord, TaxRoute.IRPF),
    ("autonomo-irpf", calendar_autonomo, TaxRoute.IRPF),
    ("legal-entity-is", _sociedad_limitada, TaxRoute.IMPUESTO_SOCIEDADES),
    ("attribution-pass-through", _attribution_entity, TaxRoute.ATTRIBUTION_PASS_THROUGH),
    ("undeclared", _undeclared, TaxRoute.INCOMPLETE),
)


def test_entity_type_routes_to_expected_tax_branch(authority_operation: PinnedAuthorityOperation) -> None:
    """The entity-type axis selects the tax route and never defaults a tax."""

    for case_id, profile_factory, expected_route in _TAX_ROUTE_CASES:
        assert derive_tax_route(profile_factory(), authority=authority_operation) is expected_route, case_id


def test_no_seed_not_applicable_reason_asserts_excluded_taxpayer_type() -> None:
    """No seed rule's not-applicable rationale may positively assert
    what *other* entity type the excluded taxpayer is — an attribution
    entity is a third type that any such assertion would mislabel."""

    forbidden = (
        "Una persona física tributa",
        "Una entidad jurídica tributa",
    )
    with bundled_indexed_authority().operation() as operation:
        for rule in iter_modelo_applicability_rules(operation=operation):
            for phrase in forbidden:
                assert phrase not in rule.not_applicable_reason, rule.modelo


# ---------------------------------------------------------------------
# Core modelo set — estimación-regime split (Modelo 130 vs 131)
# ---------------------------------------------------------------------


def _autonomo_objetiva() -> TaxpayerProfile:
    """An autónomo en estimación objetiva (módulos)."""

    return TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva"),
        iva_regime=IVARegime("SIMPLIFICADO"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def _autonomo_simplificada() -> TaxpayerProfile:
    """An autónomo en estimación directa simplificada."""

    return TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_simplificada"),
        iva_regime=IVARegime("GENERAL"),
        # RIRPF arts. 109.2 to 109.4 is a three-state fact: this autónomo states that the
        # 70 per cent coverage exception does not hold, which is what leaves the
        # pago fraccionado due. Unanswered, Modelo 130 is INCOMPLETE, not due.
        art109_activity_income_withholding_ge_70pct=False,
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )


def test_pago_fraccionado_regime_matrix_routes_modelos_130_and_131() -> None:
    """M130/M131 stay mutually exclusive by estimation regime and taxpayer route."""

    undeclared_regime_profile = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        iva_regime=IVARegime("GENERAL"),
        art109_activity_income_withholding_ge_70pct=False,
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )
    modulos_general_profile = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        iva_regime=IVARegime("GENERAL"),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("objetiva"),
        fiscal_residency=FiscalResidency.from_registry("resident_irpf"),
    )
    assert undeclared_regime_profile.irpf_estimation_regime is None
    assert modulos_general_profile.irpf_estimation_regime == IrpfEstimationRegime.from_registry("objetiva")

    cases = (
        ("objetiva-m130", _autonomo_objetiva(), "130", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("objetiva-m131", _autonomo_objetiva(), "131", ApplicabilityVerdict.APPLICABLE, True),
        ("directa-normal-m130", calendar_autonomo(), "130", ApplicabilityVerdict.APPLICABLE, True),
        ("directa-normal-m131", calendar_autonomo(), "131", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("directa-simplificada-m130", _autonomo_simplificada(), "130", ApplicabilityVerdict.APPLICABLE, True),
        ("directa-simplificada-m131", _autonomo_simplificada(), "131", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("undeclared-regime-m130", undeclared_regime_profile, "130", ApplicabilityVerdict.INCOMPLETE, False),
        ("undeclared-regime-m131", undeclared_regime_profile, "131", ApplicabilityVerdict.INCOMPLETE, False),
        ("modulos-general-m130", modulos_general_profile, "130", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("modulos-general-m131", modulos_general_profile, "131", ApplicabilityVerdict.APPLICABLE, True),
        ("landlord-m131", _landlord(), "131", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("sl-m130", _sociedad_limitada(), "130", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("sl-m131", _sociedad_limitada(), "131", ApplicabilityVerdict.NOT_APPLICABLE, False),
        ("attribution-m131", _attribution_entity(), "131", ApplicabilityVerdict.ATTRIBUTION_PASS_THROUGH, False),
    )

    for case_id, profile, modelo, expected_verdict, expected_applicable in cases:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is expected_verdict, case_id
        assert result.applicable is expected_applicable, case_id


# ---------------------------------------------------------------------
# Core modelo set — Modelo 390 (annual IVA companion to 303)
# ---------------------------------------------------------------------


_MODELO_390_CASES: tuple[tuple[str, _ProfileFactory, ApplicabilityVerdict, bool], ...] = (
    ("autonomo", calendar_autonomo, ApplicabilityVerdict.APPLICABLE, True),
    ("legal-entity", _sociedad_limitada, ApplicabilityVerdict.APPLICABLE, True),
    ("attribution-entity", _attribution_entity, ApplicabilityVerdict.APPLICABLE, True),
    ("landlord", _landlord, ApplicabilityVerdict.NOT_APPLICABLE, False),
)


def test_modelo_390_follows_iva_subject_activity_gate() -> None:
    """Modelo 390 follows the annual IVA-summary gate for each core persona."""

    for case_id, profile_factory, expected_verdict, expected_applicable in _MODELO_390_CASES:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile_factory(), "390", reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is expected_verdict, case_id
        assert result.applicable is expected_applicable, case_id


def test_modelo_390_tracks_modelo_303_verdict() -> None:
    """Modelo 390 is the annual companion to Modelo 303: the two carry
    the same applicability gate for every core persona."""

    for profile in (_landlord(), _salaried_only(), calendar_autonomo(), _sociedad_limitada(), _attribution_entity()):
        with bundled_indexed_authority().operation() as operation:
            m303 = derive_modelo_applicability(profile, "303", reference_date=latest_period_end(), operation=operation)
        with bundled_indexed_authority().operation() as operation:
            m390 = derive_modelo_applicability(profile, "390", reference_date=latest_period_end(), operation=operation)
        assert m303.verdict is m390.verdict, profile.tax_id


# ---------------------------------------------------------------------
# Core modelo set — payer-fact modelos (111 / 115 / 190 / 180 / 349 / 347)
# ---------------------------------------------------------------------


def test_payer_fact_modelos_apply_when_required_fact_is_declared() -> None:
    """Payer-fact modelos apply when their specific taxpayer fact is positively declared."""

    m123_legal_refs = (
        "ley-35-2006:art-25",
        "ley-35-2006:art-99",
        "orden-eha-3435-2007:anexo-ii",
        "orden-hac-56-2024:art-1",
        "rd-439-2007:art-108",
        "rd-439-2007:art-90",
        "ley-35-2006:art-101",
    )
    autonomo_pays_salaries = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        has_employees=True,
    )
    autonomo_pays_rent = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        pays_rent_with_retencion=True,
    )
    autonomo_above_347_threshold = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        third_party_transactions_above_347_threshold=True,
        iva=_iva_block_without_sii(),
        enrollment=_OUTSIDE_SII_ENROLLMENT,
    )
    legal_entity_pays_professionals = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        pays_professionals_with_retencion=True,
    )
    legal_entity_pays_capital_income = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        pays_capital_income_with_retencion=True,
    )
    legal_entity_intracommunity = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        does_intracomunitario=True,
    )
    cases = (
        ("m111-salaries", autonomo_pays_salaries, "111", None),
        ("m111-professionals", legal_entity_pays_professionals, "111", None),
        ("m115-rent", autonomo_pays_rent, "115", None),
        ("m123-capital-income", legal_entity_pays_capital_income, "123", m123_legal_refs),
        ("m349-intracommunity", legal_entity_intracommunity, "349", None),
        ("m347-third-party-threshold", autonomo_above_347_threshold, "347", None),
    )

    for case_id, profile, modelo, expected_legal_refs in cases:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.APPLICABLE, case_id
        assert result.applicable is True, case_id
        if expected_legal_refs is not None:
            assert result.legal_refs == expected_legal_refs, case_id


_UNANSWERED_PAYER_FACTS: dict[str, None] = {
    "has_employees": None,
    "pays_professionals_with_retencion": None,
    "pays_rent_with_retencion": None,
    "does_intracomunitario": None,
}


def _autonomo_unanswered_payer_facts() -> TaxpayerProfile:
    """The shared autónomo with the four payer questions left unanswered."""

    return calendar_autonomo().model_copy(update=_UNANSWERED_PAYER_FACTS)


def test_modelo_111_incomplete_when_payer_fact_not_declared() -> None:
    """When the taxpayer has not answered whether they pay withheld
    income, Modelo 111 is INCOMPLETE: an unanswered question is not a no."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _autonomo_unanswered_payer_facts(), "111", reference_date=latest_period_end(), operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert "depende de un hecho que el perfil no expresa con certeza" in result.reason
    # The undetermined rationale must not tell a declared operator to
    # declare their taxpayer type — the taxpayer model IS declared.
    assert "config profile edit" not in result.reason
    # Only the taxpayer can answer the payer fact, so no taxpayer-model
    # failure is classified for recovery.
    assert result.failure is None


def test_modelo_190_tracks_modelo_111_payer_fact() -> None:
    """Modelo 190 is the annual companion to Modelo 111: both gate on
    the same withholding-payer fact and carry the same verdict."""

    paying = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=EntityType.from_registry("natural_person"),
        irpf_income_categories=frozenset({IrpfIncomeCategory.from_registry("actividad_economica")}),
        irpf_estimation_regime=IrpfEstimationRegime.from_registry("directa_normal"),
        iva_regime=IVARegime("GENERAL"),
        has_employees=True,
    )
    attribution_paying = _attribution_entity().model_copy(update={"has_employees": True})
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            paying, "190", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            attribution_paying, "190", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            _autonomo_unanswered_payer_facts(), "190", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.INCOMPLETE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            _attribution_entity(), "190", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.INCOMPLETE)


def test_payer_fact_modelos_are_incomplete_when_required_fact_not_declared() -> None:
    """Payer-fact modelos stay INCOMPLETE when their specific fact is not declared."""

    # The shared autónomo answers the Modelo 347 question with a declared "no";
    # this case needs it unanswered.
    undeclared = _autonomo_unanswered_payer_facts().model_copy(
        update={"third_party_transactions_above_347_threshold": None},
    )
    for modelo in ("115", "123", "349", "347"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                undeclared, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.INCOMPLETE, modelo


def test_a_stated_no_to_each_payer_question_makes_its_modelos_not_applicable() -> None:
    """A declared no is an answer: 111/190 (withholding on pay), 115/180 (rent) and 349 (intra-EU)
    are NOT_APPLICABLE when the profile states the matching fact is false."""

    stated_no = calendar_autonomo()
    for modelo in ("111", "190", "115", "349"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                stated_no, modelo, reference_date=latest_period_end(), operation=operation
            )
        assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE, modelo


def test_one_stated_no_does_not_settle_a_withholding_fact_with_an_unanswered_half() -> None:
    """111 reads employees and professionals together: a no to one and silence on the other stays open,
    and a yes to either decides it."""

    base = _autonomo_unanswered_payer_facts()
    half_answered = base.model_copy(update={"has_employees": False})
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                half_answered, "111", reference_date=latest_period_end(), operation=operation
            ).verdict
            is ApplicabilityVerdict.INCOMPLETE
        )
    professionals = half_answered.model_copy(update={"pays_professionals_with_retencion": True})
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                professionals, "111", reference_date=latest_period_end(), operation=operation
            ).verdict
            is ApplicabilityVerdict.APPLICABLE
        )


def test_a_stated_yes_to_each_payer_question_makes_its_modelos_applicable() -> None:
    """Each fact's yes still decides its modelo, whatever the other answers say."""

    for modelo, fact in (
        ("115", "pays_rent_with_retencion"),
        ("349", "does_intracomunitario"),
        ("111", "has_employees"),
    ):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                calendar_autonomo().model_copy(update={fact: True}),
                modelo,
                reference_date=latest_period_end(),
                operation=operation,
            )
        assert result.verdict is ApplicabilityVerdict.APPLICABLE, modelo


def test_modelo_180_tracks_modelo_115_payer_fact() -> None:
    """Modelo 180 is the annual companion to Modelo 115: same rent
    payer fact, same verdict."""

    paying = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=EntityType.from_registry("legal_entity"),
        legal_entity_form=LegalEntityForm.from_registry("sl"),
        iva_regime=IVARegime("GENERAL"),
        pays_rent_with_retencion=True,
    )
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            paying, "180", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            _sociedad_limitada(), "180", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.INCOMPLETE)
    stated_no = _sociedad_limitada().model_copy(update={"pays_rent_with_retencion": False})
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            stated_no, "180", reference_date=latest_period_end(), operation=operation
        ).verdict is (ApplicabilityVerdict.NOT_APPLICABLE)


def test_attribution_entity_with_required_fact_owes_fact_gated_modelos() -> None:
    """Attribution entities can owe payer/informative modelos for their own facts."""

    cases = (
        ("115", {"pays_rent_with_retencion": True}),
        ("180", {"pays_rent_with_retencion": True}),
        ("123", {"pays_capital_income_with_retencion": True}),
        ("349", {"does_intracomunitario": True}),
        (
            "347",
            {
                "third_party_transactions_above_347_threshold": True,
                "iva": _iva_block_without_sii(),
                "enrollment": _OUTSIDE_SII_ENROLLMENT,
            },
        ),
    )

    for modelo, payer_fact_update in cases:
        profile = _attribution_entity().model_copy(update=payer_fact_update)

        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=operation
            )

        assert result.verdict is ApplicabilityVerdict.APPLICABLE, modelo


def test_attribution_entity_without_required_fact_is_incomplete_for_fact_gated_modelos() -> None:
    """Undeclared payer/trade facts stay INCOMPLETE for attribution entities."""

    for modelo in ("115", "180", "123", "349", "347"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                _attribution_entity(), modelo, reference_date=latest_period_end(), operation=operation
            )

        assert result.verdict is ApplicabilityVerdict.INCOMPLETE, modelo


def test_undetermined_reason_distinct_from_undeclared_and_unruled() -> None:
    """The payer-fact INCOMPLETE rationale is structurally distinct from
    both the undeclared-taxpayer and the un-ruled-modelo rationales."""

    with bundled_indexed_authority().operation() as operation:
        undetermined = derive_modelo_applicability(
            calendar_autonomo(), "111", reference_date=latest_period_end(), operation=operation
        )
    with bundled_indexed_authority().operation() as operation:
        undeclared = derive_modelo_applicability(
            _undeclared(), "100", reference_date=latest_period_end(), operation=operation
        )
    with bundled_indexed_authority().operation() as operation:
        unruled = derive_modelo_applicability(
            calendar_autonomo(), "232", reference_date=latest_period_end(), operation=operation
        )

    assert undetermined.reason != undeclared.reason
    assert undetermined.reason != unruled.reason


# ---------------------------------------------------------------------
# Registry grounding — every seed legal_ref must resolve in the registry
# ---------------------------------------------------------------------


def test_seed_legal_refs_resolve_against_the_registry(authority_operation: PinnedAuthorityOperation) -> None:
    """Every ``legal_refs`` key carried by the seed applicability table
    must point at a real, corpus-backed registry legal entity.

    Every typed-ID reference must resolve against an existing registry
    entity — no invented BOE / AEAT slugs. This test resolves each seed key
    (rule table plus the undeclared-profile refs) through the published
    authority generation the runtime consumes; a fabricated or law-only slug
    has no published legal reference and fails loudly here.
    """

    seed_refs: set[str] = set()
    for profile, modelo in (
        (_undeclared(), "100"),
        (calendar_autonomo(), "111"),
        (calendar_autonomo(), "232"),
        (_attribution_entity(), "200"),
    ):
        seed_refs.update(
            derive_modelo_applicability(
                profile, modelo, reference_date=latest_period_end(), operation=authority_operation
            ).legal_refs
        )
    for rule in iter_modelo_applicability_rules(operation=authority_operation):
        seed_refs.update(rule.legal_refs)
    assert seed_refs, "seed table carries no legal_refs"

    unresolved: list[str] = []
    for ref in sorted(seed_refs):
        try:
            authority_operation.legal_reference(ref)
        except LookupError:
            unresolved.append(ref)
    assert not unresolved, f"seed legal_refs absent from the published registry: {unresolved}"

    # Every seed key is a scoped article reference, not a bare law slug.
    for ref in sorted(seed_refs):
        assert ":" in ref, f"seed legal_ref is not in scoped article form: {ref!r}"

    for ref in sorted(seed_refs):
        evidence = authority_operation.legal_evidence(ref)
        assert evidence.anchored_text.strip(), f"published legal evidence is empty for {ref!r}"
