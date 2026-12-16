"""Registry-owned tests for modelo applicability rule grounding."""

from __future__ import annotations

from datetime import date
from typing import TypedDict

import pytest
from pydantic import ValidationError

from cadrumo.domain.calculations.registry.applicability import (
    derive_modelo_applicability,
    iter_modelo_applicability_rules,
)
from cadrumo.domain.calculations.registry.applicability_labels import estimation_regime_incomplete_label
from cadrumo.domain.calculations.registry.applicability_modelo202 import (
    Modelo202Modality,
    Modelo202ModalityVerdict,
    modelo_202_incn_threshold_decimal,
    resolve_modelo_202_art_40_3_incn_threshold,
)
from cadrumo.domain.calculations.registry.applicability_models import (
    ApplicabilityVerdict,
    ModeloApplicability,
    ModeloApplicabilityRule,
)
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.governed_fact_scope import validating_governed_facts
from cadrumo.domain.calculations.registry.irpf_income_categories import require_irpf_income_category
from cadrumo.domain.calculations.registry.irpf_regimes import (
    irpf_estimation_regime_directa_normal_token,
    irpf_estimation_regime_directa_simplificada_token,
    irpf_estimation_regime_objetiva_token,
    irpf_special_regime_impatriado_token,
    require_irpf_special_regime,
)
from cadrumo.domain.calculations.registry.iva_regime_vocabulary import require_iva_regime
from cadrumo.domain.calculations.registry.m303_schema_vocabulary import (
    require_m303_regime_composition,
    require_m303_tax_territory,
)
from cadrumo.domain.calculations.registry.renta_codes_catalogue import require_fiscal_residency
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.domain.contribuyente.entity_type import require_entity_type, require_legal_entity_form
from cadrumo.domain.deadlines.models import (
    IVARegime,
    ModeloEnrollment,
    ModeloIVAProfile,
    TaxpayerProfile,
)
from dev.registry.compiler.authority import compiled_bundled_authority

from ..conformance.registry_schema_support import committed_registry_tree

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]

_HORIZON = filing_year_envelope().horizon
_REGIME_START = date(_HORIZON - 3, 1, 1)
_REGIME_TODAY = date(_HORIZON, 5, 27)
# Each return is decided on its own tax period; these cases use the last day of the horizon year.
_REFERENCE_DATE = date(_HORIZON, 12, 31)


class _FactUpdateParams(TypedDict, total=False):
    pays_rent_with_retencion: bool
    does_intracomunitario: bool
    third_party_transactions_above_347_threshold: bool
    declares_iva_block: bool


_PERIODIC_IVA_MODELOS = ("303", "390")
_BUNDLED_AUTHORITY = compiled_bundled_authority()
with validating_governed_facts(_BUNDLED_AUTHORITY):
    _NATURAL_PERSON = require_entity_type("natural_person", authority=_BUNDLED_AUTHORITY)
    _LEGAL_ENTITY = require_entity_type("legal_entity", authority=_BUNDLED_AUTHORITY)
    _ATTRIBUTION_ENTITY = require_entity_type("attribution_entity", authority=_BUNDLED_AUTHORITY)
    _LEGAL_FORM_SL = require_legal_entity_form("sl", authority=_BUNDLED_AUTHORITY)
    _ACTIVIDAD_ECONOMICA = require_irpf_income_category("actividad_economica", authority=_BUNDLED_AUTHORITY)
    _CAPITAL_INMOBILIARIO = require_irpf_income_category("capital_inmobiliario", authority=_BUNDLED_AUTHORITY)
    _TRABAJO = require_irpf_income_category("trabajo", authority=_BUNDLED_AUTHORITY)
    _IVA_GENERAL = require_iva_regime("GENERAL", authority=_BUNDLED_AUTHORITY)
    _DIRECTA_NORMAL = irpf_estimation_regime_directa_normal_token(authority=_BUNDLED_AUTHORITY)
    _DIRECTA_SIMPLIFICADA = irpf_estimation_regime_directa_simplificada_token(authority=_BUNDLED_AUTHORITY)
    _OBJETIVA = irpf_estimation_regime_objetiva_token(authority=_BUNDLED_AUTHORITY)
    _SPECIAL_GENERAL = require_irpf_special_regime("general", authority=_BUNDLED_AUTHORITY)
    _IMPATRIADO = irpf_special_regime_impatriado_token(authority=_BUNDLED_AUTHORITY)
    _RESIDENT_IRPF = require_fiscal_residency("resident_irpf", authority=_BUNDLED_AUTHORITY)
    _NON_RESIDENT_IRNR = require_fiscal_residency("non_resident_irnr", authority=_BUNDLED_AUTHORITY)
    _NON_PERIODIC_IVA_REGIMES = (
        require_iva_regime("EXENTO", authority=_BUNDLED_AUTHORITY),
        require_iva_regime("RECARGO_EQUIVALENCIA", authority=_BUNDLED_AUTHORITY),
    )
