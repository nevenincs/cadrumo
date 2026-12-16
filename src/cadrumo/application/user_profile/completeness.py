"""Conditional completeness rules for profile-level filing readiness."""

from __future__ import annotations

from collections.abc import Collection, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...domain.calculations.registry.applicability import taxpayer_model_required_facts
from ...domain.calculations.registry.applicability_models import TaxpayerModelFact
from ...domain.calculations.registry.form_codes import resolve_form_codes
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource, validating_governed_facts
from ...domain.calculations.registry.irpf_income_categories import irpf_income_category_actividad_economica_token
from ...domain.calculations.registry.renta_codes_catalogue import (
    fiscal_residency_requires_country,
    resolve_fiscal_residency_catalogue,
)
from ...domain.calculations.registry.situacion_familiar_catalogue import resolve_situacion_familiar_catalogue
from ...domain.contribuyente.entity_type import (
    entity_type_attribution_entity_token,
    entity_type_legal_entity_token,
    entity_type_natural_person_token,
)
from ...domain.contribuyente.renta_codes import RentaDeclaracionType
from ...domain.deadlines.models import irnr_representante_fiscal_required_on_every_date
from ...domain.deadlines.profiles import (
    FILING_CADENCE_LARGE_COMPANY_PATH,
    HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH,
    MODELO_IVA_BLOCK_CLAIMING_PATHS,
    MODELO_IVA_BLOCK_REQUIRED_PATHS,
    filing_cadence_profile_required_paths,
    modelo_iva_profile_required_paths,
    modelo_iva_unanswered_paths,
    owes_hydrocarbon_deposit_entitlement,
    profile_claims_modelo_iva_block,
)

if TYPE_CHECKING:
    from ...domain.user_profile.schema import ProfileSchemaDefinition, ProfileSectionDefinition

FISCAL_RESIDENCY_PATH = "taxpayer_type.fiscal_residency"
COUNTRY_OF_FISCAL_RESIDENCE_PATH = "taxpayer_type.country_of_fiscal_residence"
REPRESENTANTE_FISCAL_NIF_PATH = "taxpayer_type.representante_fiscal_nif"
REPRESENTANTE_FISCAL_NOMBRE_PATH = "taxpayer_type.representante_fiscal_nombre"
LEGAL_ENTITY_FORM_PATH = "taxpayer_type.legal_entity_form"
LEGAL_NAME_PATH = "identity.legal_name"
IVA_REGIME_PATH = "iva.regime"
AUTH_PROVIDER_PATH = "auth.provider"
CLAVE_MOVIL_ROUTE_PATH = "auth.clave_movil_route"
DECLARATION_TYPE_PATH = "renta_filing.declaration_type"
SITUACION_FAMILIAR_PATH = "renta_family.situacion_familiar"
SPOUSE_TAX_ID_PATH = "renta_spouse.tax_id"
ESTIMATION_REGIME_PATH = "irpf.estimation_regime"
#: The censo alta date of the activity: the first period the filer owes
#: activity returns for (RGAT art. 9). Unanswered, every period of the support
#: envelope is listed as owed.
ACTIVITY_START_DATE_PATH = "censo.activity_start_date"
#: Owed profile answers that hold back modelo work only for a revision that
#: reads them. Elsewhere each stays a named gap: a Modelo 303 does not wait for
#: the IRPF estimation method, and no revision reads the alta date, which bounds
#: the periods listed rather than any calculation.
MODELO_SCOPED_PROFILE_PATHS: frozenset[str] = frozenset({ESTIMATION_REGIME_PATH, ACTIVITY_START_DATE_PATH})

ACTIVITIES_SECTION = "activities"
ATRIBUCION_SOCIOS_SECTION = "attribution_entity_socios"
PARTICIPE_CLAVE_FIELD = "participe_clave"
SOCIO_COUNTRY_FIELD = "country_of_residence"


