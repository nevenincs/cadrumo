"""Profile construction helpers for deadline and schedule consumers.

The helper projects a ``ProfileRecord.values``-shaped mapping into an
:class:`TaxpayerProfile` through
:func:`~cadrumo.domain.deadlines.setup_answer_projection.project_setup_answers`, which reads
stored facts by their profile path and applies the canonical-token
parsing every field declares.

The projection deliberately depends on the registry answer declarations and
not on any interactive surface. Deciding which modelos a taxpayer must file is
a regulatory computation that runs on stored facts; when it instead walked
the terminal wizard's question catalogue, a schedule could not be
computed in a process that had never built a setup UI, and the UI could
not be replaced without moving the tax logic with it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TypedDict

from pydantic import ValidationError

from ...core.aggregation import ThirdPartyDeclarationRole
from ...core.modelo import Modelo
from ...core.parsing.dates import parse_date
from ...core.parsing.utils import parse_bool
from ...core.period import Period
from ..calculations.registry.errors import RegistryValidationError
from ..calculations.registry.governed_fact_boundary import validate_governed_model
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.irpf_income_categories import (
    irpf_income_category_actividad_economica_token,
    require_irpf_income_category,
)
from ..calculations.registry.irpf_regimes import require_irpf_special_regime
from ..calculations.registry.iva_regime_vocabulary import (
    default_iva_regime,
    iva_regime_no_aplica_token,
    iva_regime_recargo_equivalencia_token,
    iva_regime_simplificado_token,
    require_iva_regime,
    resolve_iva_regime_catalogue,
)
from ..calculations.registry.m303_schema_vocabulary import (
    m303_general_only_regime_composition,
    m303_regime_composition_choices,
    m303_tax_territory_choices,
    require_m303_regime_composition,
    require_m303_tax_territory,
)
from ..calculations.registry.renta_codes_catalogue import require_fiscal_residency
from ..calculations.registry.third_party_declaration_roles import require_third_party_declaration_role
from ..contribuyente.entity_type import EntityType, LegalEntityForm, entity_type_natural_person_token
from ..contribuyente.renta_codes import FiscalResidency
from ..user_profile.quarter_sets import parse_quarter_set
from ..user_profile.setup_answers import SetupAnswers
from ..user_profile.values import section_field_key
from .errors import ProfileError
from .models import (
    CrossPeriodGroupMemberRoster,
    IrpfActivityKind,
    IrpfEstimationRegime,
    IrpfIncomeCategory,
    IrpfSpecialRegime,
    IVARegime,
    M303RegimeComposition,
    M303TaxTerritory,
    ModeloEnrollment,
    ModeloIVAProfile,
    TaxpayerProfile,
)
from .setup_answer_projection import project_setup_answers, unreadable_profile_facts


def taxpayer_profile_from_mapping(
    values: Mapping[str, object],
    *,
    tax_id_default: str,
    iva_regime_default: IVARegime | None = None,
    withhold_unanswered_iva_block: bool = False,
    authority: GovernedFactSource | None = None,
) -> TaxpayerProfile:
    """Build an :class:`TaxpayerProfile` from a profile-values mapping.

    The mapping is projected through the descriptor's
    ``project_answers`` so canonical-token semantics for every
    boolean / select / text field stay in lockstep with the wizard's
    on-prompt validation. Missing identity fields fall back to
    ``tax_id_default``. Missing IVA regime falls back to
    ``NO_APLICA`` for natural persons without economic-activity income
    and to ``iva_regime_default`` for profiles that still require an
    IVA regime declaration.

    A claimed Modelo IVA block that still leaves one of its required facts
    unanswered is refused, because a calculation or filing built on it would
    have to guess the answer. A read model that must still show everything the
    answered facts decide passes ``withhold_unanswered_iva_block``: the
    unanswered paths are then named in
    :attr:`TaxpayerProfile.iva_block_unanswered_paths`, an unanswered yes/no
    fact stays ``None`` in the block, and a block missing its territory or
    composition is left out, so the consumer can report what depends on them
    as undetermined instead of failing whole.
    """
    selected = require_governed_fact_authority(authority, subject="taxpayer profile from mapping")
    iva_regime_default = (
        default_iva_regime(authority=selected)
        if iva_regime_default is None
        else require_iva_regime(iva_regime_default, authority=selected)
    )
    canonical, padded = _canonicalize_and_pad(values, tax_id_default=tax_id_default)
    typed = project_setup_answers(padded, authority=selected)
    try:
        profile = _build_taxpayer_profile(
            canonical,
            typed,
            tax_id_default=tax_id_default,
            iva_regime_default=iva_regime_default,
            withhold_unanswered_iva_block=withhold_unanswered_iva_block,
            authority=selected,
        )
        return validate_governed_model(profile, authority=selected)
    except ValidationError as error:
        raise unreadable_profile_facts(error, authority=selected) from None


def _canonicalize_and_pad(
    values: Mapping[str, object],
    *,
    tax_id_default: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """Coerce ``values`` to canonical-token strings and pad it for projection.

    Returns ``(canonical, padded)``: ``canonical`` is the raw mapping
    stringified to canonical tokens (used throughout the caller to read back
    individual fields); ``padded`` layers the identity/activity defaults and
    bare-flag forwarding ``project_answers`` needs to run its strict
    validation against a well-formed shape.
    """
    canonical = _canonicalize_values(values)
    padded = _pad_projection_values(canonical, tax_id_default=tax_id_default)
    _forward_bare_profile_flags(canonical, padded)
    return canonical, padded


def _canonicalize_values(values: Mapping[str, object]) -> dict[str, str]:
    """Stringify profile facts and normalize the IVA selector token."""
    canonical: dict[str, str] = {key: _stringify(raw) for key, raw in values.items()}
    if bool(canonical.get("iva.regime")):
        canonical["iva.regime"] = canonical["iva.regime"].strip().upper().replace("-", "_")
    return canonical


def _pad_projection_values(canonical: Mapping[str, str], *, tax_id_default: str) -> dict[str, str]:
    """Add only the structural values required by strict answer projection."""
    padded = dict(canonical)
    padded.setdefault("identity.tax_id", canonical.get("tax.id") or tax_id_default)
    padded.setdefault("activities.description", canonical.get("activity") or "schedule-only")
    if "tax.id" in canonical and "identity.tax_id" not in canonical:
        padded["identity.tax_id"] = canonical["tax.id"]
    if "activity" in canonical and "activities.description" not in canonical:
        padded["activities.description"] = canonical["activity"]
    return padded


_BARE_PROFILE_FLAG_KEYS: tuple[tuple[str, str], ...] = (
    ("has_employees", "withholding.has_employees"),
    ("colegio_concertado", "withholding.colegio_concertado"),
    ("pays_professionals_with_retencion", "withholding.pays_professionals_with_retencion"),
    ("art109_activity_income_withholding_ge_70pct", "irpf.art109_activity_income_withholding_ge_70pct"),
    ("pays_rent_with_retencion", "withholding.pays_rent_with_retencion"),
    ("pays_capital_income_with_retencion", "withholding.pays_capital_income_with_retencion"),
    ("pays_non_resident_income_with_retencion", "withholding.pays_non_resident_income_with_retencion"),
    ("does_intracomunitario", "iva.does_intracomunitario"),
    ("bienes_extranjero_above_threshold", "obligations.bienes_extranjero_above_threshold"),
    ("monedas_virtuales_extranjero_above_threshold", "obligations.monedas_virtuales_extranjero_above_threshold"),
    ("patrimonio_declaration_threshold_met", "obligations.patrimonio_declaration_threshold_met"),
    (
        "premio_loteria_gravamen_especial_sin_retencion",
        "obligations.premio_loteria_gravamen_especial_sin_retencion",
    ),
    ("enrollment.large_company", "censo.large_company"),
    ("enrollment.public_administration_budget_gt_6000000", "censo.public_administration_budget_gt_6000000"),
)


def _forward_bare_profile_flags(canonical: Mapping[str, str], padded: dict[str, str]) -> None:
    """Forward schema ``model_selectors`` flag aliases to the canonical wizard paths."""
    for bare, canonical_key in _BARE_PROFILE_FLAG_KEYS:
        if bare in canonical and canonical_key not in canonical:
            padded[canonical_key] = canonical[bare]


class _ObjectiveEstimationFields(TypedDict):
    objective_estimation_prior_year_gross_income_eur: Decimal | None
    objective_estimation_prior_year_invoice_gross_income_eur: Decimal | None
    objective_estimation_prior_year_agri_livestock_forest_gross_eur: Decimal | None
    objective_estimation_prior_year_purchases_eur: Decimal | None


class _ProfileAxisFields(TypedDict):
    tax_id: str
    entity_type: EntityType | None
    declaration_roles: frozenset[ThirdPartyDeclarationRole]
    legal_entity_form: LegalEntityForm | None
    irpf_income_categories: frozenset[IrpfIncomeCategory]
    irpf_estimation_regime: IrpfEstimationRegime | None
    irpf_activity_kind: IrpfActivityKind | None
    iva_regime: IVARegime


class _ProfileWithholdingFields(TypedDict):
    has_employees: bool | None
    colegio_concertado: bool | None
    pays_professionals_with_retencion: bool | None
    art109_activity_income_withholding_ge_70pct: bool | None
    pays_rent_with_retencion: bool | None
    pays_capital_income_with_retencion: bool | None
    pays_non_resident_income_with_retencion: bool | None


class _ProfileObligationFields(TypedDict):
    does_intracomunitario: bool | None
    third_party_transactions_above_347_threshold: bool | None
    bienes_extranjero_above_threshold: bool | None
    monedas_virtuales_extranjero_above_threshold: bool | None
    patrimonio_declaration_threshold_met: bool | None
    premio_loteria_gravamen_especial_sin_retencion: bool | None
    premio_loteria_gravamen_especial_trimestres: frozenset[str] | None


class _ProfileRelationshipFields(TypedDict):
    iva: ModeloIVAProfile | None
    iva_block_unanswered_paths: tuple[str, ...]
    cross_period_group_member_rosters: tuple[CrossPeriodGroupMemberRoster, ...]
    enrollment: ModeloEnrollment


class _ProfileActivityFields(TypedDict):
    activity_start_date: date | None
    activity_end_date: date | None
    incn_prior_12_months: Decimal | None
    regimen_entidades_navieras_tonelaje: bool | None


class _ProfileEstablishmentFields(TypedDict):
    iae_epigraph: str
    activity_iae_epigraphs: tuple[str | None, ...]


class _ProfileRegimeFields(TypedDict):
    irpf_special_regime: IrpfSpecialRegime | None
    special_regime_start_date: date | None
    fiscal_residency: FiscalResidency | None
    country_of_fiscal_residence: str | None


class _ProfileRepresentativeFields(TypedDict):
    representante_fiscal_nif: str | None
    representante_fiscal_nombre: str | None


def _objective_estimation_fields(canonical: Mapping[str, str]) -> _ObjectiveEstimationFields:
    """Return the estimación objetiva ``TaxpayerProfile`` kwargs.

    Groups the prior-year gross-income and purchase figures that bound the
    régimen de módulos exclusion limits, keeping this cohesive field family
    out of the main constructor call.
    """
    return _ObjectiveEstimationFields(
        objective_estimation_prior_year_gross_income_eur=_parse_decimal(
            canonical.get("irpf.objective_estimation_prior_year_gross_income_eur"),
        ),
        objective_estimation_prior_year_invoice_gross_income_eur=_parse_decimal(
            canonical.get("irpf.objective_estimation_prior_year_invoice_gross_income_eur"),
        ),
        objective_estimation_prior_year_agri_livestock_forest_gross_eur=_parse_decimal(
            canonical.get("irpf.objective_estimation_prior_year_agri_livestock_forest_gross_eur"),
        ),
        objective_estimation_prior_year_purchases_eur=_parse_decimal(
            canonical.get("irpf.objective_estimation_prior_year_purchases_eur"),
        ),
    )


def _build_taxpayer_profile(
    canonical: dict[str, str],
    typed: SetupAnswers,
    *,
    tax_id_default: str,
    iva_regime_default: IVARegime,
    withhold_unanswered_iva_block: bool,
    authority: GovernedFactSource,
) -> TaxpayerProfile:
    """Assemble the profile from ordered, domain-specific field families."""
    return TaxpayerProfile(
        **_resolve_profile_axes(
            canonical,
            typed,
            tax_id_default=tax_id_default,
            iva_regime_default=iva_regime_default,
            authority=authority,
        ),
        **_resolve_profile_withholding_fields(typed),
        **_objective_estimation_fields(canonical),
        **_resolve_profile_obligation_fields(typed),
        **_resolve_profile_relationship_fields(
            canonical, typed, withhold_unanswered_iva_block=withhold_unanswered_iva_block, authority=authority
        ),
        **_resolve_profile_activity_fields(canonical),
        **_resolve_profile_establishment_fields(canonical),
        **_resolve_profile_regime_fields(canonical, typed, authority=authority),
        **_resolve_profile_representative_fields(canonical),
    )


def _resolve_profile_axes(
    canonical: Mapping[str, str],
    typed: SetupAnswers,
    *,
    tax_id_default: str,
    iva_regime_default: IVARegime,
    authority: GovernedFactSource,
) -> _ProfileAxisFields:
    """Resolve identity, tax axes, and the profile-level IVA default."""
    entity_type = typed.entity_type or None
    legal_entity_form = typed.legal_entity_form or None
    declaration_roles = _resolve_declaration_roles(typed.declaration_roles, authority=authority)
    estimation_regime = typed.irpf_estimation_regime or None
    activity_kind = typed.irpf_activity_kind or None
    income_categories = _income_categories_with_proven_activity(
        _resolve_income_categories(typed.irpf_income_categories, authority=authority),
        entity_type=entity_type,
        activity_axis_declared=estimation_regime is not None or activity_kind is not None,
        authority=authority,
    )
    tax_id = canonical.get("identity.tax_id") or canonical.get("tax.id") or tax_id_default
    iva_regime = _resolve_iva_regime(
        canonical.get("iva.regime"),
        _default_iva_regime_for_profile(
            entity_type=entity_type,
            income_categories=income_categories,
            configured_default=iva_regime_default,
            authority=authority,
        ),
        authority=authority,
    )
    return {
        "tax_id": tax_id,
        "entity_type": entity_type,
        "declaration_roles": declaration_roles,
        "legal_entity_form": legal_entity_form,
        "irpf_income_categories": income_categories,
        "irpf_estimation_regime": estimation_regime,
        "irpf_activity_kind": activity_kind,
        "iva_regime": iva_regime,
    }


def _resolve_profile_withholding_fields(typed: SetupAnswers) -> _ProfileWithholdingFields:
    """Project the withholding answers that are already typed by SetupAnswers."""
    colegio_concertado = typed.colegio_concertado if isinstance(typed.colegio_concertado, bool) else None
    return {
        "has_employees": _declared_bool(typed.has_employees),
        "colegio_concertado": colegio_concertado,
        "pays_professionals_with_retencion": _declared_bool(typed.pays_professionals_with_retencion),
        "art109_activity_income_withholding_ge_70pct": _declared_bool(
            typed.art109_activity_income_withholding_ge_70pct,
        ),
        "pays_rent_with_retencion": _declared_bool(typed.pays_rent_with_retencion),
        "pays_capital_income_with_retencion": _declared_bool(typed.pays_capital_income_with_retencion),
        "pays_non_resident_income_with_retencion": _declared_bool(typed.pays_non_resident_income_with_retencion),
    }


def _declared_bool(value: object) -> bool | None:
    """Keep a typed yes/no answer and read the blank sentinel as unanswered."""
    return value if isinstance(value, bool) else None


def _resolve_profile_obligation_fields(typed: SetupAnswers) -> _ProfileObligationFields:
    """Project the obligation flags that are already typed by SetupAnswers."""
    return {
        "does_intracomunitario": _declared_bool(typed.does_intracomunitario),
        "third_party_transactions_above_347_threshold": _declared_bool(
            typed.third_party_transactions_above_347_threshold,
        ),
        "bienes_extranjero_above_threshold": _declared_bool(typed.bienes_extranjero_above_threshold),
        "monedas_virtuales_extranjero_above_threshold": _declared_bool(
            typed.monedas_virtuales_extranjero_above_threshold,
        ),
        "patrimonio_declaration_threshold_met": _declared_bool(typed.patrimonio_declaration_threshold_met),
        "premio_loteria_gravamen_especial_sin_retencion": _declared_bool(
            typed.premio_loteria_gravamen_especial_sin_retencion,
        ),
        "premio_loteria_gravamen_especial_trimestres": parse_quarter_set(
            typed.premio_loteria_gravamen_especial_trimestres,
        ),
    }


def _resolve_profile_relationship_fields(
    canonical: Mapping[str, str],
    typed: SetupAnswers,
    *,
    withhold_unanswered_iva_block: bool,
    authority: GovernedFactSource,
) -> _ProfileRelationshipFields:
    """Resolve IVA detail, grouped rosters, and enrollment facts."""
    unanswered = modelo_iva_unanswered_paths(canonical, authority=authority) if withhold_unanswered_iva_block else ()
    return {
        "iva": _resolve_modelo_iva_profile(canonical, typed, unanswered=unanswered, authority=authority),
        "iva_block_unanswered_paths": unanswered,
        "cross_period_group_member_rosters": _parse_cross_period_group_member_rosters(canonical),
        "enrollment": ModeloEnrollment(
            large_company=_declared_bool(typed.enrollment_large_company),
            public_administration_budget_gt_6000000=typed.enrollment_public_administration_budget_gt_6000000,
        ),
    }


def _resolve_profile_activity_fields(canonical: Mapping[str, str]) -> _ProfileActivityFields:
    """Resolve activity dates, the prior-year INCN amount and the navieras tonelaje regime."""
    return {
        "activity_start_date": profiles_parse_date(canonical.get("censo.activity_start_date")),
        "activity_end_date": profiles_parse_date(canonical.get("censo.activity_end_date")),
        "incn_prior_12_months": _parse_decimal(canonical.get("taxpayer_type.incn_prior_12_months")),
        "regimen_entidades_navieras_tonelaje": parse_bool(
            canonical.get("taxpayer_type.regimen_entidades_navieras_tonelaje"),
        ),
    }


_ACTIVITY_IAE_EPIGRAPH_PATH = "activities.iae_epigraph"


def _activity_iae_epigraphs(canonical: Mapping[str, str]) -> tuple[str | None, ...]:
    """Return every declared activity row's IAE epigraph, in row order.

    Rows live at ``activities.INDEX.iae_epigraph``, and the setup wizard writes
    a single implicit row without an index. Both spellings reduce to the same
    field through :func:`domain.user_profile.values.section_field_key`, so the
    rows are collected by that reduction rather than by a second path grammar.
    The implicit row comes first and indexed rows follow numerically, matching
    the order a profile surface shows them in. A row recording no epigraph
    contributes ``None``: a rule reading these must tell an unclassified
    activity apart from one classified elsewhere.
    """
    rows: list[tuple[int, str | None]] = []
    for path, value in canonical.items():
        if section_field_key(path) != _ACTIVITY_IAE_EPIGRAPH_PATH:
            continue
        index = path.removeprefix("activities.").removesuffix(".iae_epigraph")
        rows.append((int(index) + 1 if index.isdigit() else 0, value.strip() or None))
    return tuple(epigraph for _, epigraph in sorted(rows, key=lambda row: row[0]))


def _resolve_profile_establishment_fields(canonical: Mapping[str, str]) -> _ProfileEstablishmentFields:
    """Resolve the activity epigraph, as the unindexed scalar and as every declared row."""
    return {
        "iae_epigraph": canonical.get(_ACTIVITY_IAE_EPIGRAPH_PATH, ""),
        "activity_iae_epigraphs": _activity_iae_epigraphs(canonical),
    }


def _resolve_profile_regime_fields(
    canonical: Mapping[str, str],
    typed: SetupAnswers,
    *,
    authority: GovernedFactSource,
) -> _ProfileRegimeFields:
    """Resolve special-regime and fiscal-residency fallback facts."""
    # Prefer typed wizard answers; fall back to canonical path-keyed values so
    # persisted facts remain reachable before a wizard question is added.
    return {
        "irpf_special_regime": _resolve_special_regime(
            typed.irpf_special_regime or canonical.get("irpf.special_regime", ""),
            authority=authority,
        ),
        "special_regime_start_date": profiles_parse_date(
            typed.irpf_special_regime_start_date or canonical.get("irpf.special_regime_start_date"),
        ),
        "fiscal_residency": _resolve_fiscal_residency(
            typed.fiscal_residency or canonical.get("taxpayer_type.fiscal_residency", ""),
            authority=authority,
        ),
        "country_of_fiscal_residence": _coerce_country_code(
            typed.country_of_fiscal_residence or canonical.get("taxpayer_type.country_of_fiscal_residence", ""),
        ),
    }


def _resolve_profile_representative_fields(canonical: Mapping[str, str]) -> _ProfileRepresentativeFields:
    """Resolve optional fiscal-representative identity facts."""
    return {
        "representante_fiscal_nif": canonical.get("taxpayer_type.representante_fiscal_nif") or None,
        "representante_fiscal_nombre": canonical.get("taxpayer_type.representante_fiscal_nombre") or None,
    }


def _resolve_m303_tax_territory(raw: str, *, authority: GovernedFactSource) -> M303TaxTerritory:
    try:
        accepted = ", ".join(sorted(token.value for token in m303_tax_territory_choices(authority=authority)))
    except RegistryValidationError as exc:
        raise ProfileError("Modelo IVA tax-territory vocabulary is unavailable from the facts registry") from exc
    if not raw.strip():
        raise ProfileError(
            f"tax_residence.jurisdiction_scope must be explicitly declared for Modelo IVA; accepted values: {accepted}",
        )
    try:
        return require_m303_tax_territory(raw, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileError(
            f"unsupported tax_residence.jurisdiction_scope {raw!r}; accepted values: {accepted}",
        ) from exc


def _accepted_m303_regime_composition(*, authority: GovernedFactSource) -> str:
    try:
        return ", ".join(sorted(token.value for token in m303_regime_composition_choices(authority=authority)))
    except RegistryValidationError as exc:
        raise ProfileError("Modelo IVA regime-composition vocabulary is unavailable from the facts registry") from exc


#: Every profile path whose presence claims the Modelo IVA block.
#:
#: The claiming set and :data:`MODELO_IVA_BLOCK_REQUIRED_PATHS` are one
#: family read from both directions: declaring any path here obliges every
#: path there. Consumers that gate a surface on the block -- the wizard's
#: question visibility, profile completeness -- need the membership set
#: itself, not only the mapping-shaped
#: :func:`profile_claims_modelo_iva_block` predicate over it.
MODELO_IVA_BLOCK_CLAIMING_PATHS: frozenset[str] = frozenset(
    {
        "iva.regime",
        "iva.roi_enrolled",
        "iva.oss_enrolled",
        "iva.distance_sales_art_73_threshold_exceeded",
        "iva.distance_sales_art_73_destination_option",
        "iva.group_member_enrolled",
        "iva.group_dominant_entity_enrolled",
        "iva.sii_enrolled",
        "iva.redeme_enrolled",
        "iva.intracommunity_operations_exceed_50000_eur",
        "iva.m303_regime_composition",
        "iva.cash_accounting_regime_enrolled",
        "iva.voluntary_sii_enrolled",
        "iva.hydrocarbon_deposit_advance_payment_deduction_entitled",
    },
)

#: Booleans a claimed IVA block must state either way.
#:
#: Undeclared is not the same answer as "no" for these four: each selects a
#: filing obligation or a deduction entitlement, so defaulting an unanswered
#: one to ``False`` would file a taxpayer out of a regime they never spoke
#: about. The other six enrolments carry the same distinction without the
#: refusal: the projection keeps an unanswered one as ``None`` so the
#: obligation it gates reports incomplete instead of refusing the whole
#: block, because those modelos are decided per modelo rather than per
#: block.
_MODELO_IVA_REQUIRED_BOOL_PATHS = (
    "iva.redeme_enrolled",
    "iva.cash_accounting_regime_enrolled",
    "iva.voluntary_sii_enrolled",
    "iva.hydrocarbon_deposit_advance_payment_deduction_entitled",
)

#: Every path :func:`_resolve_modelo_iva_profile` refuses to build without.
#:
#: Declared beside the resolver that enforces it so the readiness surfaces
#: and the resolver read ONE answer. They did not: the resolver hard-required
#: six facts while profile completeness knew of none of them, so a profile
#: declaring any IVA fact was reported ready and then refused two commands
#: later by a resolver naming a path no surface had asked for.
MODELO_IVA_BLOCK_REQUIRED_PATHS: tuple[str, ...] = (
    "iva.m303_regime_composition",
    "tax_residence.jurisdiction_scope",
    *_MODELO_IVA_REQUIRED_BOOL_PATHS,
)


def profile_claims_modelo_iva_block(values: Mapping[str, object]) -> bool:
    """Report whether ``values`` declares any fact owned by the Modelo IVA block.

    Presence is value-bearing, not truth-bearing: answering "no" to an IVA
    enrolment still claims the block, because declining a regime is a
    declaration about IVA. Only an absent or blank path leaves it unclaimed.
    A stable order gives tracked mappings the same reads before the first declaration.
    """
    return any(_declared(values.get(path)) for path in sorted(MODELO_IVA_BLOCK_CLAIMING_PATHS))


def modelo_iva_profile_required_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return the profile paths a claimed Modelo IVA block obliges ``values`` to carry.

    Empty when no IVA fact is declared at all, so a taxpayer with no IVA
    obligation is never asked for one. The hydrocarbon deposit entitlement is
    owed only by a monthly filer, see :func:`owes_hydrocarbon_deposit_entitlement`.
    """
    if not profile_claims_modelo_iva_block(values):
        return ()
    waived = {
        *(
            ("iva.m303_regime_composition",)
            if _is_pure_recargo_equivalencia(values, authority=authority)
            or _implied_m303_regime_composition(values, authority=authority) is not None
            else ()
        ),
        *(() if owes_hydrocarbon_deposit_entitlement(values) else (HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,)),
    }
    return tuple(path for path in MODELO_IVA_BLOCK_REQUIRED_PATHS if path not in waived)