_FACT_GATED_MODELO_CASES: tuple[tuple[str, _FactUpdateParams], ...] = (
    ("115", {"pays_rent_with_retencion": True}),
    ("180", {"pays_rent_with_retencion": True}),
    ("349", {"does_intracomunitario": True}),
    # Modelo 347 also reads the SII exclusion, which needs a declared IVA block.
    ("347", {"third_party_transactions_above_347_threshold": True, "declares_iva_block": True}),
)
_NON_IMPATRIADO_SPECIAL_REGIMES = (None, _SPECIAL_GENERAL)


@pytest.mark.usefixtures("governed_fact_scope")
def test_seed_modelo_applicability_rules_are_registry_owned() -> None:
    """Every applicability rule authored in the registry is one the engine reads.

    This pinned a literal list of modelo ids, which had to be edited by hand on
    every enrolment and could not tell a missing entry from an intended one. It
    was hiding a real defect: nine modelos -- 136, 145, 151, 210, 216, 232, 296,
    360 and 714 -- carried applicability rules authored and loader-validated in
    their registry trees while absent from
    a hand-kept enrolment set, so ``has_applicability_rule``
    answered ``False`` for them and every profile got ``INCOMPLETE``. Authored
    regulatory data that nothing reads is the dormant-capacity failure, and a
    hand-maintained id list agreed with itself while it happened.

    The property instead: what the package exposes is exactly what the registry
    authors, plus the modelos still resolved from the literal table. A rule
    authored without enrolment now fails here, and so does an enrolment with no
    rule behind it.
    """

    assert derive_modelo_applicability.__module__ == ("cadrumo.domain.calculations.registry.applicability")

    modelos, _catalogues = committed_registry_tree()
    authored = {
        modelo.id for modelo in modelos if any(revision.applicability for revision in modelo.revisions.values())
    }
    assert authored, "no modelo authors an applicability rule, so this assertion would be vacuous"

    with bundled_indexed_authority().operation() as operation:
        exposed = {rule.modelo for rule in iter_modelo_applicability_rules(operation=operation)}

    assert exposed == authored, {
        "authored_but_not_exposed": sorted(authored - exposed),
        "exposed_but_not_authored": sorted(exposed - authored),
    }


@pytest.mark.usefixtures("governed_fact_scope")
def test_seed_modelo_applicability_legal_refs_resolve_in_registry() -> None:
    """Every seed applicability rule carries real scoped legal refs."""

    registered_legal_ids = set(compiled_bundled_authority().catalogues.legal)
    assert registered_legal_ids

    with bundled_indexed_authority().operation() as operation:
        for rule in iter_modelo_applicability_rules(operation=operation):
            assert rule.legal_refs, rule.modelo
            unresolved = sorted(ref for ref in rule.legal_refs if ref not in registered_legal_ids)
            assert not unresolved, f"{rule.modelo} unresolved legal_refs: {unresolved}"
            for ref in rule.legal_refs:
                assert ":" in ref, f"{rule.modelo} legal_ref is not scoped: {ref!r}"