def participe_clave_bearing_country(*, authority: GovernedFactSource) -> str:
    """Return the one clave whose Modelo 184 record carries a country.

    The other two claves -- residente, and no residente CON establecimiento
    permanente -- require BLANCOS there, so the country is not merely optional
    for them: the layout prohibits it. Both directions are enforced, because a
    rule that only asks for the value when it is due leaves the prohibited case
    to whatever the operator typed.
    """
    return resolve_form_codes("modelo-184-member-form-codes", authority=authority).code("participe.country_bearing")


@contextmanager
def pinned_registry_scope(authority: GovernedFactSource) -> Generator[None]:
    """Pin the published generation these rules read their vocabularies from.

    Entity type, legal form, IRPF income category and fiscal residency are
    governed facts, and their resolvers refuse outside a generation-pinned
    scope rather than reading a mutable default. A caller already holding one
    keeps it, so a whole fact set is judged against a single generation.

    Public because the completeness rules are not the only reader of governed
    profile facts a readiness surface joins them with: the modelo-work baseline
    reads the entity type and the income categories through the same resolvers,
    and must be judged against the same generation in the same walk.
    """
    with validating_governed_facts(authority):
        yield


def conditional_profile_required_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return profile paths conditionally required by declared taxpayer facts.

    Static schema-required fields are handled by the schema validator and the
    compiled application profile-key catalogue. This helper owns cross-field completeness:
    IRNR non-residents must declare their fiscal residence country, and
    non-EU/EEA IRNR residents must also declare both fiscal representative
    fields before any filing/modelo work can treat the profile as ready.

    A profile declaring any Modelo IVA fact owes the rest of that block. The
    paths it owes are answered by the domain resolver that refuses without
    them rather than restated here, because restating them is precisely how
    the two authorities came apart: the resolver hard-required six facts that
    no readiness surface asked for, so ``config profile status`` reported a
    profile ready and pointed the operator at a command that refused it.

    The taxpayer model's facts are owed the same way, from the same owner as
    the calendar and modelo applicability read them: a profile could be
    declared ready while the calendar still could not place one obligation.
    """
    with pinned_registry_scope(authority):
        return _conditional_profile_required_paths(values, authority=authority)


def _conditional_profile_required_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Derive the conditional requirements inside a pinned registry scope."""
    entity_type = _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value)).lower() or None
    required: list[str] = [fact.value for fact in taxpayer_model_required_facts(entity_type, authority=authority)]
    required.extend(modelo_iva_profile_required_paths(values, authority=authority))
    required.extend(filing_cadence_profile_required_paths(values))

    if (
        _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value)).lower()
        == entity_type_legal_entity_token(authority=authority).value
    ):
        # A legal entity without a declared form has no selector for its
        # corporate tax rate schedule; the schema's `required` axis is
        # unconditional so the conditional requirement lives here.
        required.append(LEGAL_ENTITY_FORM_PATH)
        # And without a razon social there is no name to file under. The export
        # producer fills "Apellidos o Razon Social" with `surnames or
        # legal_name`, documenting the two as mutually exclusive by
        # construction -- so an entity carrying only surnames does not blank the
        # slot, it files the company under a natural person's surname. Nothing
        # enforced that exclusivity, which is what made the fallback wrong
        # rather than merely redundant.
        required.append(LEGAL_NAME_PATH)

    if _joint_return_of_married_unit(values, authority=authority):
        required.append(SPOUSE_TAX_ID_PATH)

    if _declares_activity(values, authority=authority):
        required.append(ACTIVITY_START_DATE_PATH)

    if _natural_person_with_economic_activity(values, authority=authority):
        # LIRPF art. 16.2 determines activity income only through a stated
        # method, estimación directa (normal or simplificada) or estimación
        # objetiva, and art. 31.1.1.ª makes the objective method apply unless
        # renounced, so none of them is a default to assume.
        required.append(ESTIMATION_REGIME_PATH)

    residency = _token(values.get(FISCAL_RESIDENCY_PATH))
    # An undeclared token is refused by value validation; it cannot say whether
    # a country of residence is owed, so it adds no conditional requirement.
    if residency and residency not in {
        str(token) for token in resolve_fiscal_residency_catalogue(authority=authority).all_residencies
    }:
        return tuple(required)
    if not fiscal_residency_requires_country(residency, authority=authority):
        return tuple(required)

    country = _token(values.get(COUNTRY_OF_FISCAL_RESIDENCE_PATH)).upper()
    if not country:
        return (*required, COUNTRY_OF_FISCAL_RESIDENCE_PATH)

    required.append(COUNTRY_OF_FISCAL_RESIDENCE_PATH)
    required.extend(_representante_fiscal_required_paths(values, authority=authority))
    return tuple(required)


