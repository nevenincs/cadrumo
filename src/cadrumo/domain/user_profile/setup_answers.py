"""Canonical typed-answer model for the user-profile setup flow.

:class:`SetupAnswers` is the authoritative typed-answers model for the wizard
``setup`` flow. It lives with the user-profile domain because its fields are
the typed vocabulary of a profile, while the application wizard only renders
and persists those answers.

This module owns typed answer validation and the stable output-language profile
path. It does not own prompt rendering, profile persistence, secure storage,
deadline scheduling, or registry semantics. The registry-aware reverse
projection is defined by
:mod:`cadrumo.domain.deadlines.setup_answer_projection`.

The application layer declares the ``SETUP_FLOW`` descriptor and consumes this
model directly. Downstream profile construction, including
``taxpayer_profile_from_mapping``, therefore stays aligned with wizard
canonical-token parsing without importing application modules directly.

Domain taxonomy types (``EntityType``, ``IVARegime``, etc.) are imported from
their defining domain modules at module load time. Keeping those finite imports
here makes this model domain-owned and removes the former core-to-domain lazy
import cycle.
"""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from pydantic_core import PydanticCustomError

from ...core.errors.hierarchy import ProfileAnswerTypeError, pydantic_validation_boundary
from ...core.external_constants import DEFAULT_OUTPUT_LANGUAGE, OutputLanguage
from ...core.filing_year import YEAR_DIGITS, is_four_digit_year
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.utils import parse_bool
from ...core.spanish_postcode import OptionalSpanishPostcode
from ..calculations.registry.activity_kind_catalogue import require_irpf_activity_kind
from ..calculations.registry.ccaa_catalogue import default_ccaa, require_ccaa
from ..calculations.registry.entity_type import require_entity_type, require_legal_entity_form
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.governed_fact_boundary import (
    authority_from_context,
    fill_governed_defaults,
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import (
    GovernedFactSource,
    governed_facts_in_scope,
    require_governed_fact_authority,
)
from ..calculations.registry.irpf_income_categories import require_irpf_income_category
from ..calculations.registry.irpf_regimes import require_irpf_estimation_regime, require_irpf_special_regime
from ..calculations.registry.iva_regime_vocabulary import require_iva_regime
from ..calculations.registry.renta_codes_catalogue import require_fiscal_residency
from ..calculations.registry.situacion_familiar_catalogue import (
    require_situacion_familiar,
    situacion_familiar_monoparental_required,
)
from ..calculations.registry.third_party_declaration_roles import require_third_party_declaration_role
from ..contribuyente.ccaa import CCAA
from ..contribuyente.entity_type import EntityType, LegalEntityForm
from ..contribuyente.renta_codes import (
    FiscalResidency,
    RentaDeclaracionType,
    RentaDisabilityGrade,
    RentaMaritalStatus,
    RentaSexCode,
    SituacionFamiliar,
)
from ..deadlines.models import IrpfActivityKind, IrpfEstimationRegime, IrpfSpecialRegime, IVARegime
from .quarter_sets import format_quarter_set, parse_quarter_set

type OptionalWizardBool = bool | Literal[""]
"""A three-state wizard answer: ``True``, ``False`` or blank when unanswered."""

type OptionalTaxationType = RentaDeclaracionType | Literal[""]
"""Declaration type, or blank when the taxpayer has not answered."""

type OptionalEntityType = EntityType | Literal[""]
"""Registry-projected entity type, or blank when undeclared."""

type OptionalLegalEntityForm = LegalEntityForm | Literal[""]
"""Registry-projected legal-entity form, or blank when undeclared."""

type OptionalSexCode = RentaSexCode | Literal[""]
"""Renta sex code, or blank when undeclared."""

type OptionalMaritalStatus = RentaMaritalStatus | Literal[""]
"""Renta marital status, or blank when undeclared."""

type OptionalDisabilityGrade = RentaDisabilityGrade | Literal[""]
"""Renta disability grade, or blank when undeclared."""

type OptionalSituacionFamiliar = SituacionFamiliar | Literal[""]
"""Art. 82 LIRPF family situation, or blank when undeclared."""

type OptionalIVARegime = IVARegime | Literal[""]
"""Registry-projected IVA regime, or blank when undeclared."""

type OptionalIrpfEstimationRegime = IrpfEstimationRegime | Literal[""]
"""Registry-projected IRPF estimation regime, or blank when undeclared."""

type OptionalIrpfActivityKind = IrpfActivityKind | Literal[""]
"""Registry-projected IRPF activity kind, or blank when undeclared."""

type OptionalIrpfSpecialRegime = IrpfSpecialRegime | Literal[""]
"""Registry-projected IRPF special regime, or blank for the general regime."""

type OptionalFiscalResidency = FiscalResidency | Literal[""]
"""Registry-projected fiscal-residency category, or blank when undeclared."""


def _parse_optional_bool_token(value: object, *, field_name: str) -> OptionalWizardBool:
    """Parse a three-state optional wizard boolean token.

    Accepted affirmative tokens become ``True``; accepted negative tokens become
    ``False``. Blank input and ``None`` remain the empty-string sentinel so
    profile persistence drops the fact instead of writing a declared false
    value. This helper does not parse prompt labels or locale text; it accepts
    only canonical yes/no tokens.
    """
    if value == "" or value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.strip() == "":
            return ""
        parsed = parse_bool(value)
        if parsed is not None:
            return parsed
    raise ValueError(f"{field_name} must be a boolean, blank, or a recognised canonical token")


PROFILE_OUTPUT_LANGUAGE_PATH: Final[str] = "preferences.output_language"
"""Dotted profile-record path for the setup flow's output-language answer."""

ART109_COVERAGE_PROFILE_PATH: Final[str] = "irpf.art109_activity_income_withholding_ge_70pct"
"""Path of the RIRPF art. 109 coverage answer, dated into the ejercicio whose payments it decides."""

WHOLE_EJERCICIO_PROFILE_PATHS: Final[frozenset[str]] = frozenset(
    {"irpf.activity_income_imputation_criterion", "irpf.codigo_comercio_accounting"}
)
"""Paths stated only for a whole ejercicio: the RIRPF art. 7 election has no shorter interval."""

EJERCICIO_STATED_PROFILE_PATHS: Final[frozenset[str]] = WHOLE_EJERCICIO_PROFILE_PATHS | {ART109_COVERAGE_PROFILE_PATH}
"""Paths read only from a fact dated into an ejercicio; an undated value answers nothing.

RIRPF art. 109.2 to 109.4 decide each year's pagos fraccionados on the previous
calendar year, so one coverage answer holds for one ejercicio. In the year an
activity starts, art. 109.5 reads each payment period instead, so that path may
also be stated for a shorter interval.
"""


# ---------------------------------------------------------------------------
# SetupAnswers
# ---------------------------------------------------------------------------


class SetupAnswers(BaseModel):
    """Typed answers collected by the ``setup`` flow.

    Canonical home is :mod:`cadrumo.domain.user_profile.setup_answers`. The
    application wizard and deadline domain import :class:`SetupAnswers` from
    here; no layer needs to cross into the application boundary.

    The model stores canonical answer tokens and typed taxonomy values for the
    setup flow. It is not the persisted profile record and it is not the
    deadline-engine taxpayer profile; those are produced downstream by wizard
    persistence and deadline profile projection. Where validators allow the
    empty string, the value means undeclared/no answer rather than false, zero,
    or a default legal fact.

    Field annotations are unions of the taxonomy type with the blank
    undeclared sentinel, because the setup flow carries typed taxonomy members
    alongside answers the taxpayer has not given. Validators reject values
    outside that declared set and raise
    :class:`~cadrumo.core.errors.hierarchy.ProfileAnswerTypeError`.
    """

    model_config = STRICT_FROZEN_CONFIG

    # ── profile identity ─────────────────────────────────────────────────
    tax_id: str = Field(min_length=1)
    name: str = ""
    surnames: str = ""
    legal_name: str = ""
    activity: str = ""
    """Free-text actividad económica / epígrafe IAE description."""
    address_postcode: OptionalSpanishPostcode = ""
    """Optional Spanish postcode for the taxpayer's activity/contact address."""
    activity_start_date: str = ""
    """Optional ISO-8601 censo alta date for the economic activity."""
    taxation_type: OptionalTaxationType = ""
    output_language: OutputLanguage = DEFAULT_OUTPUT_LANGUAGE

    @field_validator("output_language", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _coerce_output_language(cls, value: object) -> OutputLanguage:
        if isinstance(value, OutputLanguage):
            return value
        if isinstance(value, str):
            return OutputLanguage(value)
        raise ProfileAnswerTypeError(
            translated_message="core.profile.errors.output_language_type",
        )

    # ── taxpayer type (three-axis taxpayer model) ────────────────────────
    entity_type: OptionalEntityType = ""
    legal_entity_form: OptionalLegalEntityForm = ""
    incn_prior_12_months: str = ""
    """Optional INCN as a canonical decimal string."""
    new_entity_first_two_profit_periods: OptionalWizardBool = ""
    """Optional three-state bool for LIS Art. 29 new-entity rate."""
    pago_fraccionado_art_40_3_elected: OptionalWizardBool = ""
    """Optional three-state bool: the LIS Art. 40.3 election stated in the censal declaration."""
    irpf_income_categories: str = ""
    """Comma-separated set of IrpfIncomeCategory tokens."""
    declaration_roles: str = ""
    """Comma-separated set of ThirdPartyDeclarationRole tokens."""

    # ── taxpayer biographic ──────────────────────────────────────────────
    taxpayer_sex: OptionalSexCode = ""
    taxpayer_marital_status: OptionalMaritalStatus = ""
    taxpayer_marriage_date: str = ""
    """ISO-8601 date when the current marriage began."""
    taxpayer_birth_date: str = ""
    taxpayer_disability_grade: OptionalDisabilityGrade = ""
    taxpayer_death_date: str = ""

    # ── spouse (joint taxation_type) ─────────────────────────────────────
    spouse_tax_id: str = ""
    spouse_name: str = ""
    spouse_surnames: str = ""
    spouse_birth_date: str = ""
    spouse_sex: OptionalSexCode = ""
    spouse_disability_grade: OptionalDisabilityGrade = ""
    spouse_non_resident_irpf: bool = False
    spouse_eu_eea_resident: bool = False
    spouse_eu_eea_country: str = ""

    # ── family ───────────────────────────────────────────────────────────
    family_descendants_eu_eea_deduction: bool = False
    family_minor_children_in_unit: bool = False
    family_convive_con_otro_progenitor: OptionalWizardBool = ""
    """Three-state fact of a single-parent unit: ``True``, ``False`` or blank when unanswered (Art. 84.2.4º LIRPF)."""
    situacion_familiar: OptionalSituacionFamiliar = ""
    """Art. 82 LIRPF family situation governing conjunta eligibility."""
    unidad_familiar_descendientes_exclusivos: OptionalWizardBool = ""
    """Custodia compartida progenitor claiming the monoparental unidad familiar."""

    # ── IVA ──────────────────────────────────────────────────────────────
    iva_regime: OptionalIVARegime = ""
    iva_roi_enrolled: OptionalWizardBool = ""
    iva_oss_enrolled: OptionalWizardBool = ""
    iva_distance_sales_art_73_threshold_exceeded: OptionalWizardBool = ""
    """LIVA art. 73 limit exceeded on the answer's date: ``True``, ``False`` or blank when unanswered."""
    iva_distance_sales_art_73_destination_option: OptionalWizardBool = ""
    """LIVA art. 73.Dos option to tax distance sales at destination: ``True``, ``False`` or blank."""
    iva_group_member_enrolled: OptionalWizardBool = ""
    iva_group_dominant_entity_enrolled: OptionalWizardBool = ""
    iva_sii_enrolled: OptionalWizardBool = ""
    iva_redeme_enrolled: OptionalWizardBool = ""
    iva_intracommunity_operations_exceed_50000_eur: OptionalWizardBool = ""
    iva_m303_regime_composition: str = ""
    iva_cash_accounting_regime_enrolled: OptionalWizardBool = ""
    iva_voluntary_sii_enrolled: OptionalWizardBool = ""
    iva_hydrocarbon_deposit_advance_payment_deduction_entitled: OptionalWizardBool = ""

    # ── enrollment ───────────────────────────────────────────────────────
    enrollment_large_company: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    enrollment_public_administration_budget_gt_6000000: bool = False

    # ── retencion / modelo obligation booleans ───────────────────────────
    has_employees: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    colegio_concertado: OptionalWizardBool = ""
    pays_professionals_with_retencion: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    art109_activity_income_withholding_ge_70pct: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    art109_activity_income_withholding_year: str = ""
    """Four-digit ejercicio whose pagos fraccionados the art. 109 answer above decides."""
    pays_rent_with_retencion: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    pays_capital_income_with_retencion: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    pays_non_resident_income_with_retencion: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    modelo_111_no_retenciones_periods: str = ""
    modelo_115_no_relevant_payment_periods: str = ""
    irpf_estimation_regime: OptionalIrpfEstimationRegime = ""
    irpf_activity_income_imputation_criterion: str = ""
    """RIRPF art. 7 criterion the taxpayer states for ``irpf_activity_income_imputation_year``; blank when unstated."""
    irpf_activity_income_imputation_year: str = ""
    """Four-digit ejercicio the criterion and the accounting answer below are stated for."""
    irpf_codigo_comercio_accounting: OptionalWizardBool = ""
    """Three-state fact: whether Codigo de Comercio accounting is kept in that ejercicio, or blank when unanswered."""
    irpf_activity_kind: OptionalIrpfActivityKind = ""
    irpf_special_regime: OptionalIrpfSpecialRegime = ""
    """IRPF special-regime axis. Blank for the general regime."""
    irpf_special_regime_start_date: str = ""
    """ISO-8601 opt-in election date for the special regime."""
    does_intracomunitario: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    third_party_transactions_above_347_threshold: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    bienes_extranjero_above_threshold: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    monedas_virtuales_extranjero_above_threshold: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    patrimonio_declaration_threshold_met: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    premio_loteria_gravamen_especial_sin_retencion: OptionalWizardBool = ""
    """Three-state payer fact: ``True``, ``False`` or blank when unanswered."""
    premio_loteria_gravamen_especial_trimestres: str = ""
    """Canonical ``|``-delimited ``YYYY-nT`` quarters in which such prizes were cashed."""

    # ── residence ────────────────────────────────────────────────────────
    # Structural parsing stays scope-free with an empty sentinel; explicit
    # boundaries (create_setup_answers / load_setup_answers / validate_setup_answers)
    # resolve the governed default via setup_answers_defaults(authority).
    tax_residence_ccaa: CCAA | Literal[""] = ""
    tax_residence_jurisdiction_scope: str = ""
    fiscal_residency: OptionalFiscalResidency = ""
    """Fiscal residency category."""
    country_of_fiscal_residence: str = ""
    """ISO 3166-1 alpha-2 code of the country of fiscal residence."""
    representante_fiscal_nif: str = ""
    """NIF/NIE of the fiscal representative in Spain."""
    representante_fiscal_nombre: str = ""
    """Full name of the fiscal representative in Spain."""

    # ── capabilities ─────────────────────────────────────────────────────
    llm_vision: bool = True
    google_export: bool = True

    # ------------------------------------------------------------------
    # Validators — taxonomy classes are imported from their defining modules
    # ------------------------------------------------------------------

    # Pydantic's ``mode="before"`` field validators accept the raw token and
    # return either the typed taxonomy member or the blank sentinel, which is
    # intentionally distinct from each taxonomy's value space. Structural
    # construction with already-projected tokens requires no ambient scope;
    # string-token coercion uses explicit ``ValidationInfo.context`` authority
    # first and falls back to ambient scope only for un-migrated external
    # callers. Full governed-fact validation lives in ``validate_governed_facts``.
    @field_validator("iva_regime", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_iva_regime(cls, value: object, info: ValidationInfo) -> OptionalIVARegime:
        if isinstance(value, IVARegime):
            authority = _optional_validation_authority(info)
            return value if authority is None else _coerce_iva_regime(value, authority=authority)
        if value is None or value == "":
            return ""
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require iva regime")
            return _coerce_iva_regime(value.upper(), authority=authority)
        raise ProfileAnswerTypeError("iva_regime must be an IVARegime member or string token")

    @field_validator(
        "colegio_concertado",
        "iva_roi_enrolled",
        "iva_oss_enrolled",
        "iva_distance_sales_art_73_threshold_exceeded",
        "iva_distance_sales_art_73_destination_option",
        "iva_group_member_enrolled",
        "iva_group_dominant_entity_enrolled",
        "iva_sii_enrolled",
        "iva_redeme_enrolled",
        "iva_intracommunity_operations_exceed_50000_eur",
        "iva_cash_accounting_regime_enrolled",
        "iva_voluntary_sii_enrolled",
        "iva_hydrocarbon_deposit_advance_payment_deduction_entitled",
        mode="before",
    )
    @classmethod
    @pydantic_validation_boundary
    def _parse_optional_iva_bool(cls, value: object) -> OptionalWizardBool:
        return _parse_optional_bool_token(value, field_name="Modelo IVA boolean")

    @field_validator(
        "has_employees",
        "pays_professionals_with_retencion",
        "pays_rent_with_retencion",
        "pays_capital_income_with_retencion",
        "pays_non_resident_income_with_retencion",
        "art109_activity_income_withholding_ge_70pct",
        "does_intracomunitario",
        "third_party_transactions_above_347_threshold",
        "bienes_extranjero_above_threshold",
        "monedas_virtuales_extranjero_above_threshold",
        "patrimonio_declaration_threshold_met",
        "premio_loteria_gravamen_especial_sin_retencion",
        "enrollment_large_company",
        mode="before",
    )
    @classmethod
    @pydantic_validation_boundary
    def _parse_optional_payer_fact_bool(cls, value: object) -> OptionalWizardBool:
        return _parse_optional_bool_token(value, field_name="payer applicability fact")

    @field_validator("family_convive_con_otro_progenitor", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_optional_cohabitation_bool(cls, value: object) -> OptionalWizardBool:
        return _parse_optional_bool_token(value, field_name="family_convive_con_otro_progenitor")

    @field_validator("irpf_codigo_comercio_accounting", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_optional_commercial_accounting_bool(cls, value: object) -> OptionalWizardBool:
        return _parse_optional_bool_token(value, field_name="irpf_codigo_comercio_accounting")

    @field_validator("irpf_activity_income_imputation_year", "art109_activity_income_withholding_year")
    @classmethod
    @pydantic_validation_boundary
    def _validate_stated_ejercicio(cls, value: str, info: ValidationInfo) -> str:
        if value == "":
            return value
        if len(value) != YEAR_DIGITS or not (value.isascii() and value.isdigit()) or not is_four_digit_year(int(value)):
            raise ValueError(f"{info.field_name} must be a four-digit ejercicio (YYYY), got {value!r}")
        return value

    @field_validator("premio_loteria_gravamen_especial_trimestres")
    @classmethod
    @pydantic_validation_boundary
    def _parse_premio_loteria_trimestres(cls, value: str) -> str:
        parsed = parse_quarter_set(value)
        return "" if parsed is None else format_quarter_set(parsed)

    @field_validator("tax_residence_ccaa", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_tax_residence_ccaa(cls, value: object, info: ValidationInfo) -> CCAA | Literal[""]:
        if isinstance(value, CCAA):
            return value
        if value is None or value == "":
            authority = _optional_validation_authority(info)
            return "" if authority is None else default_ccaa(authority=authority)
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require tax residence ccaa")
            return _coerce_ccaa(value, authority=authority)
        raise ProfileAnswerTypeError("tax_residence_ccaa must be a CCAA member or string token")

    @field_validator("entity_type", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_entity_type(cls, value: object, info: ValidationInfo) -> OptionalEntityType:
        if value == "":
            return ""
        if isinstance(value, EntityType):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require entity type")
            return _coerce_entity_type(value, authority=authority)
        raise ProfileAnswerTypeError("entity_type must be a registry token or blank")

    @field_validator("legal_entity_form", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_legal_entity_form(cls, value: object, info: ValidationInfo) -> OptionalLegalEntityForm:
        if value == "":
            return ""
        if isinstance(value, LegalEntityForm):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require legal entity form")
            return _coerce_legal_entity_form(value, authority=authority)
        raise ProfileAnswerTypeError("legal_entity_form must be a registry token or blank")

    @field_validator("irpf_estimation_regime", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_irpf_estimation_regime(cls, value: object, info: ValidationInfo) -> OptionalIrpfEstimationRegime:
        if value == "":
            return ""
        if isinstance(value, IrpfEstimationRegime):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require irpf estimation regime")
            return _coerce_irpf_estimation_regime(value, authority=authority)
        raise ProfileAnswerTypeError("irpf_estimation_regime must be declared by the facts registry")

    @field_validator("irpf_activity_kind", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_irpf_activity_kind(cls, value: object, info: ValidationInfo) -> OptionalIrpfActivityKind:
        if value == "":
            return ""
        if isinstance(value, IrpfActivityKind):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require irpf activity kind")
            return _coerce_irpf_activity_kind(value, authority=authority)
        raise ProfileAnswerTypeError("irpf_activity_kind must be declared by the facts registry")

    @field_validator("situacion_familiar", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_situacion_familiar(cls, value: object, info: ValidationInfo) -> OptionalSituacionFamiliar:
        if value == "":
            return ""
        if isinstance(value, SituacionFamiliar):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require situacion familiar")
            return _coerce_situacion_familiar(value, authority=authority)
        raise ProfileAnswerTypeError("situacion_familiar must be a SituacionFamiliar member, string token, or blank")

    @field_validator("unidad_familiar_descendientes_exclusivos", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_unidad_familiar_descendientes_exclusivos(
        cls,
        value: object,
    ) -> OptionalWizardBool:
        if value == "":
            return ""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            if value.lower() == "true":
                return True
            if value.lower() == "false":
                return False
        raise ProfileAnswerTypeError(
            "unidad_familiar_descendientes_exclusivos must be a bool, 'true', 'false', or blank",
        )

    @field_validator("irpf_special_regime", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_irpf_special_regime(cls, value: object, info: ValidationInfo) -> OptionalIrpfSpecialRegime:
        if value == "":
            return ""
        if isinstance(value, IrpfSpecialRegime):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require irpf special regime")
            return _coerce_irpf_special_regime(value, authority=authority)
        raise ProfileAnswerTypeError("irpf_special_regime must be declared by the facts registry")

    @field_validator("fiscal_residency", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_fiscal_residency(cls, value: object, info: ValidationInfo) -> OptionalFiscalResidency:
        if value == "":
            return ""
        if isinstance(value, FiscalResidency):
            return value
        if isinstance(value, str):
            authority = _require_validation_authority(info, subject="require fiscal residency")
            return _coerce_fiscal_residency(value, authority=authority)
        raise ProfileAnswerTypeError("fiscal_residency must be a FiscalResidency member, string token, or blank")

    @field_validator("irpf_income_categories")
    @classmethod
    @pydantic_validation_boundary
    def _validate_irpf_income_categories(cls, value: str, info: ValidationInfo) -> str:
        authority = _optional_validation_authority(info)
        if authority is None:
            return _normalize_token_list(value)
        return _validate_irpf_income_categories_with_authority(value, authority=authority)

    @field_validator("declaration_roles")
    @classmethod
    @pydantic_validation_boundary
    def _validate_declaration_roles(cls, value: str, info: ValidationInfo) -> str:
        authority = _optional_validation_authority(info)
        if authority is None:
            return _normalize_token_list(value)
        return _validate_declaration_roles_with_authority(value, authority=authority)

    @field_validator("taxation_type", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_taxation_type(cls, value: object, info: ValidationInfo) -> OptionalTaxationType:
        return _parse_coded_enum(
            value,
            enum_cls=RentaDeclaracionType,
            info=info,
            subject="require taxation type",
            type_error="taxation_type must be a RentaDeclaracionType member, string token, or blank",
        )

    @field_validator("taxpayer_sex", "spouse_sex", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_sex_code(cls, value: object, info: ValidationInfo) -> OptionalSexCode:
        return _parse_coded_enum(
            value,
            enum_cls=RentaSexCode,
            info=info,
            subject="require sex code",
            type_error="sex code must be a RentaSexCode member, string token, or blank",
        )

    @field_validator("taxpayer_marital_status", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_marital_status(cls, value: object, info: ValidationInfo) -> OptionalMaritalStatus:
        return _parse_coded_enum(
            value,
            enum_cls=RentaMaritalStatus,
            info=info,
            subject="require marital status",
            type_error="taxpayer_marital_status must be a RentaMaritalStatus member, string token, or blank",
        )

    @field_validator("taxpayer_marriage_date")
    @classmethod
    @pydantic_validation_boundary
    def _validate_taxpayer_marriage_date(cls, value: str) -> str:
        from datetime import date

        if value == "":
            return value
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"taxpayer_marriage_date must be an ISO-8601 date (YYYY-MM-DD), got {value!r}") from exc
        return value

    @field_validator(
        "taxpayer_disability_grade",
        "spouse_disability_grade",
        mode="before",
    )
    @classmethod
    @pydantic_validation_boundary
    def _parse_disability_grade(cls, value: object, info: ValidationInfo) -> OptionalDisabilityGrade:
        return _parse_coded_enum(
            value,
            enum_cls=RentaDisabilityGrade,
            info=info,
            subject="require disability grade",
            type_error="disability grade must be a RentaDisabilityGrade member, string token, or blank",
        )

    @field_validator("incn_prior_12_months")
    @classmethod
    @pydantic_validation_boundary
    def _validate_incn_prior_12_months(cls, value: str) -> str:
        from decimal import Decimal, InvalidOperation

        if value == "":
            return value
        try:
            Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"incn_prior_12_months must be a decimal number, got {value!r}") from exc
        return value

    @field_validator("pago_fraccionado_art_40_3_elected", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_pago_fraccionado_art_40_3_elected(
        cls,
        value: object,
    ) -> OptionalWizardBool:
        return _parse_optional_bool_token(
            value,
            field_name="pago_fraccionado_art_40_3_elected",
        )

    @field_validator("new_entity_first_two_profit_periods", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _parse_new_entity_first_two_profit_periods(
        cls,
        value: object,
    ) -> OptionalWizardBool:
        return _parse_optional_bool_token(
            value,
            field_name="new_entity_first_two_profit_periods",
        )

    @field_validator("activity_start_date")
    @classmethod
    @pydantic_validation_boundary
    def _validate_activity_start_date(cls, value: str) -> str:
        from datetime import date

        if value == "":
            return value
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"activity_start_date must be an ISO-8601 date (YYYY-MM-DD), got {value!r}") from exc
        return value

    @field_validator("irpf_special_regime_start_date")
    @classmethod
    @pydantic_validation_boundary
    def _validate_irpf_special_regime_start_date(cls, value: str) -> str:
        from datetime import date

        if value == "":
            return value
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"special_regime_start_date must be an ISO-8601 date (YYYY-MM-DD), got {value!r}") from exc
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_spouse_fields_when_joint(self, info: ValidationInfo) -> SetupAnswers:
        # Only the married unit (Art. 82.1.1ª LIRPF) declares a spouse; a
        # single-parent unit (Art. 82.1.2ª) has none. An unstated situation
        # keeps the requirement, since the unit could be the married one.
        if self.taxation_type != RentaDeclaracionType.JOINT or self.spouse_tax_id:
            return self
        if not self.situacion_familiar:
            raise PydanticCustomError(
                "spouse_tax_id_required_joint",
                "spouse_tax_id is required when taxation_type is joint for a married family unit",
            )
        authority = _optional_validation_authority(info)
        if authority is None:
            return self
        single_parent_unit = situacion_familiar_monoparental_required(self.situacion_familiar, authority=authority)
        if not single_parent_unit:
            # A stable custom error type (not the generic ``value_error``) lets
            # the operator-facing boundary route this cross-field refusal to its
            # own localized message rather than the raw English text below.
            raise PydanticCustomError(
                "spouse_tax_id_required_joint",
                "spouse_tax_id is required when taxation_type is joint for a married family unit",
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_eu_eea_country_when_resident(self) -> SetupAnswers:
        if self.spouse_eu_eea_resident and not self.spouse_eu_eea_country:
            raise PydanticCustomError(
                "eu_eea_country_required",
                "spouse_eu_eea_country is required when spouse_eu_eea_resident is true",
            )
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate and normalize every governed-fact field against an explicit ``authority``."""
        selected = require_explicit_authority(authority, subject="SetupAnswers.validate_governed_facts")
        updates: dict[str, object] = {}

        if self.iva_regime != "":
            normalized_iva = _coerce_iva_regime(self.iva_regime.upper(), authority=selected)
            if normalized_iva != self.iva_regime or type(normalized_iva) is not type(self.iva_regime):
                updates["iva_regime"] = normalized_iva

        if self.tax_residence_ccaa == "":
            updates["tax_residence_ccaa"] = default_ccaa(authority=selected)
        else:
            normalized_ccaa = _coerce_ccaa(self.tax_residence_ccaa, authority=selected)
            if normalized_ccaa != self.tax_residence_ccaa:
                updates["tax_residence_ccaa"] = normalized_ccaa

        if self.entity_type != "":
            normalized_entity = _coerce_entity_type(self.entity_type, authority=selected)
            if normalized_entity != self.entity_type:
                updates["entity_type"] = normalized_entity

        if self.legal_entity_form != "":
            normalized_form = _coerce_legal_entity_form(self.legal_entity_form, authority=selected)
            if normalized_form != self.legal_entity_form:
                updates["legal_entity_form"] = normalized_form

        if self.irpf_estimation_regime != "":
            normalized_est = _coerce_irpf_estimation_regime(self.irpf_estimation_regime, authority=selected)
            if normalized_est != self.irpf_estimation_regime:
                updates["irpf_estimation_regime"] = normalized_est

        if self.irpf_activity_kind != "":
            normalized_kind = _coerce_irpf_activity_kind(self.irpf_activity_kind, authority=selected)
            if normalized_kind != self.irpf_activity_kind:
                updates["irpf_activity_kind"] = normalized_kind

        if self.situacion_familiar != "":
            normalized_sit = _coerce_situacion_familiar(self.situacion_familiar, authority=selected)
            if normalized_sit != self.situacion_familiar:
                updates["situacion_familiar"] = normalized_sit

        if self.irpf_special_regime != "":
            normalized_spec = _coerce_irpf_special_regime(self.irpf_special_regime, authority=selected)
            if normalized_spec != self.irpf_special_regime:
                updates["irpf_special_regime"] = normalized_spec

        if self.fiscal_residency != "":
            normalized_res = _coerce_fiscal_residency(self.fiscal_residency, authority=selected)
            if normalized_res != self.fiscal_residency:
                updates["fiscal_residency"] = normalized_res

        normalized_categories = _validate_irpf_income_categories_with_authority(
            self.irpf_income_categories,
            authority=selected,
        )
        if normalized_categories != self.irpf_income_categories:
            updates["irpf_income_categories"] = normalized_categories

        normalized_roles = _validate_declaration_roles_with_authority(self.declaration_roles, authority=selected)
        if normalized_roles != self.declaration_roles:
            updates["declaration_roles"] = normalized_roles

        if isinstance(self.taxation_type, RentaDeclaracionType):
            self.taxation_type.code_for(selected)
        if isinstance(self.taxpayer_sex, RentaSexCode):
            self.taxpayer_sex.code_for(selected)
        if isinstance(self.spouse_sex, RentaSexCode):
            self.spouse_sex.code_for(selected)
        if isinstance(self.taxpayer_marital_status, RentaMaritalStatus):
            self.taxpayer_marital_status.code_for(selected)
        if isinstance(self.taxpayer_disability_grade, RentaDisabilityGrade):
            self.taxpayer_disability_grade.code_for(selected)
        if isinstance(self.spouse_disability_grade, RentaDisabilityGrade):
            self.spouse_disability_grade.code_for(selected)

        single_parent_unit = bool(self.situacion_familiar) and situacion_familiar_monoparental_required(
            self.situacion_familiar,
            authority=selected,
        )
        if self.taxation_type == RentaDeclaracionType.JOINT and not single_parent_unit and not self.spouse_tax_id:
            raise ProfileAnswerTypeError(
                "spouse_tax_id is required when taxation_type is joint for a married family unit",
            )

        if updates:
            return self.model_copy(update=updates)
        return self


def _parse_coded_enum[EnumT: (RentaDeclaracionType, RentaSexCode, RentaMaritalStatus, RentaDisabilityGrade)](
    value: object,
    *,
    enum_cls: type[EnumT],
    info: ValidationInfo,
    subject: str,
    type_error: str,
) -> EnumT | Literal[""]:
    if value == "":
        return ""
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, str):
        semantic = next((member for member in enum_cls if member.value == value), None)
        if semantic is not None:
            return semantic
        authority = _require_validation_authority(info, subject=subject)
        return enum_cls.from_code(value, authority=authority)
    raise ProfileAnswerTypeError(type_error)


def _optional_validation_authority(info: ValidationInfo) -> GovernedFactSource | None:
    return authority_from_context(info.context) or governed_facts_in_scope()


def _require_validation_authority(info: ValidationInfo, *, subject: str) -> GovernedFactSource:
    explicit = authority_from_context(info.context)
    if explicit is not None:
        return explicit
    return require_governed_fact_authority(None, subject=subject)


def _normalize_token_list(value: str) -> str:
    return ",".join(token.strip() for token in value.split(",") if token.strip())


def _coerce_iva_regime(value: object, *, authority: GovernedFactSource) -> IVARegime:
    try:
        return require_iva_regime(value, authority=authority)
    except ValueError as exc:
        raise ProfileAnswerTypeError("iva_regime must be declared by the IVA facts registry") from exc


def _coerce_ccaa(value: object, *, authority: GovernedFactSource) -> CCAA:
    try:
        return require_ccaa(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("tax_residence_ccaa must be declared by the CCAA facts registry") from exc


def _coerce_entity_type(value: object, *, authority: GovernedFactSource) -> EntityType:
    try:
        return require_entity_type(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("entity_type must be declared by the facts registry") from exc


def _coerce_legal_entity_form(value: object, *, authority: GovernedFactSource) -> LegalEntityForm:
    try:
        return require_legal_entity_form(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("legal_entity_form must be declared by the facts registry") from exc


def _coerce_irpf_estimation_regime(value: object, *, authority: GovernedFactSource) -> IrpfEstimationRegime:
    try:
        return require_irpf_estimation_regime(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("irpf_estimation_regime must be declared by the facts registry") from exc


def _coerce_irpf_activity_kind(value: object, *, authority: GovernedFactSource) -> IrpfActivityKind:
    try:
        return require_irpf_activity_kind(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("irpf_activity_kind must be declared by the facts registry") from exc


def _coerce_situacion_familiar(value: object, *, authority: GovernedFactSource) -> SituacionFamiliar:
    try:
        return require_situacion_familiar(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("situacion_familiar must be declared by the facts registry") from exc


def _coerce_irpf_special_regime(value: object, *, authority: GovernedFactSource) -> IrpfSpecialRegime:
    try:
        return require_irpf_special_regime(value, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileAnswerTypeError("irpf_special_regime must be declared by the facts registry") from exc


def _coerce_fiscal_residency(value: object, *, authority: GovernedFactSource) -> FiscalResidency:
    try:
        return require_fiscal_residency(value, authority=authority)
    except ValueError as exc:
        raise ProfileAnswerTypeError("fiscal_residency must be declared by the residency facts registry") from exc


def _validate_irpf_income_categories_with_authority(value: str, *, authority: GovernedFactSource) -> str:
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    for token in tokens:
        try:
            require_irpf_income_category(token, authority=authority)
        except RegistryValidationError as exc:
            raise ProfileAnswerTypeError(
                "irpf_income_categories must contain only values declared by the income-category facts registry",
            ) from exc
    return ",".join(tokens)


def _validate_declaration_roles_with_authority(value: str, *, authority: GovernedFactSource) -> str:
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    for token in tokens:
        try:
            require_third_party_declaration_role(token, authority=authority)
        except RegistryValidationError as exc:
            raise ProfileAnswerTypeError(
                "declaration_roles must contain only values declared by the facts registry",
            ) from exc
    return ",".join(tokens)


def setup_answers_defaults(authority: GovernedFactSource) -> dict[str, object]:
    """Return registry-governed default values for :class:`SetupAnswers`."""
    selected = require_explicit_authority(authority, subject="setup_answers_defaults")
    return {"tax_residence_ccaa": default_ccaa(authority=selected)}


def validate_setup_answers(answers: SetupAnswers, *, authority: GovernedFactSource) -> SetupAnswers:
    """Validate and normalize ``answers`` against an explicit ``authority``."""
    return validate_governed_model(answers, authority=authority, recursive=False)


def create_setup_answers(*, authority: GovernedFactSource, **fields: object) -> SetupAnswers:
    """Construct :class:`SetupAnswers`, fill governed defaults, and validate against ``authority``."""
    selected = require_explicit_authority(authority, subject="create_setup_answers")
    merged = fill_governed_defaults(fields, authority=selected, defaults=setup_answers_defaults)
    return load_governed_model(SetupAnswers, merged, authority=selected, recursive=False)


def load_setup_answers(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> SetupAnswers:
    """Load :class:`SetupAnswers` from a mapping/object and validate against ``authority``."""
    return load_governed_model(
        SetupAnswers,
        data,
        authority=authority,
        defaults=setup_answers_defaults,
        strict=strict,
        recursive=False,
    )


def load_setup_answers_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> SetupAnswers:
    """Load :class:`SetupAnswers` from JSON text/bytes and validate against ``authority``."""
    return load_governed_model_json(
        SetupAnswers,
        payload,
        authority=authority,
        defaults=setup_answers_defaults,
        strict=strict,
        recursive=False,
    )


__all__ = [
    "ART109_COVERAGE_PROFILE_PATH",
    "EJERCICIO_STATED_PROFILE_PATHS",
    "PROFILE_OUTPUT_LANGUAGE_PATH",
    "WHOLE_EJERCICIO_PROFILE_PATHS",
    "SetupAnswers",
    "create_setup_answers",
    "load_setup_answers",
    "load_setup_answers_json",
    "setup_answers_defaults",
    "validate_setup_answers",
]