def test_applicability_models_reject_blank_reasons_and_legal_refs() -> None:
    """Applicability explanations are grounded operator output, not free text."""
    with pytest.raises(ValidationError, match="reason"):
        ModeloApplicability(
            modelo="130",
            verdict=ApplicabilityVerdict.APPLICABLE,
            reason=" ",
            legal_refs=("ley-35-2006:art-99",),
        )
    with pytest.raises(ValidationError, match="legal_refs"):
        ModeloApplicability(
            modelo="130",
            verdict=ApplicabilityVerdict.APPLICABLE,
            reason="Modelo 130 aplica.",
            legal_refs=(" ",),
        )
    for field_name in ("applicable_reason", "not_applicable_reason"):
        payload = {
            "modelo": "130",
            "applicable_entity_types": frozenset({_NATURAL_PERSON}),
            "applicable_reason": "Modelo 130 aplica.",
            "not_applicable_reason": "Modelo 130 no aplica.",
            "legal_refs": ("ley-35-2006:art-99",),
        }
        payload[field_name] = " "
        with pytest.raises(ValidationError, match=field_name):
            ModeloApplicabilityRule.model_validate(payload)
    with pytest.raises(ValidationError, match="legal_refs"):
        ModeloApplicabilityRule(
            modelo="130",
            applicable_entity_types=frozenset({_NATURAL_PERSON}),
            applicable_reason="Modelo 130 aplica.",
            not_applicable_reason="Modelo 130 no aplica.",
            legal_refs=(" ",),
        )


def test_modelo_202_modality_verdict_rejects_blank_reason_and_legal_refs() -> None:
    """The M202 modality gate carries the same grounding contract."""
    with pytest.raises(ValidationError, match="reason"):
        Modelo202ModalityVerdict(
            modality=Modelo202Modality.ART_40_3_MANDATORY,
            reason=" ",
            legal_refs=("ley-27-2014:art-40",),
        )
    with pytest.raises(ValidationError, match="legal_refs"):
        Modelo202ModalityVerdict(
            modality=Modelo202Modality.ART_40_3_MANDATORY,
            reason="Modelo 202 modalidad obligatoria.",
            legal_refs=(" ",),
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_registry_rules_derive_per_entity_and_per_regime_verdicts() -> None:
    """Real profiles exercise entity and IRPF-regime applicability gates."""

    direct_autonomo = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
        irpf_estimation_regime=_DIRECTA_SIMPLIFICADA,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
        art109_activity_income_withholding_ge_70pct=False,
    )
    objetiva_autonomo = direct_autonomo.model_copy(update={"irpf_estimation_regime": _OBJETIVA})
    sociedad_limitada = TaxpayerProfile(
        tax_id="B00015016",
        entity_type=_LEGAL_ENTITY,
        legal_entity_form=_LEGAL_FORM_SL,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
        # Orden HFP/227/2017 art. 1.3: filing is unconditional only above the LIS art. 40.3 INCN threshold.
        incn_prior_12_months=modelo_202_incn_threshold_decimal(
            resolve_modelo_202_art_40_3_incn_threshold(
                effective_date=_REFERENCE_DATE, authority=compiled_bundled_authority()
            )
        )
        + 1,
    )

    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            direct_autonomo, "130", reference_date=_REFERENCE_DATE, operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            direct_autonomo, "131", reference_date=_REFERENCE_DATE, operation=operation
        ).verdict is (ApplicabilityVerdict.NOT_APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            objetiva_autonomo, "131", reference_date=_REFERENCE_DATE, operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            sociedad_limitada, "202", reference_date=_REFERENCE_DATE, operation=operation
        ).verdict is (ApplicabilityVerdict.APPLICABLE)
    with bundled_indexed_authority().operation() as operation:
        assert derive_modelo_applicability(
            sociedad_limitada, "100", reference_date=_REFERENCE_DATE, operation=operation
        ).verdict is (ApplicabilityVerdict.NOT_APPLICABLE)