def _representante_fiscal_required_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """The fiscal representative facts a non-resident owes, TRLIRNR art. 10 and LGT art. 47.

    Readiness holds no filing date. A country outside the EU/EEA on every date
    owes the representative now; one whose membership differs between editions
    is decided by verification, which holds the period of the filing.
    """
    residency = _token(values.get(FISCAL_RESIDENCY_PATH))
    if residency and residency not in {
        str(token) for token in resolve_fiscal_residency_catalogue(authority=authority).all_residencies
    }:
        return ()
    if not fiscal_residency_requires_country(residency, authority=authority):
        return ()
    country = _token(values.get(COUNTRY_OF_FISCAL_RESIDENCE_PATH)).upper()
    if country and irnr_representante_fiscal_required_on_every_date(country, authority=authority) is True:
        return (REPRESENTANTE_FISCAL_NIF_PATH, REPRESENTANTE_FISCAL_NOMBRE_PATH)
    return ()


def representante_fiscal_missing_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return the fiscal representative facts a non-EU/EEA non-resident owes and ``values`` leaves unanswered.

    The taxpayer projection refuses to build without them, as it does a claimed
    Modelo IVA block's unanswered answers, so a surface that projects the
    taxpayer asks for them first as a readiness gap the operator can answer.
    """
    with pinned_registry_scope(authority):
        return tuple(
            path
            for path in _representante_fiscal_required_paths(values, authority=authority)
            if not _has_value(values, path)
        )


def conditional_profile_followup_paths(
    values: Mapping[str, object], asked: Collection[str], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return the facts the conditional rules may owe once the ``asked`` facts are answered.

    ``asked`` are the facts a refusal asks for now. A conditional rule reading
    one of them cannot yet say whether its own fact is owed: an unstated entity
    type may be a natural person with an activity (who owes its alta date and
    estimation method), a legal entity (which owes its legal form, name and alta
    date) or an attribution entity with an activity (which owes its alta date);
    an unstated IVA regime, once stated, claims the Modelo IVA block and the
    large-company answer it brings. Naming them beside the asked facts tells
    the filer what may come next instead of revealing it one refusal later.
    Facts already stated or already asked are not repeated.
    """
    with pinned_registry_scope(authority):
        return _conditional_profile_followup_paths(values, frozenset(asked), authority=authority)


