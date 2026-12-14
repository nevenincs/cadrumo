"""Pydantic v2 strict models for the :mod:`cadrumo.domain.deadlines` subpackage.

Every type that crosses a public boundary lives here as a strict, frozen
:class:`pydantic.BaseModel` (or :class:`enum.StrEnum` for closed
enumerations). No dataclasses; no bare ``dict[str, Any]``.

Consumers import these models from this defining module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    NonNegativeInt,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import core_schema

from ...core.aggregation import ThirdPartyDeclarationRole
from ...core.errors.hierarchy import CoreValidationError, pydantic_validation_boundary
from ...core.filing_year import FilingYear, FourDigitYear
from ...core.iban import IBAN_SHAPE_RE, iban_mod_97, normalise_iban
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.period import Period
from ...core.registry_token import StrictRegistryToken
from ...core.time.utc import UtcInstant
from ...core.type_adapters import OBJECT_TUPLE_ADAPTER
from ...core.type_guards import is_object_collection
from ..calculations.registry.governed_fact_boundary import (
    authority_from_context,
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource, require_governed_fact_authority
from ..calculations.registry.renta_codes_catalogue import (
    EnvelopeMembership,
    fiscal_residency_requires_country,
    is_ue_eea_country_code,
    ue_eea_membership_across_envelope,
)
from ..calculations.registry.tax_id_format import SubjectTaxId
from ..contribuyente.entity_type import EntityType, LegalEntityForm
from ..contribuyente.renta_codes import FiscalResidency
from .errors import DeadlineValidationError
from .fact_context import DeadlineFactResolutionContext
from .festivos import DeadlineHolidayCoverage, HolidayJurisdiction


class IVARegime(str):
    """Opaque registry-projected IVA regime token.

    Membership, deadline applicability, descriptions, and legal references
    are selected from the 0098 IVA schema-vocabulary fact. This type retains
    only the stable public string token shape.
    """

    __slots__ = ()

    @classmethod
    def __get_pydantic_core_schema__(cls, _source_type: object, _handler: object) -> object:
        """Expose the opaque token as a non-empty string to Pydantic."""
        return core_schema.no_info_after_validator_function(cls, core_schema.str_schema(min_length=1))

    @property
    def value(self) -> str:
        """Return the opaque token for string-oriented serialization."""
        return str(self)


class IrpfIncomeCategory(StrictRegistryToken):
    """Opaque IRPF income-category token projected from fact 0128."""

    __slots__ = ()

    _vocabulary_label = "IRPF income-category"
    _projection_source = "registry"


class IrpfEstimationRegime(StrictRegistryToken):
    """Opaque IRPF estimation-regime token projected from the facts registry."""

    __slots__ = ()

    _vocabulary_label = "IRPF estimation-regime"


class IrpfActivityKind(StrictRegistryToken):
    """Opaque IRPF activity-kind token projected from fact 0082."""

    __slots__ = ()

    _vocabulary_label = "IRPF activity-kind"


class IrpfSpecialRegime(StrictRegistryToken):
    """Opaque IRPF special-regime token projected from the facts registry."""

    __slots__ = ()

    _vocabulary_label = "IRPF special-regime"


class ObligationStatus(StrEnum):
    """Status of a single :class:`ModeloDeadline` against a reference date.

    :attr:`UPCOMING` and :attr:`DUE_SOON` are differentiated by the engine's
    ``due_soon_days`` window (default 14 days).
    :attr:`FILED` and :attr:`NOT_APPLICABLE` are reserved for downstream
    consumers — the engine never produces them. :attr:`UNKNOWN` is produced
    only for a projected window whose close is unknown, and is never derived
    from a date.

    Attributes:
        UPCOMING: Window opens in the future or is open but more than
            ``due_soon_days`` ahead of close.
        DUE_SOON: Window closes within ``due_soon_days`` of the
            reference date.
        DUE_TODAY: Reference date is the close date.
        OVERDUE: Reference date is past the close date.
        FILED: Downstream marker for filings already submitted.
        NOT_APPLICABLE: Downstream marker for obligations the profile
            no longer triggers.
        UNKNOWN: The window's close is unknown because a holiday calendar
            its inhábil-day shift needs is not published; the obligation is
            neither open-ended nor overdue, and is not classified against
            its nominal close.
    """

    UPCOMING = "UPCOMING"
    DUE_SOON = "DUE_SOON"
    DUE_TODAY = "DUE_TODAY"
    OVERDUE = "OVERDUE"
    FILED = "FILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"


class ModeloEnrollment(BaseModel):
    """AEAT enrollment facts used by registry filing schedules.

    Attributes:
        large_company: Whether the volumen de operaciones of the immediately
            prior calendar year exceeded the LIVA art. 121 threshold, which
            RIVA art. 71 answers with monthly IVA liquidation. ``None`` when
            unanswered: the condition decides the filing cadence of Modelos
            111, 115, 123, 216 and 303 and whether Modelo 347 is owed at all,
            and neither cadence may be guessed from silence, so no filing
            schedule matches until the taxpayer has stated it.
        public_administration_budget_gt_6000000: Whether the declarante is a
            public administration whose annual budget exceeds the Modelo 111
            monthly-cadence threshold.
    """

    model_config = STRICT_FROZEN_CONFIG

    large_company: bool | None = None
    public_administration_budget_gt_6000000: bool = False


def _canonical_iban(value: object, *, account: str) -> str:
    """Return the canonical IBAN, or ``""`` for a blank one, refusing any malformed value.

    Blank is returned rather than refused because the two accounts disagree on
    what a blank means: no refund account on file, or a missing debit account.
    """
    if not isinstance(value, str):
        raise DeadlineValidationError(f"{account} iban must be a string")
    canonical = normalise_iban(value)
    if not canonical:
        return ""
    if not IBAN_SHAPE_RE.match(canonical):
        raise DeadlineValidationError(f"{account} iban does not match the ISO 13616 shape")
    if iban_mod_97(canonical) != 1:
        raise DeadlineValidationError(f"{account} iban fails the mod-97 check")
    return canonical


class RefundAccount(BaseModel):
    """The cuenta-devolución refund account AEAT pays a Modelo 303 refund into.

    Refund-only. AEAT's DR303 position 23 is a single dual-purpose field
    labelled ``Domiciliación/Devolución - IBAN``, so the record has somewhere to
    state a charge account too -- but the export path must not infer a charge
    account by reusing this account for a domiciliación del ingreso: nominating
    an account to RECEIVE a refund is not an authorisation to DEBIT it. The
    charge account is the separate :class:`ChargeAccount`.

    Groups the IBAN with the foreign-bank block used for a non-SEPA
    account. Every field is sensitive financial identity data: it is the
    export-time projection of an own account held in the encrypted ledger
    own-account register (or, for a modelo 360 solicitud, of the account the
    solicitud embeds), is read transiently into memory at export time, and is
    never written to plaintext, logs, or a side store.

    The IBAN is validated structurally at this boundary — country code,
    check digits, BBAN length, and the ISO 13616 mod-97 residue — so a
    malformed IBAN is rejected on input rather than deferred to
    fichero-write time.

    Attributes:
        iban: The refund account IBAN (canonical, whitespace- and
            hyphen-stripped, upper-cased). ``None`` when no refund
            account is on file.
        swift_bic: SWIFT-BIC of the bank for a non-SEPA account.
        bank_name: Bank name for a non-SEPA (Resto Países) account.
        bank_address: Bank address for a non-SEPA account.
        bank_city: Bank city for a non-SEPA account.
        bank_country_code: ISO 3166-1 alpha-2 country code of the bank
            for a non-SEPA account.

    The Marca SEPA is not carried: the renderer derives it from the account
    country at export, so no stored token can disagree with the IBAN.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    iban: str | None = None
    swift_bic: str = ""
    bank_name: str = ""
    bank_address: str = ""
    bank_city: str = ""
    bank_country_code: str = ""

    @field_validator("iban", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _validate_iban(cls, value: object) -> object:
        """Reject a malformed IBAN at the secure-storage boundary.

        Strips whitespace and hyphens, upper-cases, then enforces the
        ISO 13616 shape (``CC kk BBAN``, total 15–34 chars) and the
        mod-97 residue check. ``None`` and the empty string mean "no
        refund account on file" and pass through as ``None``.
        """
        if value is None:
            return None
        return _canonical_iban(value, account="refund-account") or None


class ChargeAccount(BaseModel):
    """The cuenta de cargo AEAT may debit for a domiciliación del ingreso.

    This is deliberately distinct from :class:`RefundAccount`.  The DR303 DID
    page has one IBAN position labelled ``Domiciliación/Devolución - IBAN``,
    but that is a slot chosen by the filing's disposition, not authority to
    infer that a refund destination may be debited.  A charge account therefore
    contains exactly the affirmative debit instruction the operator recorded:
    one IBAN and no refund-only SWIFT, foreign-bank, or SEPA-mark fields.

    Like the refund account, this financial identity data is projected from
    the encrypted ledger own-account register and is read transiently when the
    export is composed.  It is never logged or copied to a plaintext side store.

    Attributes:
        iban: The authorised debit-account IBAN, canonicalised to the ISO 13616
            whitespace- and hyphen-stripped upper-case form.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    iban: str

    @field_validator("iban", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _validate_iban(cls, value: object) -> object:
        """Reject an absent or malformed debit-account IBAN at the domain boundary."""
        canonical = _canonical_iban(value, account="charge-account")
        if not canonical:
            raise DeadlineValidationError("charge-account iban must not be blank")
        return canonical


class M303TaxTerritory(StrictRegistryToken):
    """Opaque Modelo 303 territory token projected from fact 0098.

    The facts registry owns territory membership, descriptions, and the
    downstream attribution semantics. This type intentionally has no Python
    member list; callers must obtain a token through the typed registry
    resolver.
    """

    __slots__ = ()

    _projection_source = "registry"


class M303RegimeComposition(StrictRegistryToken):
    """Opaque Modelo 303 regime-composition token projected from fact 0098."""

    __slots__ = ()

    _vocabulary_label = "M303 regime-composition"
    _projection_source = "registry"


def _project_persisted_token(
    value: object,
    info: ValidationInfo,
    resolvers: Mapping[str, Callable[[object], StrictRegistryToken]],
) -> object:
    """Project persisted text for one strict token field through its registry resolver.

    Already projected tokens pass through without a catalogue lookup; text
    (a decoded payload) is admitted only when the dated vocabulary declares it.
    """
    if value is None or isinstance(value, StrictRegistryToken) or info.field_name is None:
        return value
    resolver = resolvers[info.field_name]
    if is_object_collection(value):
        return frozenset(item if isinstance(item, StrictRegistryToken) else resolver(item) for item in value)
    return resolver(value)


def _iva_profile_token_resolvers(
    authority: GovernedFactSource,
) -> Mapping[str, Callable[[object], StrictRegistryToken]]:
    from ..calculations.registry.m303_schema_vocabulary import (
        require_m303_regime_composition,
        require_m303_tax_territory,
    )

    return {
        "tax_territory": lambda value: require_m303_tax_territory(value, authority=authority),
        "regime_composition": lambda value: require_m303_regime_composition(value, authority=authority),
    }


def _taxpayer_profile_token_resolvers(
    authority: GovernedFactSource,
) -> Mapping[str, Callable[[object], StrictRegistryToken]]:
    from ..calculations.registry.activity_kind_catalogue import require_irpf_activity_kind
    from ..calculations.registry.entity_type import require_entity_type, require_legal_entity_form
    from ..calculations.registry.irpf_income_categories import require_irpf_income_category
    from ..calculations.registry.irpf_regimes import require_irpf_estimation_regime, require_irpf_special_regime
    from ..calculations.registry.renta_codes_catalogue import require_fiscal_residency
    from ..calculations.registry.third_party_declaration_roles import require_third_party_declaration_role

    return {
        "entity_type": lambda value: require_entity_type(value, authority=authority),
        "declaration_roles": lambda value: require_third_party_declaration_role(value, authority=authority),
        "legal_entity_form": lambda value: require_legal_entity_form(value, authority=authority),
        "irpf_income_categories": lambda value: require_irpf_income_category(value, authority=authority),
        "irpf_estimation_regime": lambda value: require_irpf_estimation_regime(value, authority=authority),
        "irpf_activity_kind": lambda value: require_irpf_activity_kind(value, authority=authority),
        "irpf_special_regime": lambda value: require_irpf_special_regime(value, authority=authority),
        "fiscal_residency": lambda value: require_fiscal_residency(value, authority=authority),
    }


class ModeloIVAProfile(BaseModel):
    """IVA facts used by registry filing schedules.

    Attributes:
        regime_composition: How the general and simplified regimes combine in
            Modelo 303. ``None`` for a taxpayer whose only IVA regime is the
            recargo de equivalencia: the supplier charges the recargo and the
            retailer files no Modelo 303 for those activities (LIVA arts.
            154-163), so there is no composition to state.
        roi_enrolled: Registered on the Registro de Operadores
            Intracomunitarios (ROI / VIES).
        oss_enrolled: Enrolled in the OSS / IOSS one-stop-shop regime;
            this is the Modelo 369 role.
        group_member_enrolled: Enrolled as a member entity in the IVA
            group-of-entities special regime; this is the Modelo 322
            role.
        group_dominant_entity_enrolled: Enrolled as the dominant
            entity of an IVA group-of-entities regime; this is the
            Modelo 353 role.
        intracommunity_operations_exceed_50000_eur: Modelo 349 cadence
            threshold.
        sii_enrolled: Enrolled in the SII (Suministro Inmediato de
            Información) — the near-real-time IVA ledger-submission
            system created by RD 596/2016. Mandatory for the monthly
            IVA collective; voluntary for everyone else. This records
            SII membership only; Modelo 303 monthly cadence is driven by
            monthly-liquidation facts such as REDEME or large-company
            status, not by voluntary SII alone.
        redeme_enrolled: Registered in REDEME (Registro de Devolución
            Mensual del IVA) — one of the mandatory-SII triggers.

    Every enrolment above is three-state: ``None`` when the taxpayer has not
    answered, ``False`` when they have stated they are not enrolled. Each
    selects an obligation of its own, so reading an unanswered enrolment as a
    no would rule a taxpayer out of Modelo 322, 353, 369 or the Modelo 349
    monthly cadence without their ever having been asked.

    ``redeme_enrolled``, ``cash_accounting_regime_enrolled``,
    ``voluntary_sii_enrolled`` and
    ``hydrocarbon_deposit_advance_payment_deduction_entitled`` are required
    of a claimed block: the projection that feeds calculation and filing
    refuses the block while any of them is ``None``. Only a read projection
    that names them in :attr:`TaxpayerProfile.iva_block_unanswered_paths`
    carries one unanswered.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    tax_territory: M303TaxTerritory
    regime_composition: M303RegimeComposition | None = None
    roi_enrolled: bool | None = None
    oss_enrolled: bool | None = None
    group_member_enrolled: bool | None = None
    group_dominant_entity_enrolled: bool | None = None
    intracommunity_operations_exceed_50000_eur: bool | None = None
    sii_enrolled: bool | None = None
    redeme_enrolled: bool | None = None
    cash_accounting_regime_enrolled: bool | None = None
    voluntary_sii_enrolled: bool | None = None
    hydrocarbon_deposit_advance_payment_deduction_entitled: bool | None = None

    @field_validator("tax_territory", "regime_composition", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _project_registry_tokens(cls, value: object, info: ValidationInfo) -> object:
        """Admit persisted territory and composition text only through fact 0098."""
        authority = authority_from_context(info.context)
        if authority is None:
            return value
        return _project_persisted_token(value, info, _iva_profile_token_resolvers(authority))

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate and canonicalize governed IVA profile tokens against ``authority``."""
        from ..calculations.registry.m303_schema_vocabulary import (
            require_m303_regime_composition,
            require_m303_tax_territory,
        )

        selected = require_explicit_authority(authority, subject="ModeloIVAProfile")
        canonical_territory = require_m303_tax_territory(self.tax_territory, authority=selected)
        canonical_composition = (
            require_m303_regime_composition(self.regime_composition, authority=selected)
            if self.regime_composition is not None
            else None
        )
        if canonical_territory == self.tax_territory and canonical_composition == self.regime_composition:
            return self
        return self.model_copy(
            update={
                "tax_territory": canonical_territory,
                "regime_composition": canonical_composition,
            },
        )


@pydantic_validation_boundary
def _parse_modelo_identifier(value: object) -> Modelo:
    """Coerce a canonical modelo token into the closed Modelo enum."""
    if isinstance(value, Modelo):
        return value
    if isinstance(value, str):
        try:
            return Modelo(value)
        except CoreValidationError as exc:
            raise DeadlineValidationError(f"modelo identifier {value!r} is not a supported AEAT modelo") from exc
    raise DeadlineValidationError(f"modelo identifier must be a string or Modelo, got {type(value).__name__}")


class CrossPeriodGroupMemberRoster(BaseModel):
    """Expected member roster for a grouped cross-period dependency.

    The roster is profile state, not a calculation artefact: grouped
    aggregate modelos such as Modelo 353 must know the complete member
    population before they can prove that every required upstream member
    filing was reconciled and accepted.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_modelo: Annotated[Modelo, BeforeValidator(_parse_modelo_identifier)] = Modelo("322")
    filing_year: FilingYear
    period: Period
    member_nifs: tuple[SubjectTaxId, ...] = Field(min_length=1)

    @field_validator("member_nifs", mode="before")
    @classmethod
    def _coerce_member_nifs(cls, value: object) -> object:
        if isinstance(value, tuple):
            tuple_validated: tuple[object, ...] = OBJECT_TUPLE_ADAPTER.validate_python(value)
            return tuple_validated
        if isinstance(value, list | set | frozenset):
            sequence_validated: tuple[object, ...] = OBJECT_TUPLE_ADAPTER.validate_python(value)
            return sequence_validated
        return value

    @field_validator("member_nifs")
    @classmethod
    @pydantic_validation_boundary
    def _validate_member_nifs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject duplicate members and give the roster a stable order.

        Each entry has already passed the canonical :data:`SubjectTaxId`
        contract, which trims, uppercases, and runs the AEAT checksum, so this
        validator only enforces the roster-level invariants. Deduplication must
        run after that normalisation: two spellings of one member would
        otherwise both count towards the expected fan-in.
        """
        if len(set(value)) != len(value):
            raise DeadlineValidationError("cross-period group member NIFs must be unique")
        return tuple(sorted(value))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_period_year_matches(self) -> CrossPeriodGroupMemberRoster:
        if self.period.filing_year != self.filing_year:
            raise DeadlineValidationError(
                f"cross-period group roster filing_year {self.filing_year} "
                f"does not match period year {self.period.filing_year}",
            )
        return self


def is_ue_eee_country_code(
    country_code: str | None,
    *,
    effective_date: date,
    authority: GovernedFactSource | None = None,
) -> bool:
    """Return True when ``country_code`` is in the EU + EEA country set on ``effective_date``."""
    return is_ue_eea_country_code(country_code, effective_date=effective_date, authority=authority)


def irnr_representante_fiscal_required_on_every_date(
    country_code: str | None,
    *,
    authority: GovernedFactSource | None = None,
) -> bool | None:
    """Return the representante fiscal requirement when the registry gives one answer for every date.

    A country that is outside the EU/EEA on every date of the support envelope
    requires a representante fiscal whatever date a caller later holds, and one
    inside it on every date never does. Where the editions differ the answer
    belongs to the date of the fact being decided, so this returns ``None``
    rather than choosing a date.
    """
    membership = ue_eea_membership_across_envelope(country_code, authority=authority)
    if membership is None or membership is EnvelopeMembership.EVERY_EDITION:
        return False
    if membership is EnvelopeMembership.NO_EDITION:
        return True
    return None


class TaxpayerProfile(BaseModel):
    """The profile of a Spanish taxpayer for filing-deadline computation.

    Carries the structured three-axis taxpayer model — entity type,
    tax regime, and special enrolments — alongside the flat filing
    facts the deadline engine consumes today.

    Attributes:
        tax_id: NIF / NIE / CIF, validated and normalised through the
            canonical :data:`SubjectTaxId` contract. Deadline computation
            and imported schedule state carry this identity, so it runs
            the AEAT checksum here rather than trusting an adjacent
            boundary to have run it.
        entity_type: The taxpayer's entity type (natural person, legal
            entity, or attribution entity). ``None`` when the operator
            has not yet declared it.
        declaration_roles: The filer's :class:`~core.aggregation.ThirdPartyDeclarationRole`
            memberships -- orthogonal to ``entity_type`` and independent of
            it. Drives Modelo 347 claves C, D and E; empty when the operator
            has not declared any such role, which is the correct default
            for the overwhelming majority of filers.
        legal_entity_form: The recognised legal form when
            ``entity_type`` is ``LEGAL_ENTITY``; ``None`` otherwise.
        irpf_income_categories: The IRPF income categories a natural
            person declares (rendimientos). Empty when undeclared or
            when the taxpayer is not a natural person.
        irpf_estimation_regime: The IRPF estimation regime for
            economic-activity income. ``None`` when undeclared.
        irpf_activity_kind: Whether the economic activity is
            profesional or sectorial, for the RIRPF art. 95
            retención rate. Operator-declared and independent of
            the estimation regime. ``None`` when undeclared, which
            a consumer MUST treat as unknown rather than as either
            arm -- the wrong arm is 15 % against 2 %.
        iva_regime: The IVA regime the taxpayer files under.
        has_employees: Whether the taxpayer pays salaries with
            retención.
        colegio_concertado: Whether the withholder is a colegio concertado,
            which Modelo 111 declares in its own header field. ``None`` when
            undeclared: the producer refuses to file the modelo on an
            undeclared value rather than assert "not a concerted school" on
            the operator's behalf.
        pays_professionals_with_retencion: Whether the taxpayer pays
            professional fees subject to retención.
        art109_activity_income_withholding_ge_70pct: Whether the Art. 109
            RIRPF 70% income-coverage exception is met for covered
            professional, agricultural, livestock, or forestry activity
            income. For activity-start cases this is the current payment
            period coverage fact rather than a prior-year fact. ``None``
            when unanswered, which keeps Modelo 130 incomplete: a stored
            ``False`` is the taxpayer's own statement that the exception
            does not hold, and only that statement puts the pago
            fraccionado beyond doubt.
        pays_rent_with_retencion: Whether the taxpayer pays alquiler de
            local with retención.
        pays_capital_income_with_retencion: Whether the taxpayer pays
            capital-income rents subject to withholding. ``None`` when
            unanswered, which keeps Modelos 117, 123, 126, 128, 187, 188,
            193 and 194 incomplete; a stored ``False`` is the taxpayer's
            own no and rules those modelos out.
        member_of_large_multinational_group: Whether the entity is the
            reporting parent of a multinational group above the
            country-by-country reporting threshold (Modelo 231).
        eu_business_seeking_spanish_iva_refund: Whether the taxpayer is
            an EU-established business, not established in Spanish IVA
            territory, requesting a refund of Spanish input IVA (Modelo
            361).
        reports_client_securities_insurance_annuities: Whether the entity
            is a financial or insurance intermediary that must report
            client securities, insurance and annuities (Modelo 189).
        does_intracomunitario: Whether the taxpayer conducts
            operaciones intracomunitarias.
        third_party_transactions_above_347_threshold: Whether the
            taxpayer's operations with some person or entity exceeded the
            Modelo 347 threshold during the año natural the declaration
            covers (RD 1065/2007 arts. 32.c and 33.1, "durante el año natural
            correspondiente"), not the year before it; ``None`` when
            unanswered. The obligations section is effective-dated, so the
            answer for one filing year is read as of that year.
        bienes_extranjero_above_threshold: Whether the taxpayer holds
            bienes en el extranjero above the legal threshold; ``None``
            when unanswered.
        monedas_virtuales_extranjero_above_threshold: Whether the
            taxpayer holds virtual currencies abroad above the Modelo
            721 threshold; ``None`` when unanswered.
        patrimonio_declaration_threshold_met: Whether the Impuesto sobre
            el Patrimonio cuota is payable or, failing that, the assets
            and rights exceed 2.000.000 euros (Ley 19/1991 art. 37,
            Modelo 714); ``None`` when unanswered.
        premio_loteria_gravamen_especial_sin_retencion: Whether the
            taxpayer obtained a lottery or betting prize subject to the
            gravamen especial that was not subject to retención or
            ingreso a cuenta (Modelo 136); ``None`` when unanswered.
        premio_loteria_gravamen_especial_trimestres: The ``YYYY-nT``
            quarters in which such prizes were cashed; ``None`` when
            undeclared.
        iva: IVA-specific filing facts that can change filing cadence.
        iva_block_unanswered_paths: The required Modelo IVA block paths a
            read projection found unanswered, in their declared order. Empty
            for every projection that refuses an incomplete block. When the
            unanswered paths include the territory or the composition the
            block cannot be built and ``iva`` is ``None``; otherwise the block
            carries each unanswered yes/no fact as ``None``. Either way every
            obligation such a fact decides is undetermined, never read as "no".
        cross_period_group_member_rosters: Expected group-member rosters
            keyed by upstream modelo, filing year, and period. These
            rosters let cross-period aggregate modelos prove complete
            member fan-in before verification, filing, or export.
        enrollment: AEAT enrollment facts that can change filing cadence.
        irpf_special_regime: The IRPF special regime in effect for
            this taxpayer. ``None`` when undeclared (treated as
            ``GENERAL`` by engine consumers). ``IMPATRIADO`` activates
            the Ley Beckham path (LIRPF Art. 93): the CLI refuses
            Modelo 100 in favour of Modelo 151 and the obligation
            engine suppresses Modelo 100 deadlines.
        special_regime_start_date: The date of the opt-in election for
            the special regime. Required to compute the six-year window
            for ``IMPATRIADO`` (RIRPF Art. 116). ``None`` when
            undeclared or when ``irpf_special_regime`` is ``GENERAL``.
        fiscal_residency: Fiscal residency category. ``None`` when
            unanswered, which leaves every residency-gated modelo
            incomplete rather than reading as residence in Spain.
            ``NON_RESIDENT_IRNR``
            routes the taxpayer to IRNR (TRLIRNR RDLeg 5/2004 Art. 2):
            the engine suppresses IRPF-resident deadlines and will
            activate IRNR obligations (Modelos 210/216/247) when
            their registry entries are wired.
        country_of_fiscal_residence: ISO 3166-1 alpha-2 code of the
        country of fiscal residence. Required when
        ``fiscal_residency`` is ``NON_RESIDENT_IRNR``; ``None`` is
        valid only for IRPF residents.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    tax_id: SubjectTaxId
    entity_type: EntityType | None = None
    declaration_roles: frozenset[ThirdPartyDeclarationRole] = frozenset()
    legal_entity_form: LegalEntityForm | None = None
    irpf_income_categories: frozenset[IrpfIncomeCategory] = frozenset()
    irpf_estimation_regime: IrpfEstimationRegime | None = None
    irpf_activity_kind: IrpfActivityKind | None = None
    iva_regime: IVARegime
    has_employees: bool | None = None
    colegio_concertado: bool | None = None
    pays_professionals_with_retencion: bool | None = None
    art109_activity_income_withholding_ge_70pct: bool | None = None
    pays_rent_with_retencion: bool | None = None
    pays_capital_income_with_retencion: bool | None = None
    pays_non_resident_income_with_retencion: bool | None = None
    objective_estimation_prior_year_gross_income_eur: Decimal | None = None
    objective_estimation_prior_year_invoice_gross_income_eur: Decimal | None = None
    objective_estimation_prior_year_agri_livestock_forest_gross_eur: Decimal | None = None
    objective_estimation_prior_year_purchases_eur: Decimal | None = None
    does_intracomunitario: bool | None = None
    third_party_transactions_above_347_threshold: bool | None = None
    bienes_extranjero_above_threshold: bool | None = None
    monedas_virtuales_extranjero_above_threshold: bool | None = None
    patrimonio_declaration_threshold_met: bool | None = None
    premio_loteria_gravamen_especial_sin_retencion: bool | None = None
    premio_loteria_gravamen_especial_trimestres: frozenset[str] | None = None
    iva: ModeloIVAProfile | None = None
    iva_block_unanswered_paths: tuple[str, ...] = ()
    cross_period_group_member_rosters: tuple[CrossPeriodGroupMemberRoster, ...] = Field(default_factory=tuple)
    enrollment: ModeloEnrollment = Field(default_factory=ModeloEnrollment)
    activity_start_date: date | None = None
    activity_end_date: date | None = None
    incn_prior_12_months: Decimal | None = None
    regimen_entidades_navieras_tonelaje: bool | None = None
    iae_epigraph: str = ""
    activity_iae_epigraphs: tuple[str | None, ...] = ()
    """Every declared activity's IAE epigraph, in declaration order.

    One entry per activity row the profile declares, ``None`` where that row
    records no epigraph, and an empty tuple where the profile declares no
    activity at all. ``iae_epigraph`` carries the unindexed row's value only, so
    a rule asking whether ANY activity is classified in some group has to read
    this field: a profile whose activities live in indexed rows leaves the
    scalar blank, which is not the same as having no classified activity.
    """
    irpf_special_regime: IrpfSpecialRegime | None = None
    special_regime_start_date: date | None = None
    fiscal_residency: FiscalResidency | None = None
    country_of_fiscal_residence: str | None = None
    representante_fiscal_nif: str | None = None
    """NIF/NIE of the fiscal representative in Spain.

    Required when ``fiscal_residency`` is ``NON_RESIDENT_IRNR`` and the
    country is outside the EU/EEA (Art. 47 LGT + Art. 10 TRLIRNR RDLeg 5/2004).
    """
    representante_fiscal_nombre: str | None = None
    """Full name of the fiscal representative in Spain.

    Required together with ``representante_fiscal_nif`` for the same cases.
    """

    @field_validator(
        "entity_type",
        "declaration_roles",
        "legal_entity_form",
        "irpf_income_categories",
        "irpf_estimation_regime",
        "irpf_activity_kind",
        "irpf_special_regime",
        "fiscal_residency",
        mode="before",
    )
    @classmethod
    @pydantic_validation_boundary
    def _project_registry_tokens(cls, value: object, info: ValidationInfo) -> object:
        """Admit persisted taxpayer-axis text only through its dated registry vocabulary."""
        authority = authority_from_context(info.context)
        if authority is None:
            return value
        return _project_persisted_token(value, info, _taxpayer_profile_token_resolvers(authority))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _check_unanswered_iva_block_paths(self) -> Self:
        """Reject a built IVA block that answers a path the profile names as unanswered."""
        if self.iva is None:
            return self
        for path in self.iva_block_unanswered_paths:
            field = path.removeprefix("iva.")
            if field not in ModeloIVAProfile.model_fields or getattr(self.iva, field) is not None:
                raise DeadlineValidationError(f"the IVA block answers {path}, which the profile names as unanswered")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate governed-fact vocabularies and cross-field rules against ``authority``."""
        from ..calculations.registry.activity_kind_catalogue import require_irpf_activity_kind
        from ..calculations.registry.entity_type import require_entity_type, require_legal_entity_form
        from ..calculations.registry.irpf_income_categories import require_irpf_income_category
        from ..calculations.registry.irpf_regimes import (
            irpf_special_regime_impatriado_token,
            require_irpf_estimation_regime,
            require_irpf_special_regime,
        )
        from ..calculations.registry.iva_regime_vocabulary import require_iva_regime
        from ..calculations.registry.renta_codes_catalogue import require_fiscal_residency
        from ..calculations.registry.third_party_declaration_roles import require_third_party_declaration_role

        selected = require_explicit_authority(authority, subject="TaxpayerProfile")
        if self.entity_type is not None:
            require_entity_type(self.entity_type, authority=selected)
        for role in self.declaration_roles:
            require_third_party_declaration_role(role, authority=selected)
        if self.legal_entity_form is not None:
            require_legal_entity_form(self.legal_entity_form, authority=selected)
        for category in self.irpf_income_categories:
            require_irpf_income_category(category, authority=selected)
        if self.irpf_estimation_regime is not None:
            require_irpf_estimation_regime(self.irpf_estimation_regime, authority=selected)
        if self.irpf_activity_kind is not None:
            require_irpf_activity_kind(self.irpf_activity_kind, authority=selected)
        if self.irpf_special_regime is not None:
            require_irpf_special_regime(self.irpf_special_regime, authority=selected)
        if self.fiscal_residency is not None:
            require_fiscal_residency(self.fiscal_residency, authority=selected)
        require_iva_regime(self.iva_regime, authority=selected)

        if (
            self.irpf_special_regime == irpf_special_regime_impatriado_token(authority=selected)
            and self.special_regime_start_date is None
        ):
            raise DeadlineValidationError(
                "special_regime_start_date is required when "
                "irpf_special_regime is IMPATRIADO (Art. 93 LIRPF / RIRPF Art. 116)",
            )
        if fiscal_residency_requires_country(self.fiscal_residency, authority=selected):
            if self.country_of_fiscal_residence is None:
                raise DeadlineValidationError(
                    "country_of_fiscal_residence is required when "
                    "the declared fiscal residency requires a country of residence (TRLIRNR RDLeg 5/2004 Art. 2)",
                )
            if (
                irnr_representante_fiscal_required_on_every_date(
                    self.country_of_fiscal_residence,
                    authority=selected,
                )
                is True
            ):
                nif_missing = self.representante_fiscal_nif is None
                nombre_missing = self.representante_fiscal_nombre is None
                if nif_missing or nombre_missing:
                    missing: list[str] = []
                    if nif_missing:
                        missing.append("representante_fiscal_nif")
                    if nombre_missing:
                        missing.append("representante_fiscal_nombre")
                    raise DeadlineValidationError(
                        f"{' and '.join(missing)} required for non-EU/EEA non-resident "
                        "(Art. 47 LGT + Art. 10 TRLIRNR RDLeg 5/2004)",
                    )
        return self

    def beckham_window_active(
        self,
        today: date,
        *,
        authority: GovernedFactSource | None = None,
    ) -> bool:
        """Return whether the selected special-regime window covers *today*."""
        from ..calculations.registry.irpf_regimes import (
            irpf_special_regime_impatriado_token,
            irpf_special_regime_impatriado_window_years,
        )

        selected = require_governed_fact_authority(authority, subject="beckham_window_active")
        if (
            self.irpf_special_regime != irpf_special_regime_impatriado_token(authority=selected)
            or self.special_regime_start_date is None
        ):
            return False
        window_years = irpf_special_regime_impatriado_window_years(authority=selected)
        return self.special_regime_start_date.year <= today.year < self.special_regime_start_date.year + window_years

    def ue_eee_status_on(
        self,
        effective_date: date,
        *,
        authority: GovernedFactSource | None = None,
    ) -> bool:
        """True when ``country_of_fiscal_residence`` is in the EU + EEA on ``effective_date``.

        The registry's membership edition for that date decides (``GB`` leaves
        from 2021-01-01, the end of the Brexit transition). Returns ``False``
        when ``country_of_fiscal_residence`` is ``None`` (i.e., for
        IRPF-resident profiles).
        """
        if self.country_of_fiscal_residence is None:
            return False
        return is_ue_eee_country_code(
            self.country_of_fiscal_residence,
            effective_date=effective_date,
            authority=authority,
        )


def create_modelo_iva_profile(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> ModeloIVAProfile:
    """Create and validate a :class:`ModeloIVAProfile` against ``authority``."""
    return load_governed_model(ModeloIVAProfile, fields, authority=authority)


def load_modelo_iva_profile(
    data: Mapping[str, object],
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ModeloIVAProfile:
    """Load and validate a :class:`ModeloIVAProfile` mapping against ``authority``."""
    return load_governed_model(ModeloIVAProfile, data, authority=authority, strict=strict)


def load_modelo_iva_profile_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> ModeloIVAProfile:
    """Load and validate a :class:`ModeloIVAProfile` JSON payload against ``authority``."""
    return load_governed_model_json(ModeloIVAProfile, payload, authority=authority, strict=strict)


def validate_modelo_iva_profile(
    profile: ModeloIVAProfile,
    *,
    authority: GovernedFactSource,
) -> ModeloIVAProfile:
    """Validate an existing :class:`ModeloIVAProfile` against ``authority``."""
    return validate_governed_model(profile, authority=authority)


def create_taxpayer_profile(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> TaxpayerProfile:
    """Create and validate a :class:`TaxpayerProfile` against ``authority``."""
    return load_governed_model(TaxpayerProfile, fields, authority=authority)


def load_taxpayer_profile(
    data: Mapping[str, object],
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TaxpayerProfile:
    """Load and validate a :class:`TaxpayerProfile` mapping against ``authority``."""
    return load_governed_model(TaxpayerProfile, data, authority=authority, strict=strict)


def load_taxpayer_profile_json(
    payload: str | bytes | bytearray,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> TaxpayerProfile:
    """Load and validate a :class:`TaxpayerProfile` JSON payload against ``authority``."""
    return load_governed_model_json(TaxpayerProfile, payload, authority=authority, strict=strict)


def validate_taxpayer_profile(
    profile: TaxpayerProfile,
    *,
    authority: GovernedFactSource,
) -> TaxpayerProfile:
    """Validate an existing :class:`TaxpayerProfile` against ``authority``."""
    return validate_governed_model(profile, authority=authority)


def resolve_multiple_pagadores_reduced_limit(
    filing_year: int,
    *,
    facts: DeadlineFactResolutionContext,
) -> Decimal:
    """Return the Art. 96.3 LIRPF reduced work-income exemption limit for *filing_year*.

    The reduced limit is dated (14.000 € up to 2022, 15.000 € for 2023,
    15.876 € for 2024 onward); the authoritative per-year schedule lives in
    typed governed mapping fact selected by the explicit filing-period
    coordinate.  Missing coordinates fail closed rather than borrowing a
    historical or future amount.

    Args:
        filing_year: The year the work income was obtained.
        facts: Authority plus explicit filing and submission coordinates.

    Returns:
        The reduced exemption limit in euros as a :class:`~decimal.Decimal`.
    """
    return facts.mapping_decimal("lirpf-work-income-multiple-pagadores-reduced-limit", filing_year)


def evaluate_multiple_pagadores_obligation(
    pagadores_count: int | None,
    secondary_income: Decimal | None,
    total_work_income: Decimal | None = None,
    *,
    filing_year: int,
    facts: DeadlineFactResolutionContext,
) -> bool:
    """Return True when Art. 96.3 LIRPF mandates Modelo 100 filing.

    Art. 96.2.a) LIRPF (Ley 35/2006) exempts a natural person from filing when
    their rendimientos íntegros del trabajo do not exceed the general 22.000 €
    limit. Art. 96.3 LIRPF LOWERS that limit to a reduced, dated amount
    (15.876 € for 2024 onward) when the work income comes from more than one
    pagador AND the aggregate from the 2nd-and-subsequent pagadores strictly
    exceeds 1.500 €. The multiple-pagadores situation never obliges a filing by
    itself — it only drops the exemption limit — so the obligation arises only
    when total work income exceeds the applicable reduced limit.

    Args:
        pagadores_count: Number of pagadores the taxpayer received work
            income from during the year. ``None`` means undeclared.
        secondary_income: Sum of income from the 2nd and subsequent
            pagadores. ``None`` means undeclared.
        total_work_income: Total rendimientos íntegros del trabajo for the
            year. ``None`` means undeclared; the obligation then cannot be
            ruled out, so the rule surfaces conservatively rather than
            granting a false clear (``no-silent-under-declaration``).
        filing_year: The year the income was obtained, selecting the dated
            reduced limit.
        facts: Authority plus explicit filing and submission coordinates.

    Returns:
        ``True`` when the reduced-limit regime is active (count >= 2 AND
        secondary_income > 1,500) and either total work income is undeclared
        or it strictly exceeds the per-year reduced limit; ``False`` in every
        other case, including when count or secondary income is undeclared.
    """
    if pagadores_count is None or secondary_income is None:
        return False
    if not (pagadores_count >= 2 and secondary_income > facts.decimal("lirpf-multiple-pagadores-secondary-threshold")):
        return False
    if total_work_income is None:
        return True
    return total_work_income > resolve_multiple_pagadores_reduced_limit(filing_year, facts=facts)


class RecargoBand(BaseModel):
    """One Ley 58/2003 art-27 recargo band projected by runtime authority.

    The published typed catalogue carries the surcharge schedule for
    self-assessments filed after the deadline without prior AEAT notice. Each
    projection materialises into one :class:`RecargoBand`; the
    :class:`Recovery` value attached to an OVERDUE :class:`ModeloDeadline`
    references the resolved band by ``id``.

    Attributes:
        id: Stable identifier (``completed_months_0``, ``after_12_months``,
            ...). Used by the CLI for per-band rendering.
        min_completed_months: Inclusive lower bound on the completed-months
            window this band covers. Art. 27.2 LGT counts only COMPLETED
            months of delay; a fractional month does not count.
        max_completed_months: Inclusive upper bound, or ``None`` for the
            open-ended ``after_12_months`` band.
        surcharge_pct: Recargo percentage applied on the cuota.
        interest_applies: True only for the after-12-months band; the
            CLI renders the interest hint when set.
        legal_ref: Stable corpus reference (``ley-58-2003:art-27.2``).
    """

    model_config = STRICT_FROZEN_CONFIG

    id: str = Field(min_length=1, max_length=64)
    min_completed_months: NonNegativeInt
    max_completed_months: int | None = None
    surcharge_pct: Decimal
    interest_applies: bool = False
    legal_ref: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_window(self) -> Self:
        if self.max_completed_months is not None and self.max_completed_months < self.min_completed_months:
            raise DeadlineValidationError(
                f"RecargoBand {self.id}: max_completed_months ({self.max_completed_months}) "
                f"is below min_completed_months ({self.min_completed_months})",
            )
        return self


class Recovery(BaseModel):
    r"""Operator-facing recovery payload attached to an OVERDUE obligation.

    Surfaces the resolved Ley 58/2003 art-27 recargo band. The application
    overview layer declares any executable continuation from the resolved
    modelo and period; the CLI resolves that declaration against its live
    command surface.

    Attributes:
        still_filable: True for every band -- art-27 self-assessments
            remain admissible past the original deadline; the surcharge
            is the only consequence. The flag exists so a future band
            for absolutely-time-barred filings can be added without
            reshaping the model.
        recargo_band: The :class:`RecargoBand` resolved from the
            completed-months window (Art. 27.2 LGT). It carries the legal
            reference for the band; read it as
            ``recovery.recargo_band.legal_ref`` rather than mirroring it
            onto this payload, so there is exactly one place a renderer
            can read the grounding from and no way for two copies to
            disagree.
    """

    model_config = STRICT_FROZEN_CONFIG

    still_filable: bool = True
    recargo_band: RecargoBand


def _parse_modelo_deadline_period(value: object) -> Period:
    """Coerce runtime or persisted periods into :class:`~cadrumo.core.period.Period`.

    Runtime producers pass :class:`~cadrumo.core.period.Period`; JSON persistence
    restores it from ``{"filing_year": ..., "code": ...}``.
    """
    if isinstance(value, Period):
        return value
    if isinstance(value, dict):
        return Period.model_validate(value)
    raise ValueError(f"deadline period must be a Period or period dict, got {type(value).__name__}")


class ModeloDeadline(BaseModel):
    """A single filing obligation in a :class:`Schedule`.

    Attributes:
        modelo: The modelo string identifier; carried as a plain
            ``str`` on this record so JSON round-tripping is loss-free
            for downstream consumers.
        period: The period covered as a typed :class:`~cadrumo.core.period.Period`
            (e.g. ``Period.from_year_and_code(2026, "1T")``).
        opens_on: The first day the AEAT filing window accepts the
            modelo for this period.
        closes_on: The close AEAT publishes for this window, on the national
            basis. The nominal date, which is not the last day the filer has
            when it falls on a non-business day.
        adjusted_closes_on: The last day the filer actually has: ``closes_on``
            moved to the next business day when it is a Saturday, Sunday or
            national inhábil (Ley 39/2015 art. 30.5, applied through Ley
            58/2003 art. 7.2). Equal to ``closes_on`` when no shift applies,
            and never earlier than it. Every date comparison that decides
            whether filing is still timely reads this one.
        holiday_coverage: Which holidays ``adjusted_closes_on`` accounts for.
            ``CALENDAR_UNAVAILABLE`` means the shift's calendar could not be
            resolved, so the effective close is unknown and the obligation's
            ``status`` is ``UNKNOWN`` rather than a classification against the
            nominal date.
        shift_reason: Stable token for why the close moved, or did not.
        shift_jurisdictions: The holiday jurisdictions that moved the close.
        shift_holiday_refs: The holidays that moved the close. These three
            travel with the shifted date so a surface renders the provenance it
            was given rather than resolving the shift a second time.
        payment_cutoff_on: The cutoff for direct-debit payment, if
            applicable. ``None`` when there is no payment leg.
        status: The :class:`ObligationStatus` against the reference
            ``today`` used by :meth:`DeadlineEngine.compute`, classified
            against ``adjusted_closes_on``.
        boe_references: Tuple of opaque BOE / Manual práctico citation
            keys. Stable identifiers, never URLs.
        recovery: Resolved :class:`Recovery` payload when ``status`` is
            ``OVERDUE``; ``None`` for every other status. Populated by
            the deadline engine using the days-late window and the
            registry's recargo bracket table.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: Annotated[Modelo, BeforeValidator(_parse_modelo_identifier)]
    period: Annotated[Period, BeforeValidator(_parse_modelo_deadline_period)]
    opens_on: date
    closes_on: date
    adjusted_closes_on: date
    holiday_coverage: DeadlineHolidayCoverage
    shift_reason: str
    shift_jurisdictions: tuple[HolidayJurisdiction, ...] = ()
    shift_holiday_refs: tuple[str, ...] = ()
    payment_cutoff_on: date | None = None
    status: ObligationStatus
    boe_references: tuple[str, ...] = Field(default_factory=tuple)
    recovery: Recovery | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _check_window_order(self) -> ModeloDeadline:
        """Reject obligations whose ``opens_on`` is after ``closes_on``."""
        if self.opens_on > self.closes_on:
            raise DeadlineValidationError(f"opens_on ({self.opens_on}) is after closes_on ({self.closes_on})")
        if self.adjusted_closes_on < self.closes_on:
            raise DeadlineValidationError(
                f"adjusted_closes_on ({self.adjusted_closes_on}) precedes closes_on ({self.closes_on})",
            )
        if self.payment_cutoff_on is not None and self.payment_cutoff_on > self.closes_on:
            raise DeadlineValidationError(
                f"payment_cutoff_on ({self.payment_cutoff_on}) is after closes_on ({self.closes_on})",
            )
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _check_unknown_close(self) -> ModeloDeadline:
        """Keep an unknown effective close from carrying a judgement made after it.

        An obligation whose shift calendar could not be resolved knows only its
        nominal close, as a lower bound. Nothing is judged past it: no lateness,
        no recargo and no payment cutoff.
        """
        if self.status is not ObligationStatus.UNKNOWN:
            return self
        if self.holiday_coverage is not DeadlineHolidayCoverage.CALENDAR_UNAVAILABLE:
            raise DeadlineValidationError("an unknown-close obligation must report the calendar as unavailable")
        if self.adjusted_closes_on != self.closes_on:
            raise DeadlineValidationError("an unknown-close obligation keeps only its nominal close")
        if self.payment_cutoff_on is not None or self.recovery is not None:
            raise DeadlineValidationError("an unknown-close obligation carries no payment cutoff or recovery")
        return self