def _attribution_entity_profile(
    *,
    iva_regime: IVARegime = _IVA_GENERAL,
    has_employees: bool | None = None,
    pays_professionals_with_retencion: bool | None = None,
    pays_rent_with_retencion: bool | None = None,
    does_intracomunitario: bool | None = None,
    third_party_transactions_above_347_threshold: bool | None = None,
    declares_iva_block: bool = False,
) -> TaxpayerProfile:
    """An attribution entity whose payer facts stay unanswered unless a test states them."""
    return TaxpayerProfile(
        tax_id="E00015008",
        entity_type=_ATTRIBUTION_ENTITY,
        iva_regime=iva_regime,
        has_employees=has_employees,
        pays_professionals_with_retencion=pays_professionals_with_retencion,
        pays_rent_with_retencion=pays_rent_with_retencion,
        does_intracomunitario=does_intracomunitario,
        third_party_transactions_above_347_threshold=third_party_transactions_above_347_threshold,
        enrollment=_NOT_A_LARGE_COMPANY,
        iva=_iva_block_without_sii() if declares_iva_block else None,
    )


_NOT_A_LARGE_COMPANY = ModeloEnrollment(large_company=False)
"""The volumen de operaciones condition answered as a no.

It is three-state and it is one of the six keys the derived
``iva_books_kept_through_sii`` fact reads, so a profile that never states it
leaves the Modelo 347 SII exclusion undetermined whatever its IVA block says.
"""


def _iva_block_without_sii() -> ModeloIVAProfile:
    """An IVA block enrolled in no books-keeping regime, every enrolment answered.

    Each enrolment is three-state, so leaving one out states nothing about it
    and keeps the fact derived over the block unanswered. The five block keys
    the SII derivation reads are answered here as a no, which is what makes
    this block a declared absence of SII rather than an unasked question.
    """
    return ModeloIVAProfile.model_validate(
        {
            "tax_territory": require_m303_tax_territory("common_regime", authority=_BUNDLED_AUTHORITY),
            "regime_composition": require_m303_regime_composition("general", authority=_BUNDLED_AUTHORITY),
            "redeme_enrolled": False,
            "cash_accounting_regime_enrolled": False,
            "sii_enrolled": False,
            "voluntary_sii_enrolled": False,
            "group_member_enrolled": False,
            "group_dominant_entity_enrolled": False,
            "hydrocarbon_deposit_advance_payment_deduction_entitled": False,
        },
    )


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_with_general_iva_is_applicable_for_iva_modelos() -> None:
    """An attribution entity can be IVA-taxable even though income passes through."""

    for modelo in _PERIODIC_IVA_MODELOS:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                _attribution_entity_profile(), modelo, reference_date=_REFERENCE_DATE, operation=operation
            )

        assert result.verdict is ApplicabilityVerdict.APPLICABLE, modelo
        assert result.applicable is True, modelo


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_without_periodic_iva_regime_owes_no_m303_or_m390() -> None:
    """A non-periodic IVA regime must not make M303/M390 applicable."""

    for iva_regime in _NON_PERIODIC_IVA_REGIMES:
        profile = _attribution_entity_profile(iva_regime=iva_regime)

        for modelo in _PERIODIC_IVA_MODELOS:
            with bundled_indexed_authority().operation() as operation:
                result = derive_modelo_applicability(
                    profile, modelo, reference_date=_REFERENCE_DATE, operation=operation
                )
            assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE, (iva_regime, modelo)
            assert result.applicable is False, (iva_regime, modelo)


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_with_employees_is_applicable_for_modelo_111_and_190() -> None:
    """An attribution entity with withheld salary payments owes M111 and its summary."""

    profile = _attribution_entity_profile(has_employees=True)

    for modelo in ("111", "190"):
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(profile, modelo, reference_date=_REFERENCE_DATE, operation=operation)
        assert result.verdict is ApplicabilityVerdict.APPLICABLE, modelo
        assert result.applicable is True, modelo


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_without_withheld_income_fact_is_incomplete_for_modelo_111() -> None:
    """Without an employee/professional payer fact, M111 is undecided, not applicable."""

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            _attribution_entity_profile(), "111", reference_date=_REFERENCE_DATE, operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.INCOMPLETE
    assert result.applicable is False


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_with_required_fact_is_applicable_for_fact_gated_modelos() -> None:
    """Attribution entities can owe non-cuota payer/informative modelos."""

    for modelo, payer_fact_update in _FACT_GATED_MODELO_CASES:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                _attribution_entity_profile(**payer_fact_update),
                modelo,
                reference_date=_REFERENCE_DATE,
                operation=operation,
            )

        assert result.verdict is ApplicabilityVerdict.APPLICABLE, modelo
        assert result.applicable is True, modelo