def _conditional_profile_followup_paths(
    values: Mapping[str, object], asked: frozenset[str], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    entity_type = _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value))
    entity_asked = TaxpayerModelFact.ENTITY_TYPE.value in asked
    categories_asked = TaxpayerModelFact.IRPF_INCOME_CATEGORIES.value in asked
    natural_person = entity_type == entity_type_natural_person_token(authority=authority).value
    followups: list[str] = []
    if entity_asked:
        followups.extend((LEGAL_ENTITY_FORM_PATH, LEGAL_NAME_PATH))
    if entity_asked or (categories_asked and natural_person):
        # Economic-activity income declared by a natural person, a legal entity,
        # or an attribution entity carrying on an activity.
        followups.extend((ACTIVITY_START_DATE_PATH, ESTIMATION_REGIME_PATH, IVA_REGIME_PATH))
    iva_regime_may_be_stated = IVA_REGIME_PATH in asked or IVA_REGIME_PATH in followups
    claimed = profile_claims_modelo_iva_block(values)
    if iva_regime_may_be_stated or claimed or asked & MODELO_IVA_BLOCK_CLAIMING_PATHS:
        if not claimed:
            followups.extend(MODELO_IVA_BLOCK_REQUIRED_PATHS)
            followups.append(FILING_CADENCE_LARGE_COMPANY_PATH)
        elif IVA_REGIME_PATH in asked:
            # The stated regime decides whether the composition is owed.
            followups.append("iva.m303_regime_composition")
        if not owes_hydrocarbon_deposit_entitlement(values) and (
            not claimed or asked & {"iva.redeme_enrolled", FILING_CADENCE_LARGE_COMPANY_PATH}
        ):
            # Owed by a monthly filer only: REDEME or a large company stated yes.
            followups.append(HYDROCARBON_DEPOSIT_ENTITLEMENT_PATH)
    if FISCAL_RESIDENCY_PATH in asked:
        followups.extend(
            (COUNTRY_OF_FISCAL_RESIDENCE_PATH, REPRESENTANTE_FISCAL_NIF_PATH, REPRESENTANTE_FISCAL_NOMBRE_PATH)
        )
    if DECLARATION_TYPE_PATH in asked or SITUACION_FAMILIAR_PATH in asked:
        followups.append(SPOUSE_TAX_ID_PATH)
    return tuple(path for path in dict.fromkeys(followups) if path not in asked and not _has_value(values, path))


def _declares_activity(values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Whether the profile carries on an activity, and so owes its censo alta date (RGAT art. 9).

    A legal entity always does. A natural person does when economic-activity
    income is among their IRPF categories. An attribution entity has no income
    categories of its own; it carries on an activity when it declares a censo
    activity row, the same row the modelo-work baseline asks it for.
    """
    entity_type = _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value)).lower()
    if entity_type == entity_type_legal_entity_token(authority=authority).value:
        return True
    if entity_type == entity_type_attribution_entity_token(authority=authority).value:
        return _declares_censo_activity(values)
    return _natural_person_with_economic_activity(values, authority=authority)


def _declares_censo_activity(values: Mapping[str, object]) -> bool:
    """Whether any row of the censo activities section carries a value."""
    present = (path for path, value in values.items() if profile_value_is_present(value))
    return bool(profile_section_rows(ACTIVITIES_SECTION, present))


def _natural_person_with_economic_activity(values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Whether a natural person declares economic-activity income among their IRPF categories."""
    if (
        _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value))
        != entity_type_natural_person_token(authority=authority).value
    ):
        return False
    categories = {
        token.strip()
        for token in _token(values.get(TaxpayerModelFact.IRPF_INCOME_CATEGORIES.value)).split(",")
        if token.strip()
    }
    return irpf_income_category_actividad_economica_token(authority=authority).value in categories