class UndeterminedObligation(BaseModel):
    """A filing window whose obligation turns on a Modelo IVA fact the profile has not answered.

    The window is owed for some answers of ``deciding_paths`` and not for
    others, so it is neither a deadline nor an exclusion until they are given.

    Attributes:
        modelo: The modelo the window belongs to.
        period: The period the window covers.
        opens_on: The first day the window accepts the filing.
        closes_on: The close the registry publishes for the window, on the
            national calendar; no holiday shift is resolved for a window
            that may not be owed.
        deciding_paths: The unanswered profile paths that decide it.
    """

    model_config = STRICT_FROZEN_CONFIG

    modelo: Annotated[Modelo, BeforeValidator(_parse_modelo_identifier)]
    period: Annotated[Period, BeforeValidator(_parse_modelo_deadline_period)]
    opens_on: date
    closes_on: date
    deciding_paths: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _window_is_ordered(self) -> Self:
        if self.opens_on > self.closes_on:
            raise DeadlineValidationError("an undetermined filing window closes before it opens")
        return self


class Schedule(BaseModel):
    """The full filing schedule for a taxpayer profile for a given year.

    Attributes:
        profile: The :class:`TaxpayerProfile` the schedule was computed
            for.
        year: The target year.
        obligations: Tuple of :class:`ModeloDeadline` ordered by
            ``(closes_on, modelo, period)``.
        undetermined: The windows an unanswered Modelo IVA fact leaves
            undecided, in window order; never part of ``obligations``.
        generated_at: UTC timestamp of when :meth:`DeadlineEngine.compute`
            built this schedule. The only non-deterministic field, and
            validated as UTC-aware rather than merely documented as such:
            a naive or offset timestamp on filing evidence is ambiguous
            about the day a window opened or closed.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile: TaxpayerProfile
    year: FourDigitYear
    obligations: tuple[ModeloDeadline, ...]
    undetermined: tuple[UndeterminedObligation, ...] = ()
    generated_at: UtcInstant