@pytest.mark.usefixtures("governed_fact_scope")
def test_attribution_entity_without_required_fact_is_incomplete_for_fact_gated_modelos() -> None:
    """Missing payer/trade facts stay undecided instead of entity-excluded."""

    for modelo, _payer_fact_update in _FACT_GATED_MODELO_CASES:
        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                _attribution_entity_profile(), modelo, reference_date=_REFERENCE_DATE, operation=operation
            )

        assert result.verdict is ApplicabilityVerdict.INCOMPLETE, modelo
        assert result.applicable is False, modelo


@pytest.mark.usefixtures("governed_fact_scope")
@pytest.mark.parametrize("filing_year", filing_year_envelope().years)
@pytest.mark.parametrize("modelo", ["130", "131"])
def test_actividad_economica_without_declared_regime_leaves_the_pago_fraccionado_incomplete(
    filing_year: int, modelo: str
) -> None:
    """An undeclared estimation regime decides neither Modelo 130 nor Modelo 131.

    Estimación objetiva applies to the activities its order lists unless the
    taxpayer renounces it or is excluded (LIRPF art. 31), so no method is the
    default for every activity: the method is a fact only the taxpayer can
    state. Each modelo stays INCOMPLETE and names that answer, in every
    supported year, rather than assuming estimación directa.
    """

    autonomo_no_regime = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
        art109_activity_income_withholding_ge_70pct=False,
    )
    assert autonomo_no_regime.irpf_estimation_regime is None
    with bundled_indexed_authority().operation() as operation:
        applicability = derive_modelo_applicability(
            autonomo_no_regime, modelo, reference_date=date(filing_year, 12, 31), operation=operation
        )
    assert applicability.verdict is ApplicabilityVerdict.INCOMPLETE
    assert estimation_regime_incomplete_label() in applicability.reason


@pytest.mark.usefixtures("governed_fact_scope")
@pytest.mark.parametrize("filing_year", filing_year_envelope().years)
def test_a_declared_regime_still_splits_130_from_131_in_every_supported_year(filing_year: int) -> None:
    """A stated method keeps the two pagos fraccionados mutually exclusive (Orden EHA/672/2007 arts. 1 and 3)."""

    reference_date = date(filing_year, 12, 31)
    for regime, applicable, excluded in (
        (irpf_estimation_regime_directa_normal_token(authority=_BUNDLED_AUTHORITY), "130", "131"),
        (irpf_estimation_regime_directa_simplificada_token(authority=_BUNDLED_AUTHORITY), "130", "131"),
        (irpf_estimation_regime_objetiva_token(authority=_BUNDLED_AUTHORITY), "131", "130"),
    ):
        profile = TaxpayerProfile(
            tax_id="A00015024",
            entity_type=_NATURAL_PERSON,
            irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
            irpf_estimation_regime=regime,
            iva_regime=_IVA_GENERAL,
            fiscal_residency=_RESIDENT_IRPF,
            art109_activity_income_withholding_ge_70pct=False,
        )
        with bundled_indexed_authority().operation() as operation:
            assert (
                derive_modelo_applicability(
                    profile, applicable, reference_date=reference_date, operation=operation
                ).verdict
                is ApplicabilityVerdict.APPLICABLE
            ), regime
        with bundled_indexed_authority().operation() as operation:
            assert (
                derive_modelo_applicability(
                    profile, excluded, reference_date=reference_date, operation=operation
                ).verdict
                is ApplicabilityVerdict.NOT_APPLICABLE
            ), regime