def _joint_return_of_married_unit(values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Whether a joint return may be the married unit's, which declares the spouse.

    Art. 82.1 LIRPF knows two units: spouses not legally separated, and a single
    parent with the children. Only the first has a spouse to identify. A
    situation that is unstated or undeclared could still be the married unit, so
    it keeps the requirement; only a declared single-parent situation drops it.
    """
    joint_code = RentaDeclaracionType.JOINT.code_for(authority)
    if _token(values.get(DECLARATION_TYPE_PATH)) != joint_code:
        return False
    situacion = _token(values.get(SITUACION_FAMILIAR_PATH))
    catalogue = resolve_situacion_familiar_catalogue(authority=authority)
    if situacion not in {str(token) for token in catalogue.all_situaciones}:
        return True
    return not catalogue.definition(situacion).monoparental_required


def conditional_profile_missing_required(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return conditionally required profile paths absent from ``values``."""
    return tuple(
        path for path in conditional_profile_required_paths(values, authority=authority) if not _has_value(values, path)
    )


def modelo_iva_block_missing_paths(values: Mapping[str, object], *, authority: GovernedFactSource) -> tuple[str, ...]:
    """Return the Modelo IVA block paths a claimed block owes and ``values`` leaves unanswered.

    These are the facts the taxpayer projection refuses to build without: an
    unanswered yes/no enrolment is neither yes nor no, so the projection cannot
    stand in for it. A surface that projects the taxpayer asks for them first,
    as a readiness gap the operator can answer, instead of failing inside the
    projection.
    """
    with pinned_registry_scope(authority):
        return modelo_iva_unanswered_paths(values, authority=authority)


def _socio_row_indices(values: Mapping[str, object]) -> tuple[str, ...]:
    """Return the declared attribution-socio row indices, in declaration order."""
    prefix = f"{ATRIBUCION_SOCIOS_SECTION}."
    seen: dict[str, None] = {}
    for path in values:
        if not path.startswith(prefix):
            continue
        index = path[len(prefix) :].split(".", 1)[0]
        if index.isdigit():
            seen.setdefault(index, None)
    return tuple(seen)


def atribucion_socio_missing_country_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return socio country paths the clave requires but the profile omits.

    Modelo 184 fills positions 79-80 of the declarado record only for clave 2,
    so a socio declared a non-resident without a permanent establishment owes a
    country and one declared under any other clave does not.
    """
    missing: list[str] = []
    for index in _socio_row_indices(values):
        clave = _token(values.get(f"{ATRIBUCION_SOCIOS_SECTION}.{index}.{PARTICIPE_CLAVE_FIELD}"))
        if clave != participe_clave_bearing_country(authority=authority):
            continue
        path = f"{ATRIBUCION_SOCIOS_SECTION}.{index}.{SOCIO_COUNTRY_FIELD}"
        if not _has_value(values, path):
            missing.append(path)
    return tuple(missing)


def atribucion_socio_forbidden_country_paths(
    values: Mapping[str, object], *, authority: GovernedFactSource
) -> tuple[str, ...]:
    """Return socio country paths carrying a value the record layout prohibits.

    The direction a conditional rule usually omits. Claves 1 and 3 require
    BLANCOS at positions 79-80, so a country stated under either is not a
    harmless extra fact: it is a value the layout forbids, and it was the shape
    a Spanish default produced on the majority case.

    A row that declares no clave yet is not judged here. The clave is a required
    field and its own absence is reported as such; refusing the country as well
    would report one unfinished row twice and name the wrong field second.
    """
    forbidden: list[str] = []
    for index in _socio_row_indices(values):
        clave = _token(values.get(f"{ATRIBUCION_SOCIOS_SECTION}.{index}.{PARTICIPE_CLAVE_FIELD}"))
        if not clave or clave == participe_clave_bearing_country(authority=authority):
            continue
        path = f"{ATRIBUCION_SOCIOS_SECTION}.{index}.{SOCIO_COUNTRY_FIELD}"
        if _has_value(values, path):
            forbidden.append(path)
    return tuple(forbidden)


def iva_regime_required(values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Return whether the profile needs an explicit IVA regime fact.

    Legal entities and attribution entities keep the existing IVA-regime
    requirement. A natural-person profile only needs the IVA regime when
    it declares economic-activity income; a salaried-only, pensioner, or
    pure-landlord profile must not be forced into ``GENERAL`` just to pass
    profile persistence.
    """
    entity_type = _token(values.get(TaxpayerModelFact.ENTITY_TYPE.value))
    if entity_type != entity_type_natural_person_token(authority=authority).value:
        return True
    categories = {
        token.strip()
        for token in _token(values.get(TaxpayerModelFact.IRPF_INCOME_CATEGORIES.value)).split(",")
        if token.strip()
    }
    return irpf_income_category_actividad_economica_token(authority=authority).value in categories


def schema_requirement_applies(path: str, values: Mapping[str, object], *, authority: GovernedFactSource) -> bool:
    """Return whether a field the schema marks required is owed by this profile.

    The schema grammar has one unconditional ``required`` axis, and the IVA
    regime is the schema-required field whose obligation is conditional: a
    natural person without economic activity has no regime to declare. Every
    surface that reads the schema's requirement reads it through here, so the
    overview a frontend renders, the setup promotion and the modelo readiness
    gate cannot disagree about whether that blank is missing.
    """
    return path != IVA_REGIME_PATH or iva_regime_required(values, authority=authority)


def profile_value_is_present(value: object) -> bool:
    """Report whether ``value`` counts as a filled profile field.

    The single presence rule every readiness surface reads. It existed in
    two incompatible spellings before: the conditional rules below stripped
    before deciding, as did the profile-key authority behind the CLI status
    gate, while the schema-required reader and the overview it feeds tested
    only ``!= ""``. A required identity holding spaces was therefore
    complete to the surfaces that persist it and missing to the surface
    that refuses it -- a readiness fork rather than a rendering difference,
    because the two answers govern different decisions.

    Stripping is the direction that resolves it. A whitespace-only value
    survives no field-level parser in the system, so treating it as filled
    only defers the refusal to a later boundary that reports it as
    something other than an empty required field.
    """
    return bool(_token(value))


def missing_required_field_paths(
    schema: ProfileSchemaDefinition,
    values: Mapping[str, str],
    *,
    authority: GovernedFactSource,
) -> tuple[str, ...]:
    """Report which schema-required field paths a value mapping leaves unsatisfied.

    Presence is value-bearing, never fact-bearing, and is decided by the one
    shared :func:`profile_value_is_present` rule rather than restated here.
    A required field this profile does not owe is never missing, by
    :func:`schema_requirement_applies`.
    """
    present = {path for path, value in values.items() if profile_value_is_present(value)}
    missing: list[str] = []
    for section in schema.sections:
        required = tuple(field.key for field in section.fields if field.required)
        if not required:
            continue
        missing.extend(
            path
            for path in _missing_in_section(section, required=required, present=present)
            if schema_requirement_applies(path, values, authority=authority)
        )
    return tuple(missing)


@dataclass(frozen=True, slots=True)
class ProfileCompletenessGaps:
    """The paths a profile still owes before setup can be complete, by the rule that owes them."""

    schema_required: tuple[str, ...]
    """Schema-required paths left unanswered, row-aware."""
    conditional: tuple[str, ...]
    """Conditionally required paths left unanswered that the schema did not already name."""

    @property
    def paths(self) -> tuple[str, ...]:
        """Every owed path, schema-required first."""
        return (*self.schema_required, *self.conditional)


def profile_completeness_gaps(
    schema: ProfileSchemaDefinition,
    values: Mapping[str, str],
    *,
    authority: GovernedFactSource,
) -> ProfileCompletenessGaps:
    """Report every path a value mapping leaves unanswered before setup can be complete.

    This is the one answer to "what does completing setup still need": a
    surface that read only the schema half reported a profile owing only a
    conditional fact as missing nothing.
    """
    schema_required = missing_required_field_paths(schema, values, authority=authority)
    conditional = tuple(
        path
        for path in conditional_profile_missing_required(values, authority=authority)
        if path not in schema_required
    )
    return ProfileCompletenessGaps(schema_required=schema_required, conditional=conditional)


def _missing_in_section(
    section: ProfileSectionDefinition,
    *,
    required: tuple[str, ...],
    present: set[str],
) -> list[str]:
    """Report the required paths one section leaves unsatisfied.

    A repeatable section is validated PER ROW. Every row that exists must
    carry every required field of its section, and a section with no rows
    reports nothing — a taxpayer with no attribution entities is not
    incomplete for lacking one. Reading it per SECTION instead would demand
    at least one row of every repeatable section, which would make an
    ordinary profile permanently invalid.

    Row identity is :func:`profile_section_rows`, shared with the surface
    that renders those rows so the two cannot disagree about how many there
    are. The unindexed implicit row it keeps is a producer's current
    spelling; that divergence is tracked on its own and this deliberately
    does not prejudge it, it only avoids dropping the field from validation.
    """
    if not section.repeatable:
        return [f"{section.key}.{key}" for key in required if f"{section.key}.{key}" not in present]
    missing: list[str] = []
    for row, populated in profile_section_rows(section.key, present).items():
        prefix = f"{section.key}.{row}." if row else f"{section.key}."
        missing.extend(f"{prefix}{key}" for key in required if key not in populated)
    return missing


def profile_section_rows(section_key: str, present: Iterable[str]) -> dict[str, frozenset[str]]:
    """Group a section's populated paths by row, in the order a surface should show them.

    Row identity is the index segment (``socios.0.nif``). A repeatable fact
    written WITHOUT an index is treated as a single implicit row keyed ``""``
    rather than ignored, because a producer currently writes one that way.

    Shared rather than restated, because the surface that RENDERS a
    repeatable section and the check that decides which of its fields are
    missing must agree about how many rows there are and which one each fact
    belongs to. They did not: the display walked the unindexed path while
    rows live at ``section.INDEX.field``, so a taxpayer's socios, activities,
    properties and usage ratios were each shown as one permanently blank row
    however many the profile held.

    Ordering is the implicit row first, then indices in numeric order, so a
    row's position on screen follows its identity rather than the order facts
    happened to be written. Numeric rather than lexicographic, or row 10
    would sort between rows 1 and 2.

    Args:
        section_key: The section whose rows are wanted.
        present: Paths carrying a value, by the shared presence rule. A row
            whose every fact is blank is therefore not a row here — which is
            what keeps this reading identical for both callers.

    Returns:
        Each row's identity mapped to the field keys it populates.
    """
    rows: dict[str, set[str]] = {}
    for path in present:
        head, _, tail = path.partition(".")
        if head != section_key or not tail:
            continue
        index, _, field = tail.partition(".")
        if field and index.isdigit():
            rows.setdefault(index, set()).add(field)
        elif not field:
            rows.setdefault("", set()).add(index)
    ordered = sorted(rows, key=lambda row: (row != "", int(row) if row else 0))
    return {row: frozenset(rows[row]) for row in ordered}


def _has_value(values: Mapping[str, object], path: str) -> bool:
    return profile_value_is_present(values.get(path))


def _token(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


__all__ = [
    "ACTIVITY_START_DATE_PATH",
    "AUTH_PROVIDER_PATH",
    "CLAVE_MOVIL_ROUTE_PATH",
    "COUNTRY_OF_FISCAL_RESIDENCE_PATH",
    "ESTIMATION_REGIME_PATH",
    "FISCAL_RESIDENCY_PATH",
    "IVA_REGIME_PATH",
    "MODELO_SCOPED_PROFILE_PATHS",
    "REPRESENTANTE_FISCAL_NIF_PATH",
    "REPRESENTANTE_FISCAL_NOMBRE_PATH",
    "ProfileCompletenessGaps",
    "atribucion_socio_forbidden_country_paths",
    "atribucion_socio_missing_country_paths",
    "conditional_profile_followup_paths",
    "conditional_profile_missing_required",
    "conditional_profile_required_paths",
    "iva_regime_required",
    "missing_required_field_paths",
    "modelo_iva_block_missing_paths",
    "pinned_registry_scope",
    "profile_completeness_gaps",
    "profile_section_rows",
    "profile_value_is_present",
    "schema_requirement_applies",
]