#: Whether the filer may deduct the IVA pago a cuenta paid on leaving fuel from
#: a non-customs deposit (LIVA art. 19.5º, Anexo Undécimo 3.º b).
HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH = "iva.hydrocarbon_deposit_advance_payment_deduction_entitled"


def owes_hydrocarbon_deposit_entitlement(values: Mapping[str, object]) -> bool:
    """Report whether ``values`` must state the hydrocarbon deposit deduction entitlement.

    The Modelo 303 design asks it only in the monthly periods from 02 on and
    prints 0 for every quarterly period, so only a filer the monthly schedule
    selects (REDEME or a large company, stated yes) ever answers it.
    """
    # The stated facts the registry's monthly Modelo 303 schedule selects on
    # (RIVA arts. 30 and 71.3).
    return any(_stated_yes(values.get(path)) for path in ("iva.redeme_enrolled", FILING_CADENCE_LARGE_COMPANY_PATH))


def modelo_iva_unanswered_paths(values: Mapping[str, object], *, authority: GovernedFactSource) -> tuple[str, ...]:
    """Return the paths a claimed Modelo IVA block obliges ``values`` to carry but leaves unanswered.

    In :data:`MODELO_IVA_BLOCK_REQUIRED_PATHS` order; empty when the block is
    unclaimed or complete.
    """
    return tuple(
        path
        for path in modelo_iva_profile_required_paths(values, authority=authority)
        if not _declared(values.get(path))
    )