@pytest.mark.usefixtures("governed_fact_scope")
def test_non_resident_irnr_natural_person_does_not_owe_modelo_130() -> None:
    """Declared IRNR non-residency positively excludes the resident-IRPF M130."""

    non_resident_autonomo = TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
        irpf_estimation_regime=_DIRECTA_NORMAL,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_NON_RESIDENT_IRNR,
        country_of_fiscal_residence="FR",
    )

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            non_resident_autonomo, "130", reference_date=_REFERENCE_DATE, operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    assert result.applicable is False
    assert "NON_RESIDENT_IRNR" in result.reason
    assert "trlirnr-rdleg-5-2004:art-2" in result.legal_refs


@pytest.mark.usefixtures("governed_fact_scope")
def test_non_resident_irnr_natural_person_does_not_owe_modelo_100() -> None:
    """Declared IRNR non-residency positively excludes the resident-IRPF M100."""

    non_resident_autonomo = TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
        irpf_estimation_regime=_DIRECTA_NORMAL,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_NON_RESIDENT_IRNR,
        country_of_fiscal_residence="FR",
    )

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            non_resident_autonomo, "100", reference_date=_REFERENCE_DATE, operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    assert result.applicable is False
    assert "NON_RESIDENT_IRNR" in result.reason
    assert "trlirnr-rdleg-5-2004:art-2" in result.legal_refs


@pytest.mark.usefixtures("governed_fact_scope")
def test_non_resident_irnr_legal_entity_without_pe_does_not_owe_modelo_200() -> None:
    """Declared IRNR non-residency must not be treated as resident-company M200."""

    # The resident counterpart states its residency: Modelo 200 applies to the
    # resident category alone, so an unstated residency leaves the verdict
    # incomplete and the comparison would prove nothing about non-residency.
    resident_company = TaxpayerProfile(
        tax_id="B00015032",
        entity_type=_LEGAL_ENTITY,
        legal_entity_form=_LEGAL_FORM_SL,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
    )
    non_resident_company = TaxpayerProfile(
        tax_id="B00015032",
        entity_type=_LEGAL_ENTITY,
        legal_entity_form=_LEGAL_FORM_SL,
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_NON_RESIDENT_IRNR,
        country_of_fiscal_residence="DE",
    )

    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                resident_company, "200", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.APPLICABLE
        )

    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            non_resident_company, "200", reference_date=_REFERENCE_DATE, operation=operation
        )

    assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    assert result.applicable is False
    assert "NON_RESIDENT_IRNR" in result.reason
    assert "establecimiento permanente" in result.reason
    assert "trlirnr-rdleg-5-2004:art-2" in result.legal_refs
    assert "trlirnr-rdleg-5-2004:art-24" in result.legal_refs


@pytest.mark.usefixtures("governed_fact_scope")
def test_objective_estimation_regime_routes_to_m131() -> None:
    """An autónomo who explicitly elects módulos owes M131, not M130."""

    # Modelo 130 applies to the resident category alone, so the residency is
    # stated: the regime gate is the axis under test, and an unstated residency
    # would stop the M130 verdict short of it.
    autonomo_modulos = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_ACTIVIDAD_ECONOMICA}),
        iva_regime=_IVA_GENERAL,
        irpf_estimation_regime=_OBJETIVA,
        fiscal_residency=_RESIDENT_IRPF,
    )
    assert autonomo_modulos.irpf_estimation_regime == _OBJETIVA
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                autonomo_modulos, "131", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.APPLICABLE
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                autonomo_modulos, "130", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.NOT_APPLICABLE
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_pure_landlord_without_actividad_economica_owes_no_m130() -> None:
    """A non-owing profile (pure landlord, no actividad económica) gets no M130.

    The directa default must not over-include: the regime fallback only
    fires after the income-category gate confirms actividad económica. A
    natural person whose only income is ``capital_inmobiliario`` declares
    no actividad económica, so Modelo 130 stays NOT_APPLICABLE — the fix
    does not spuriously add M130 for a taxpayer who does not owe it.
    """

    # The residency is stated for the same reason: the income-category gate is
    # the axis under test, and an unstated residency would stop the M130 verdict
    # before it, so the exclusion this test asserts would never be reached.
    landlord = TaxpayerProfile(
        tax_id="A00015024",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_CAPITAL_INMOBILIARIO}),
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
    )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(landlord, "130", reference_date=_REFERENCE_DATE, operation=operation).verdict
            is ApplicabilityVerdict.NOT_APPLICABLE
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(landlord, "131", reference_date=_REFERENCE_DATE, operation=operation).verdict
            is ApplicabilityVerdict.NOT_APPLICABLE
        )


def _beckham_profile(
    *,
    start_date: date = _REGIME_START,
    bienes_extranjero_above_threshold: bool = False,
) -> TaxpayerProfile:
    """An art. 93 impatriado, resident in Spain and electing the special regime.

    The regime is an election by a taxpayer who acquires habitual residence in
    Spain (LIRPF art. 93.1), so the residency category is ``resident_irpf`` and
    the election is carried separately by ``irpf_special_regime``. The category
    is stated because Modelos 100 and 151 apply to it alone, and leaving it
    unanswered would stop their verdicts before the art. 93 routing under test.
    """
    return TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_TRABAJO}),
        iva_regime=_IVA_GENERAL,
        fiscal_residency=_RESIDENT_IRPF,
        irpf_special_regime=_IMPATRIADO,
        special_regime_start_date=start_date,
        bienes_extranjero_above_threshold=bienes_extranjero_above_threshold,
    )


@pytest.mark.usefixtures("governed_fact_scope")
def test_impatriado_art93_exempts_modelo_720_even_with_bienes_declared() -> None:
    """LIRPF Art. 93 impatriado profile: M720 must be NOT_APPLICABLE.

    An impatriado under the Beckham regime is taxed as a non-resident
    (IRNR) and does not owe the bienes-en-el-extranjero obligation
    reserved for IRPF residents. The exemption fires even when
    ``bienes_extranjero_above_threshold`` is ``True`` so the rule-table
    payer-fact gate is never reached.
    """

    beckham_profile = _beckham_profile(bienes_extranjero_above_threshold=True)
    # Pass today within the 6-year window so the exemption fires.
    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(beckham_profile, "720", reference_date=_REGIME_TODAY, operation=operation)
    assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    # Reason must cite the Art. 93 special regime
    assert "Art. 93" in result.reason or "impatriado" in result.reason.lower()
    # Legal refs must include the LIRPF Art. 93 authority
    assert any("ley-35-2006" in ref for ref in result.legal_refs)


@pytest.mark.usefixtures("governed_fact_scope")
def test_general_regime_profile_with_bienes_declared_modelo_720_applicable() -> None:
    """A non-impatriado natural person with bienes above threshold is APPLICABLE for M720.

    This is the counter-proof: removing the special regime restores the
    standard payer-fact logic and the profile gets APPLICABLE.
    """

    general_profile = TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_TRABAJO}),
        iva_regime=_IVA_GENERAL,
        irpf_special_regime=None,
        bienes_extranjero_above_threshold=True,
    )
    with bundled_indexed_authority().operation() as operation:
        result = derive_modelo_applicability(
            general_profile, "720", reference_date=_REFERENCE_DATE, operation=operation
        )
    assert result.verdict is ApplicabilityVerdict.APPLICABLE