#: The large-company condition (LIVA art. 121 volume, RIVA art. 71.3) decides
#: whether Modelos 303, 111, 115, 123 and 216 are filed monthly or quarterly;
#: until it is stated no filing window of theirs can be dated.
FILING_CADENCE_LARGE_COMPANY_PATH = "censo.large_company"

#: The withholding payer facts whose stated "yes" makes one of those
#: withholding self-assessments owed.
_CADENCE_DECIDED_PAYER_FACT_PATHS: tuple[str, ...] = (
    "withholding.has_employees",
    "withholding.pays_professionals_with_retencion",
    "withholding.pays_rent_with_retencion",
    "withholding.pays_capital_income_with_retencion",
    "withholding.pays_non_resident_income_with_retencion",
)


def filing_cadence_profile_required_paths(values: Mapping[str, object]) -> tuple[str, ...]:
    """Return the cadence facts ``values`` must carry before its periodic deadlines can be dated.

    The large-company condition is owed once the profile claims the Modelo IVA
    block or states that it pays withholding-subject income; a profile with
    neither files none of the modelos whose cadence it decides.
    """
    if profile_claims_modelo_iva_block(values) or any(
        _stated_yes(values.get(path)) for path in _CADENCE_DECIDED_PAYER_FACT_PATHS
    ):
        return (FILING_CADENCE_LARGE_COMPANY_PATH,)
    return ()