@pytest.mark.usefixtures("governed_fact_scope")
def test_modelo_721_uses_crypto_abroad_threshold_not_modelo_720_bienes_fact() -> None:
    """M721 cannot inherit M720's bienes-en-el-extranjero threshold fact.

    The two obligations have separate subject matter. A taxpayer can
    have no Modelo 720 bienes/derechos above threshold while still
    holding Modelo 721 virtual currencies abroad above threshold.
    """

    base_profile = TaxpayerProfile(
        tax_id="X0001500M",
        entity_type=_NATURAL_PERSON,
        irpf_income_categories=frozenset({_TRABAJO}),
        iva_regime=_IVA_GENERAL,
    )

    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                base_profile, "720", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.INCOMPLETE
        )
    with bundled_indexed_authority().operation() as operation:
        base_721 = derive_modelo_applicability(base_profile, "721", reference_date=_REFERENCE_DATE, operation=operation)
    assert base_721.verdict is ApplicabilityVerdict.INCOMPLETE
    assert "monedas virtuales" in base_721.reason
    assert "alquileres sujetos a retención" not in base_721.reason
    assert "ley-58-2003:da-18" in base_721.legal_refs
    assert "orden-hfp-886-2023:art-2" in base_721.legal_refs

    crypto_profile = base_profile.model_copy(update={"monedas_virtuales_extranjero_above_threshold": True})

    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                crypto_profile, "720", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.INCOMPLETE
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(
                crypto_profile, "721", reference_date=_REFERENCE_DATE, operation=operation
            ).verdict
            is ApplicabilityVerdict.APPLICABLE
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_impatriado_in_window_routes_annual_irpf_to_modelo_151() -> None:
    """Within the Art. 93 window, M151 applies and M100 is suppressed."""

    beckham_profile = _beckham_profile()

    with bundled_indexed_authority().operation() as operation:
        m100 = derive_modelo_applicability(beckham_profile, "100", reference_date=_REGIME_TODAY, operation=operation)
    with bundled_indexed_authority().operation() as operation:
        m151 = derive_modelo_applicability(beckham_profile, "151", reference_date=_REGIME_TODAY, operation=operation)

    assert m100.verdict is ApplicabilityVerdict.NOT_APPLICABLE
    assert m100.applicable is False
    assert "Art. 93" in m100.reason
    assert "Modelo 151" in m100.reason
    assert "ley-35-2006:art-93" in m100.legal_refs
    # The retired `orden-eha-2887-2008:modelo-151` stub resolved to no text and
    # was absent from the legal catalogue; the real, bundled form orders are
    # asserted instead, which is what makes the subset check below meaningful.
    assert "orden-hap-2783-2015:art-1" in m100.legal_refs
    assert "orden-hfp-1338-2023:art-1" in m100.legal_refs

    assert m151.verdict is ApplicabilityVerdict.APPLICABLE
    assert m151.applicable is True
    assert "Modelo 151" in m151.reason
    assert set(m151.legal_refs).issubset(compiled_bundled_authority().catalogues.legal)


@pytest.mark.usefixtures("governed_fact_scope")
def test_impatriado_year_seven_restores_m100_m720_and_suppresses_m151() -> None:
    """After the six-year window, the profile returns to ordinary IRPF routing."""

    expired_profile = _beckham_profile(bienes_extranjero_above_threshold=True)
    year_seven = date(_REGIME_START.year + 6, 1, 1)

    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(expired_profile, "100", reference_date=year_seven, operation=operation).verdict
            is ApplicabilityVerdict.APPLICABLE
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(expired_profile, "151", reference_date=year_seven, operation=operation).verdict
            is ApplicabilityVerdict.NOT_APPLICABLE
        )
    with bundled_indexed_authority().operation() as operation:
        assert (
            derive_modelo_applicability(expired_profile, "720", reference_date=year_seven, operation=operation).verdict
            is ApplicabilityVerdict.APPLICABLE
        )


@pytest.mark.usefixtures("governed_fact_scope")
def test_non_impatriado_profile_does_not_route_to_modelo_151() -> None:
    """A general-regime natural person stays outside the M151 route."""

    for special_regime in _NON_IMPATRIADO_SPECIAL_REGIMES:
        general_profile = TaxpayerProfile(
            tax_id="X0001500M",
            entity_type=_NATURAL_PERSON,
            irpf_income_categories=frozenset({_TRABAJO}),
            iva_regime=_IVA_GENERAL,
            irpf_special_regime=special_regime,
        )

        with bundled_indexed_authority().operation() as operation:
            result = derive_modelo_applicability(
                general_profile, "151", reference_date=_REGIME_TODAY, operation=operation
            )

        assert result.verdict is ApplicabilityVerdict.NOT_APPLICABLE, special_regime
        assert result.applicable is False, special_regime
        assert "Art. 93" in result.reason