def _stated_yes(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def iva_regime_owes_m303_regime_composition(regime: str, *, authority: GovernedFactSource) -> bool:
    """Report whether a filer declaring ``regime`` and no composition still owes the Modelo 303 composition.

    False when the regime settles it (a general-regime filer) or leaves nothing for it to
    describe (a pure recargo de equivalencia retailer); the question-asking surfaces gate on
    this so they ask exactly what :func:`modelo_iva_profile_required_paths` demands.
    """
    values = {"iva.regime": regime}
    return not (
        _is_pure_recargo_equivalencia(values, authority=authority)
        or _implied_m303_regime_composition(values, authority=authority) is not None
    )


def _declared(value: object) -> bool:
    return value is not None and bool(str(value).strip())


def _required_iva_bool(value: object, *, path: str) -> bool:
    if not isinstance(value, bool):
        raise ProfileError(f"{path} must be explicitly declared as yes or no; it is currently undeclared")
    return value


def _is_pure_recargo_equivalencia(values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Report whether the declared IVA regime is the recargo de equivalencia and no composition is stated.

    A retailer whose only regime is the recargo de equivalencia is charged the recargo by its
    supplier and files no Modelo 303 for those activities (LIVA arts. 154-163), so the
    composition of general and simplified regimes in that modelo has nothing to describe.
    A composition stated alongside the regime is still honoured.
    """
    token = _undeclared_composition_regime_token(values)
    if token is None:
        return False
    try:
        return token == iva_regime_recargo_equivalencia_token(authority=authority)
    except RegistryValidationError:
        return False


def _implied_m303_regime_composition(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> M303RegimeComposition | None:
    """Return the composition a declared regime settles when no composition is stated.

    Every supported Modelo 303 design answers the "tributa exclusivamente en
    régimen simplificado" field of a general-regime filer with "3" NO (sólo RG),
    so a self-assessing regime other than the simplified one files under the
    general regime alone. The simplified regime settles nothing: its filer may
    also carry general-regime activities (LIVA art. 122.Dos.1.º) and must say
    whether the composition is simplified only or mixed.
    """
    token = _undeclared_composition_regime_token(values)
    if token is None:
        return None
    try:
        catalogue = resolve_iva_regime_catalogue(authority=authority)
        if token not in catalogue.self_assessment_tokens or token == iva_regime_simplificado_token(authority=authority):
            return None
        return m303_general_only_regime_composition(authority=authority)
    except RegistryValidationError:
        return None


def _undeclared_composition_regime_token(values: Mapping[str, object]) -> str | None:
    """Return the declared IVA regime token when no composition is stated, else ``None``."""
    if _declared(values.get("iva.m303_regime_composition")):
        return None
    raw = values.get("iva.regime")
    if not _declared(raw):
        return None
    return str(raw).strip().upper().replace("-", "_")


def _resolve_m303_regime_composition(
    canonical: Mapping[str, str], typed: SetupAnswers, *, authority: GovernedFactSource
) -> M303RegimeComposition | None:
    """Resolve the Modelo 303 composition: declared, settled by the regime, or none for a recargo retailer."""
    if not typed.iva_m303_regime_composition:
        implied = _implied_m303_regime_composition(canonical, authority=authority)
        if implied is not None:
            return implied
        if _is_pure_recargo_equivalencia(canonical, authority=authority):
            return None
        raise ProfileError(
            f"iva.m303_regime_composition must be explicitly declared for Modelo IVA; "
            f"accepted values: {_accepted_m303_regime_composition(authority=authority)}",
        )
    try:
        return require_m303_regime_composition(typed.iva_m303_regime_composition, authority=authority)
    except RegistryValidationError as exc:
        raise ProfileError(
            f"unsupported iva.m303_regime_composition {typed.iva_m303_regime_composition!r}; "
            f"accepted values: {_accepted_m303_regime_composition(authority=authority)}",
        ) from exc


def _resolve_modelo_iva_profile(
    canonical: Mapping[str, str],
    typed: SetupAnswers,
    *,
    unanswered: tuple[str, ...] = (),
    authority: GovernedFactSource,
) -> ModeloIVAProfile | None:
    """Build an IVA block only when a block-owned fact is explicitly present.

    ``unanswered`` names the required paths a read projection admits as
    unanswered. A yes/no fact among them stays ``None``; the territory or the
    composition among them leaves no block to build.
    """
    if not profile_claims_modelo_iva_block(canonical):
        return None
    if not set(unanswered) <= set(_MODELO_IVA_REQUIRED_BOOL_PATHS):
        return None

    def required_yes_no(value: object, *, path: str) -> bool | None:
        return None if path in unanswered else _required_iva_bool(value, path=path)

    composition = _resolve_m303_regime_composition(canonical, typed, authority=authority)
    return ModeloIVAProfile(
        tax_territory=_resolve_m303_tax_territory(typed.tax_residence_jurisdiction_scope, authority=authority),
        regime_composition=composition,
        roi_enrolled=_declared_bool(typed.iva_roi_enrolled),
        oss_enrolled=_declared_bool(typed.iva_oss_enrolled),
        group_member_enrolled=_declared_bool(typed.iva_group_member_enrolled),
        group_dominant_entity_enrolled=_declared_bool(typed.iva_group_dominant_entity_enrolled),
        sii_enrolled=_declared_bool(typed.iva_sii_enrolled),
        redeme_enrolled=required_yes_no(typed.iva_redeme_enrolled, path="iva.redeme_enrolled"),
        intracommunity_operations_exceed_50000_eur=_declared_bool(
            typed.iva_intracommunity_operations_exceed_50000_eur,
        ),
        cash_accounting_regime_enrolled=required_yes_no(
            typed.iva_cash_accounting_regime_enrolled,
            path="iva.cash_accounting_regime_enrolled",
        ),
        voluntary_sii_enrolled=required_yes_no(
            typed.iva_voluntary_sii_enrolled,
            path="iva.voluntary_sii_enrolled",
        ),
        hydrocarbon_deposit_advance_payment_deduction_entitled=(
            required_yes_no(
                typed.iva_hydrocarbon_deposit_advance_payment_deduction_entitled,
                path=HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,
            )
            if owes_hydrocarbon_deposit_entitlement(canonical)
            else _declared_bool(typed.iva_hydrocarbon_deposit_advance_payment_deduction_entitled)
        ),
    )


def profiles_parse_date(raw: str | None) -> date | None:
    """Parse an ISO date from the censo or refuse with a profile error."""
    try:
        return parse_date(raw, fmt="iso8601", on_error="raise")
    except ValueError as exc:
        raise ProfileError(f"invalid censo date {raw!r}; expected ISO-8601") from exc


def _parse_decimal(raw: str | None) -> Decimal | None:
    if not (raw is not None and raw):
        return None
    try:
        return Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ProfileError(f"invalid censo decimal {raw!r}") from exc


def _parse_cross_period_group_member_rosters(canonical: Mapping[str, str]) -> tuple[CrossPeriodGroupMemberRoster, ...]:
    """Parse profile-declared member rosters for grouped cross-period fan-in.

    Supported profile fact keys:

    - ``cross_period.group_member_roster.<source_modelo>.<year>.<period>``
    - ``iva_grupo.member_roster.<source_modelo>.<year>.<period>``
    - ``iva_grupo.member_roster.<year>.<period>`` (defaults source modelo to 322)
    """
    rosters: list[CrossPeriodGroupMemberRoster] = []
    for key, raw in canonical.items():
        source_modelo, filing_year, period = _parse_group_member_roster_key(key)
        if source_modelo is None or filing_year is None or period is None:
            continue
        member_nifs = tuple(token.strip() for token in raw.replace(";", ",").split(",") if token.strip())
        if not member_nifs:
            continue
        rosters.append(
            CrossPeriodGroupMemberRoster(
                source_modelo=Modelo(source_modelo),
                filing_year=filing_year,
                period=Period.from_year_and_code(filing_year, period),
                member_nifs=member_nifs,
            ),
        )
    return tuple(
        sorted(
            rosters,
            key=lambda item: (item.source_modelo, item.period.filing_year, item.period.registry_token),
        ),
    )


def _parse_group_member_roster_key(key: str) -> tuple[str | None, int | None, str | None]:
    for prefix in ("cross_period.group_member_roster.", "iva_grupo.member_roster."):
        if not key.startswith(prefix):
            continue
        match key[len(prefix) :].split("."):
            case [modelo, year, token] if year.isdigit():
                return modelo, int(year), token
            case [year, token] if year.isdigit():
                return Modelo("322").value, int(year), token
            case _:
                continue
    return None, None, None


def _stringify(raw: object) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw).strip()


def _resolve_income_categories(
    raw: str,
    *,
    authority: GovernedFactSource,
) -> frozenset[IrpfIncomeCategory]:
    """Parse the comma-separated income-category token into a typed set.

    ``SetupAnswers.irpf_income_categories`` carries the canonical
    comma-separated string the CHECKBOX widget produces; this projects
    it into the typed ``frozenset`` ``TaxpayerProfile`` declares.
    """
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    return frozenset(require_irpf_income_category(token, authority=authority) for token in tokens)


def _income_categories_with_proven_activity(
    declared: frozenset[IrpfIncomeCategory],
    *,
    entity_type: EntityType | None,
    activity_axis_declared: bool,
    authority: GovernedFactSource,
) -> frozenset[IrpfIncomeCategory]:
    """Complete undeclared categories that the activity axes already prove.

    An IRPF estimation regime determines rendimientos de actividades
    económicas (LIRPF arts. 28 and 31) and the profesional/sectorial axis
    classifies an economic activity (RIRPF art. 95), so a natural person who
    declares either has economic-activity income. A category set the operator
    did declare is their statement and is kept as declared.
    """
    if declared or not activity_axis_declared or entity_type != entity_type_natural_person_token(authority=authority):
        return declared
    return frozenset({irpf_income_category_actividad_economica_token(authority=authority)})


def _resolve_declaration_roles(
    raw: str,
    *,
    authority: GovernedFactSource,
) -> frozenset[ThirdPartyDeclarationRole]:
    """Parse the comma-separated role token into a typed set.

    Mirrors :func:`_resolve_income_categories`: ``SetupAnswers.declaration_roles``
    carries the canonical comma-separated string the CHECKBOX widget produces;
    this projects it into the typed ``frozenset`` ``TaxpayerProfile`` declares.
    """
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    return frozenset(require_third_party_declaration_role(token, authority=authority) for token in tokens)


def _resolve_iva_regime(
    raw: str | None,
    default: IVARegime,
    *,
    authority: GovernedFactSource,
) -> IVARegime:
    if raw is None or raw == "":
        return default
    canonical = raw.strip().upper().replace("-", "_")
    return require_iva_regime(canonical, authority=authority)


def _default_iva_regime_for_profile(
    *,
    entity_type: EntityType | None,
    income_categories: frozenset[IrpfIncomeCategory],
    configured_default: IVARegime,
    authority: GovernedFactSource,
) -> IVARegime:
    if (
        entity_type == entity_type_natural_person_token(authority=authority)
        and irpf_income_category_actividad_economica_token(authority=authority) not in income_categories
    ):
        return iva_regime_no_aplica_token(authority=authority)
    return configured_default


def _resolve_fiscal_residency(
    raw: FiscalResidency | str,
    *,
    authority: GovernedFactSource,
) -> FiscalResidency | None:
    """Project the SetupAnswers fiscal-residency field to a typed enum or None.

    A blank string means the operator has not declared fiscal residency, and
    typed ``None`` carries that forward. No consumer may read it as the
    resident category: habitual residence in Spain selects the tax itself, so
    an unanswered residency leaves every residency-gated modelo incomplete.
    """
    if raw == "":
        return None
    if isinstance(raw, FiscalResidency):
        return raw
    return require_fiscal_residency(raw, authority=authority)


def _coerce_country_code(raw: str) -> str | None:
    """Normalise a raw country-code token to upper-case or None when absent."""
    if not raw or raw.strip() == "":
        return None
    return raw.strip().upper()


def _resolve_special_regime(
    raw: IrpfSpecialRegime | str,
    *,
    authority: GovernedFactSource,
) -> IrpfSpecialRegime | None:
    """Project the SetupAnswers special-regime field to a typed enum or None.

    A blank string means the operator has not declared a special regime
    (equivalent to the general case); the typed ``None`` signals that
    to downstream consumers.
    """
    if raw == "":
        return None
    return require_irpf_special_regime(raw, authority=authority)
