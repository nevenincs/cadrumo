"""Typed, immutable filing producer inputs.

This module owns the filing-instance facts that export consumers need before
they translate them into a revision-specific registry vocabulary.  It does not
own export keys, layout offsets, or rendered record fragments.

Core types:
:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, StringConstraints, ValidationError, model_validator

from cadrumo.domain.calculations.registry.tax_id_format import SubjectTaxId

from ...core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin, pydantic_validation_boundary
from ...core.field_origin import FieldOrigin
from ...core.modelo import Modelo
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.payment_election import PaymentElection
from ...core.period import Period, StandardPeriodCode
from ...core.prior_domiciliation_election import PriorDomiciliationElection
from ...core.refund_election import RefundElection
from ...core.result_disposition import ResultDisposition, result_disposition_is_refund
from ...core.text_bounds import FILING_TEXT_CAPACITY
from ...domain.bienes_inversion.register import (
    BienesInversionIvaRegister,
    RegistroRegularizacionResult,
    compute_registro_regularizacion,
)
from ...domain.bienes_inversion.regularizacion_parameters import (
    BienesInversionRegularizacionParameters,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.form_codes import form_for_role, require_form_fit_for, require_form_width_for
from ...domain.calculations.registry.governed_fact_boundary import require_explicit_authority, validate_governed_model
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ...domain.deadlines.models import ChargeAccount, ModeloIVAProfile, RefundAccount, TaxpayerProfile
from ...domain.iva.refund_eligibility import is_last_filing_period_of_year
from ...domain.modelos.calculation_revision_amendment import (
    M303RectificativaMotive,
    m303_rectificativa_motive_is_applicable,
)
from ...domain.modelos.calculation_revision_m303_evidence import (
    M303Exonerado390FilingEvidence,
    M303InsolvencyFilingFact,
    M303InsolvencyFilingSubtype,
    M303RegimenSimplificadoCalculationResult,
)
from ...domain.modelos.calculation_revision_m303_handoff import (
    FilingInstanceEvidence,
    M303RegimenSimplificadoFilingEvidence,
)
from ...domain.modelos.filing_record import FilingDeclarationKind
from ...domain.prorrata_register.register import ProrrataRegister
from ..aggregation.iva_ledger import (
    IvaDifferentiatedDeductionContribution,
)
from ..aggregation.m303_arrivals import (
    M303ProrrataTransitionArrival,
    M303SupplierRegimeArrival,
)
from ..operator_actions.preconditions import profile_required_facts_missing_verdict
from .errors import FilingPreconditionCondition, filing_no_recovery_verdict
from .producer_snapshot_m200 import Modelo200ProfileFacts
from .producer_snapshot_m210 import Modelo210ProfileFacts
from .producer_snapshot_m296 import Modelo296ProfileFacts
from .producer_snapshot_m360 import Modelo360ProfileFacts
from .producer_snapshot_m390 import M390FilingFacts
from .producer_snapshot_m840 import Modelo840ProfileFacts

_NonBlankName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=FILING_TEXT_CAPACITY)]
_AeatReceiptNumber = Annotated[
    str,
    StringConstraints(pattern=r"^\d+$", max_length=16),
]
_CnaeCode = Annotated[
    str,
    StringConstraints(pattern=r"^\d+$", max_length=16),
]
_M303_OFFICIAL_FILING_PERIODS: Final[frozenset[StandardPeriodCode]] = frozenset(
    {
        StandardPeriodCode.Q1,
        StandardPeriodCode.Q2,
        StandardPeriodCode.Q3,
        StandardPeriodCode.Q4,
        StandardPeriodCode.JAN,
        StandardPeriodCode.FEB,
        StandardPeriodCode.MAR,
        StandardPeriodCode.APR,
        StandardPeriodCode.MAY,
        StandardPeriodCode.JUN,
        StandardPeriodCode.JUL,
        StandardPeriodCode.AUG,
        StandardPeriodCode.SEP,
        StandardPeriodCode.OCT,
        StandardPeriodCode.NOV,
        StandardPeriodCode.DEC,
    },
)


class FilingProducerSnapshotError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """Raised when filing facts cannot form a complete producer snapshot.

    The refusal always carries the verdict that says whose fault it is: the
    profile edit or the operator decision that supplies a missing fact, or the
    terminal outcome of a guard only a caller or design fault reaches.
    """


#: Served words of a snapshot guard that no filer action reaches.
_SNAPSHOT_DESIGN_FAULT_MESSAGE: Final = "errors.integrity.canonical_filing_producer_snapshot"


def _snapshot_design_fault(message: str, *, reason: str) -> FilingProducerSnapshotError:
    """Refuse a snapshot guard only a caller or design fault reaches, as a terminal refusal.

    The export refuses a missing account, a missing solicitud and the other
    facts a filer supplies before it builds the snapshot, so a guard here that
    still fires means the export assembled inconsistent inputs.
    """
    return FilingProducerSnapshotError(
        message,
        translated_message=_SNAPSHOT_DESIGN_FAULT_MESSAGE,
        context={"reason": reason},
        precondition_verdict=filing_no_recovery_verdict(
            FilingPreconditionCondition.OPERATION_ADMISSIBLE,
            facts={"error_type": "FilingProducerSnapshotError", "reason": reason},
            outcome=NoRecoveryOutcome.TERMINAL,
        ),
    )


def assert_m303_regularisation_result_matches_bienes_register(
    *,
    bienes_register: BienesInversionIvaRegister,
    regularisation_result: RegistroRegularizacionResult,
    parameters: BienesInversionRegularizacionParameters,
) -> None:
    """Refuse a result that is not the register's exact annual projection.

    The result rows carry the definitive prorrata facts used to produce them,
    so replay the canonical domain projection from those facts and compare the
    complete immutable result.  This admits no result-row omission, foreign
    register, substituted contribution, or invented pending state.

    The result also carries the registry declaration its figures came from, and
    that is checked against ``parameters`` FIRST and by identity rather than by
    replay.  A result produced under a different revision would otherwise be
    silently re-derived under this one and compared against itself, so the
    provenance check is what stops the replay from confirming the wrong law.
    """
    if regularisation_result.parameters_provenance != parameters.provenance:
        raise ValueError(
            "M303 regularisation result was produced from registry declaration "
            f"{regularisation_result.parameters_provenance.modelo_id}/"
            f"{regularisation_result.parameters_provenance.revision_id}"
            f"@{regularisation_result.parameters_provenance.resolved_on.isoformat()}, "
            "not from the supplied "
            f"{parameters.provenance.modelo_id}/{parameters.provenance.revision_id}"
            f"@{parameters.provenance.resolved_on.isoformat()}",
        )
    canonical = compute_registro_regularizacion(
        bienes_register,
        regularizacion_year=regularisation_result.regularizacion_year,
        prorrata_definitiva_by_identifier={
            row.identifier: row.prorrata_anio_pct
            for row in regularisation_result.rows
            if row.prorrata_anio_pct is not None
        },
        parameters=parameters,
    )
    if regularisation_result != canonical:
        raise ValueError("M303 regularisation result must be the canonical projection of the supplied Bienes register")


def _require_m303_official_filing_period(period: Period) -> None:
    """Refuse non-303 periods before they can reach DP30301's producer fields."""
    if period.standard_code not in _M303_OFFICIAL_FILING_PERIODS:
        raise ValueError(
            "Modelo 303 filing facts require an official quarterly or monthly period "
            f"(1T-4T or 01-12), got {period.registry_token!r}",
        )


class PresenterIdentity(BaseModel):
    """Identity of the presenter for this filing instance.

    Presenter identity is deliberately separate from taxpayer identity.  A
    caller must supply it; no taxpayer-to-presenter fallback exists here.
    """

    model_config = STRICT_FROZEN_CONFIG

    tax_id: SubjectTaxId
    full_name: _NonBlankName


class TaxpayerIdentityFacts(BaseModel):
    """Explicit taxpayer name facts for one filing instance.

    The four fields model distinct official producer meanings.  They are not
    interchangeable aliases: a revision requiring one of them must receive
    that exact fact, and an absent fact remains absent.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    legal_name: _NonBlankName | None
    given_name: _NonBlankName | None
    surnames: _NonBlankName | None
    full_name: _NonBlankName | None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _refuse_entity_and_person_names_together(self) -> TaxpayerIdentityFacts:
        """An entity carries a legal name; a natural person carries given name and surnames.

        The two are exclusive by meaning, and the export reads the taxpayer's
        legal form from which of them is present. Holding both would let a
        requirement stated for natural persons be judged against an entity.
        """
        if self.legal_name is not None and (self.given_name is not None or self.surnames is not None):
            raise ValueError("taxpayer identity cannot carry both an entity legal name and personal names")
        return self


class DeclarationContactFacts(BaseModel):
    """The "persona con quien relacionarse" AEAT asks for on an informativa.

    Distinct from both :class:`TaxpayerIdentityFacts` and
    :class:`PresenterIdentity`: AEAT reserves this pair for whoever it should
    contact ABOUT the declaration, which under a gestor is routinely neither
    the taxpayer nor the transmitting presenter. Filling it from either would
    name the wrong person on a live filing, which is why it is its own fact.

    Both halves are optional and absent stays absent -- AEAT's global rule for
    the informativa header is that an alphanumeric field with no content is
    written to blancos, so an unsupplied contact is a legal filing rather than
    a defect.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    phone: _NonBlankName | None = None
    full_name: _NonBlankName | None = None
    #: AEAT reserves a second telephone and an e-mail beside the pair above on the
    #: informativa header -- modelo 210 cites both. They were absent here, so the layout's
    #: fields resolved to nothing and rendered blank.
    secondary_phone: _NonBlankName | None = None
    email: _NonBlankName | None = None


class Modelo111ProfileFacts(BaseModel):
    """Stable Modelo 111 profile facts consumed by a filing producer."""

    model_config = STRICT_FROZEN_CONFIG

    colegio_concertado: bool | None
    colegio_concertado_origin: FieldOrigin | None = None
    """How the colegio concertado answer was reached, once there is one.

    :attr:`core.field_origin.FieldOrigin.OPERATOR` is the declarant's own
    attestation. :attr:`core.field_origin.FieldOrigin.DERIVED` is a no the
    profile never answered and never had to: the header's conditions are
    positively absent, so the mark follows deterministically and the field
    emits blank. Only a no can be derived -- nothing concludes an attestation
    on the declarant's behalf -- and an unanswered fact carries no origin at
    all, which is what the snapshot check refuses on.
    """

    @model_validator(mode="after")
    def _derived_answers_are_only_a_no(self) -> Self:
        if self.colegio_concertado is None:
            if self.colegio_concertado_origin is not None:
                raise ValueError("an unanswered colegio concertado has no origin")
            return self
        if self.colegio_concertado_origin is None:
            raise ValueError("an answered colegio concertado records how it was reached")
        if self.colegio_concertado and self.colegio_concertado_origin is FieldOrigin.DERIVED:
            raise ValueError("a colegio concertado attestation is never derived")
        return self


_GrupoNumber = Annotated[str, StringConstraints(min_length=1, max_length=16)]
_ForalTerritory = Annotated[str, StringConstraints(min_length=1, max_length=16)]


class Modelo222ProfileFacts(BaseModel):
    """Fiscal-group identity and régimen facts a Modelo 222 filing declares.

    Modelo 222 is the pago fraccionado of a *grupo fiscal*, so the group's own identity is
    not optional context -- it is what the return is about. AEAT's design prescribes a
    format for the número de grupo (``Nota 8``: ``----/--`` estatal, ``---/--A`` foral),
    which is a rule about content, not about an empty field.

    Before this type existed the twenty-three ``m222.*`` producer keys were declared in the
    vocabulary and resolved by nothing, so every one of them rendered blank on a
    non-required field and the return emitted with its group number and its entidad
    dominante empty.

    Every field below is optional EXCEPT the group identity, because AEAT's own design
    leaves the régimen marks blank when they do not apply, and a mark that does not apply
    is genuinely absent rather than unknown. The group number and the dominante are not in
    that category.
    """

    model_config = STRICT_FROZEN_CONFIG

    numero_grupo: _GrupoNumber
    entidad_dominante_identificacion: str
    entidad_dominante_razon_social: str
    #: "1" representante (entidad no dominante), "2" dominante incluida en el grupo fiscal.
    representante_o_dominante: str | None = None
    normativa_territorio_foral: str | None = None
    entidad_dominante_pais_territorio_foral: _ForalTerritory | None = None
    fecha_inicio_periodo_impositivo: str | None = None
    cnae_actividad_principal: _CnaeCode | None = None
    regimen_entidades_navieras_tonelaje: str | None = None
    regimen_reducida_dimension: str | None = None
    cifra_negocios_grupo_doce_meses: str | None = None
    cooperativa_fiscalmente_protegida: str | None = None
    #: The 2023-2024 diseño's single enumerated slot covering both the cooperativa
    #: fiscalmente protegida and the "dos tipos impositivos" question: "0" no consta,
    #: "1" grupo de cooperativas, "2" otros grupos fiscales. The 2025 diseño asks the
    #: two questions separately through the fields above and below.
    cooperativa_o_multiples_tipos: str | None = None
    regimen_entidades_capital_riesgo: str | None = None
    circunstancia_concurrente: str | None = None
    cifra_negocios_periodo_anterior_tramo: str | None = None
    multiples_tipos_impositivos: str | None = None
    tipo_gravamen_impuesto_sociedades: str | None = None
    importe_neto_cifra_negocios_tramo: str | None = None
    modalidad_liquidacion: str | None = None
    comunicacion_datos_adicionales: str | None = None
    numero_referencia_sociedades: str | None = None
    comunicacion_variacion_composicion_grupo: str | None = None
    numero_referencia_sociedades_variacion: str | None = None

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate group number, territory, and principal CNAE widths against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo222ProfileFacts")
        require_form_fit_for(self.numero_grupo, "m222.numero_grupo_max", authority=selected)
        require_form_fit_for(
            self.entidad_dominante_pais_territorio_foral,
            "m222.dominant_territory_max",
            authority=selected,
        )
        require_form_width_for(self.cnae_actividad_principal, "cnae.digits", authority=selected)
        return self


_M353GrupoNumber = Annotated[str, StringConstraints(min_length=1, max_length=16)]
_SiNoMark = Annotated[str, StringConstraints(pattern=r"^[12]$")]
#: Modelo 202 designs 2019 and 2023, page 01 position 126: "0" No consta, "1" Cooperativa, "2" Otras entidades.
_M202CooperativaOMultiplesTipos = Annotated[str, StringConstraints(pattern=r"^[012]$")]
#: Modelo 202 page 01 turnover band (2025 design position 147, 2019 and 2023 position 132): "0" to "3".
_M202ImporteNetoTramo = Annotated[str, StringConstraints(pattern=r"^[0-3]$")]
#: Modelo 202 "Liquidación de modalidad A ó B" (2025 design Nota 11, 2023 design Nota 4).
_M202ModalidadLiquidacion = Annotated[str, StringConstraints(pattern=r"^[AB]$")]
#: Modelo 202 foral territory (2025 design Nota 9, 2019 and 2023 designs Nota 2); the blank is no value.
_M202NormativaForal = Annotated[str, StringConstraints(pattern=r"^[1-4]$")]
_XOrBlankMark = Annotated[str, StringConstraints(pattern=r"^X$")]


class Modelo353ProfileFacts(BaseModel):
    """Grupo de entidades IVA identity and régimen marks a Modelo 353 filing declares.

    Modelo 353 is the *autoliquidación agregada* of the régimen especial del grupo de
    entidades (LIVA art. 163 sexies), so the group's number is what the return is about
    rather than optional colour.

    Before this type existed the five ``m353.*`` producer keys were declared in the
    vocabulary and resolved by nothing, so the número de grupo and the two marks rendered
    from whatever the field's ``required`` flag allowed.

    ``numero_grupo`` is required here. The two régimen marks are required too, and that is
    a departure from the Modelo 222 shape for a grounded reason: AEAT's design gives them
    ``1 -Sí, 2 -No`` and the published layout marks both ``required = true``, so there is
    no blank state to represent -- a filer who is not inscrito declares ``"2"``, not
    nothing. ``sin_actividad`` and ``grupo_normativa_foral`` are the genuinely optional
    ones: the design reads ``X o blanco``.
    """

    model_config = STRICT_FROZEN_CONFIG

    #: Identificación. Nº Grupo -- design offset 109, length 10.
    numero_grupo: _M353GrupoNumber
    #: Tipo régimen especial aplicable, art. 163 sexies.cinco: "1" sí, "2" no.
    regimen_especial_avanzado_elected: _SiNoMark
    #: Inscrito en el Registro de devolución mensual (art. 30 RIVA): "1" sí, "2" no.
    regimen_especial_inscrito_redeme: _SiNoMark
    #: "X o blanco" in the design; absent means the group had activity.
    sin_actividad: _XOrBlankMark | None = None
    #: "X o blanco" in the design; absent means the group is not sometido a normativa foral.
    grupo_normativa_foral: _XOrBlankMark | None = None

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate Modelo 353 group number width against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo353ProfileFacts")
        require_form_fit_for(self.numero_grupo, "m353.numero_grupo_max", authority=selected)
        return self


class GeneralFilingProfileFacts(BaseModel):
    """Explicit absence of modelo-specific producer facts for a layout."""

    model_config = STRICT_FROZEN_CONFIG


class Modelo202ActivityFacts(BaseModel):
    """One repeatable M202 activity fact, without claiming primacy."""

    model_config = STRICT_FROZEN_CONFIG

    cnae: _CnaeCode

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate CNAE width against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo202ActivityFacts")
        require_form_width_for(self.cnae, "cnae.digits", authority=selected)
        return self


class Modelo202ProducerProfile(BaseModel):
    """M202 producer view referencing the canonical taxpayer profile owner.

    The principal CNAE, the datos adicionales marks, the tipo de gravamen and the
    turnover band below are what modelo 202's page 01 cites as header producers.
    The export resolves them from the profile facts the selected edition's layout
    cites and refuses with the profile door before building this view when one
    it needs is unstated, so a value here is a stated or derived answer.

    ``principal_cnae`` is DECLARED, never inferred from ``activities``:
    :class:`Modelo202ActivityFacts` is documented as "one repeatable M202 activity fact,
    without claiming primacy", so picking the first or the largest would invent a primacy
    the substrate deliberately does not carry. AEAT asks which activity is principal, so
    the operator answers it.

    Each "X o blanco" mark is a boolean: ``True`` writes the X and ``False`` the blank
    the design gives a mark that does not apply. ``None`` is a mark the selected
    edition does not cite.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    taxpayer_profile: TaxpayerProfile
    activities: tuple[Modelo202ActivityFacts, ...]
    principal_cnae: _CnaeCode | None = None
    regimen_ley_49_2002_sin_fines_lucrativos: bool | None = None
    regimen_ley_11_2009_socimi: bool | None = None
    regimen_entidades_navieras_tonelaje: bool | None = None
    regimen_articulo_101_lis_reducida_dimension: bool | None = None
    regimen_entidad_capital_riesgo: bool | None = None
    cifra_negocios_doce_meses_umbral: bool | None = None
    cifra_negocios_periodo_anterior_bajo_umbral: bool | None = None
    cooperativa_o_multiples_tipos: _M202CooperativaOMultiplesTipos | None = None
    cooperativa_fiscalmente_protegida: bool | None = None
    multiples_tipos_impositivos: bool | None = None
    tipo_gravamen_impuesto_sociedades: str | None = None
    importe_neto_cifra_negocios_tramo: _M202ImporteNetoTramo | None = None
    marca_instrumental: bool | None = None
    #: "A" the LIS art. 40.2 modality, "B" the art. 40.3 one (2025 design Nota 11).
    modalidad_liquidacion: _M202ModalidadLiquidacion | None = None
    #: "1" Navarra, "2" Guipúzcoa, "3" Vizcaya, "4" Álava (2025 design Nota 9); ``None``
    #: writes the design's blank, which is the answer for a contribuyente under the
    #: common normativa.
    normativa_territorio_foral: _M202NormativaForal | None = None
    comunicacion_datos_adicionales: str | None = None
    numero_referencia_sociedades: str | None = None

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate principal CNAE width against ``authority``."""
        selected = require_explicit_authority(authority, subject="Modelo202ProducerProfile")
        require_form_width_for(self.principal_cnae, "cnae.digits", authority=selected)
        return self


class FilingElectionFacts(BaseModel):
    """Immutable operator elections and their resolved result disposition."""

    model_config = STRICT_FROZEN_CONFIG

    result_disposition: ResultDisposition | None
    payment: PaymentElection
    refund: RefundElection
    prior_domiciliation: PriorDomiciliationElection


class M303FilingFacts(BaseModel):
    """DP30301 facts owned by one immutable Modelo 303 filing instance."""

    model_config = STRICT_FROZEN_CONFIG

    joint_return_elected: bool
    annual_volume_nonzero: bool | None
    insolvency: M303InsolvencyFilingFact | None
    exonerado_390: M303Exonerado390FilingEvidence | None
    regimen_simplificado: M303RegimenSimplificadoFilingEvidence
    regimen_simplificado_result: M303RegimenSimplificadoCalculationResult
    period: Period
    supplier_regime: M303SupplierRegimeArrival
    prorrata_transition: M303ProrrataTransitionArrival
    prorrata_register: ProrrataRegister
    differentiated_contributions: tuple[IvaDifferentiatedDeductionContribution, ...]
    bienes_register: BienesInversionIvaRegister
    regularisation_result: RegistroRegularizacionResult
    #: The registry-resolved figures the regularisation result was produced
    #: under. Carried on the facts rather than resolved here because this
    #: model holds no revision, and because the oracle's independence depends
    #: on comparing the result's own provenance against a bundle supplied
    #: from outside it.
    bienes_parameters: BienesInversionRegularizacionParameters

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _arrivals_share_one_filing_period(self) -> M303FilingFacts:
        _validate_m303_filing_periods(self)
        _validate_m303_calculation_results(self)
        _validate_m303_register_evidence(self)
        return self


def _validate_m303_filing_periods(facts: M303FilingFacts) -> None:
    _require_m303_official_filing_period(facts.period)
    if facts.exonerado_390 is None and is_last_filing_period_of_year(facts.period):
        raise ValueError("M303 last-period filing facts require the Modelo 390 exemption evidence")
    if facts.period != facts.supplier_regime.period or facts.period != facts.prorrata_transition.period:
        raise ValueError("M303 filing facts and arrivals must share one filing period")
    if facts.regularisation_result.regularizacion_year != facts.period.filing_year:
        raise ValueError("M303 regularisation result must use the filing year")


def _validate_m303_calculation_results(facts: M303FilingFacts) -> None:
    if facts.regimen_simplificado_result != facts.regimen_simplificado.calculation_result:
        raise ValueError("M303 filing facts must retain the exact simplified-regime calculation result")
    if facts.regimen_simplificado_result.period != facts.period:
        raise ValueError("M303 filing facts and simplified-regime result must share one filing period")


def _validate_m303_register_evidence(facts: M303FilingFacts) -> None:
    assert_m303_regularisation_result_matches_bienes_register(
        bienes_register=facts.bienes_register,
        regularisation_result=facts.regularisation_result,
        parameters=facts.bienes_parameters,
    )
    if facts.prorrata_transition.is_applicable and not facts.prorrata_register.has_complete_current_entry_coverage(
        facts.period.filing_year
    ):
        raise ValueError("M303 final-period filing facts require complete current-year prorrata register coverage")
    for entry in facts.prorrata_transition.register_evidence:
        if facts.prorrata_register.entry_for(entry.ejercicio, sector_id=entry.sector_id) != entry:
            raise ValueError("M303 prorrata transition arrival evidence must belong to the supplied register")


def resolve_m303_filing_facts(
    *,
    evidence: FilingInstanceEvidence,
    supplier_regime: M303SupplierRegimeArrival,
    prorrata_transition: M303ProrrataTransitionArrival,
    prorrata_register: ProrrataRegister,
    differentiated_contributions: tuple[IvaDifferentiatedDeductionContribution, ...],
    bienes_register: BienesInversionIvaRegister,
    regularisation_result: RegistroRegularizacionResult,
    bienes_parameters: BienesInversionRegularizacionParameters,
) -> M303FilingFacts:
    """Project persisted M303 evidence together with canonical arrival facts."""
    m303 = evidence.m303
    _require_m303_official_filing_period(m303.period)
    return M303FilingFacts(
        joint_return_elected=m303.joint_return_elected,
        annual_volume_nonzero=m303.annual_volume_nonzero,
        insolvency=m303.insolvency,
        exonerado_390=m303.exonerado_390,
        regimen_simplificado=m303.regimen_simplificado,
        regimen_simplificado_result=m303.regimen_simplificado.calculation_result,
        period=m303.period,
        supplier_regime=supplier_regime,
        prorrata_transition=prorrata_transition,
        prorrata_register=prorrata_register,
        differentiated_contributions=differentiated_contributions,
        bienes_register=bienes_register,
        regularisation_result=regularisation_result,
        bienes_parameters=bienes_parameters,
    )


class AmendmentEvidence(BaseModel):
    """Typed evidence for an amendment of an AEAT-accepted filing."""

    model_config = STRICT_FROZEN_CONFIG

    kind: FilingDeclarationKind
    m303_rectificativa_motive: M303RectificativaMotive | None
    original_aeat_receipt: _AeatReceiptNumber

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _motive_belongs_only_to_rectificativa(self) -> AmendmentEvidence:
        if self.m303_rectificativa_motive is not None and self.kind is not FilingDeclarationKind.RECTIFICATIVA:
            raise ValueError("M303 rectificativa motive is valid only for rectificativa evidence")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate original AEAT receipt width against ``authority``."""
        selected = require_explicit_authority(authority, subject="AmendmentEvidence")
        require_form_width_for(self.original_aeat_receipt, "aeat.receipt_digits", authority=selected)
        return self

    @property
    def is_complementaria(self) -> bool:
        """True when this evidence records a complementaria amendment."""
        return self.kind is FilingDeclarationKind.COMPLEMENTARIA

    @property
    def is_sustitutiva(self) -> bool:
        """True when this evidence records a sustitutiva amendment."""
        return self.kind is FilingDeclarationKind.SUSTITUTIVA

    @property
    def is_rectificativa(self) -> bool:
        """True when this evidence records a rectificativa amendment."""
        return self.kind is FilingDeclarationKind.RECTIFICATIVA


class RefundAccountSelection(BaseModel):
    """Secure account selected for a refund disposition."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    role: Literal["refund"]
    account: RefundAccount


class ChargeAccountSelection(BaseModel):
    """Secure account selected for a direct-debit disposition."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    role: Literal["charge"]
    account: ChargeAccount


type SelectedFilingAccount = RefundAccountSelection | ChargeAccountSelection
type FilingModelProfileFacts = (
    GeneralFilingProfileFacts
    | Modelo111ProfileFacts
    | Modelo202ProducerProfile
    | Modelo200ProfileFacts
    | Modelo210ProfileFacts
    | Modelo222ProfileFacts
    | Modelo296ProfileFacts
    | Modelo353ProfileFacts
    | Modelo360ProfileFacts
    | Modelo840ProfileFacts
    | ModeloIVAProfile
)


class FilingProducerSnapshot(BaseModel):
    """Complete immutable filing facts before registry-specific translation."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    modelo: Modelo
    taxpayer_tax_id: SubjectTaxId
    taxpayer_identity: TaxpayerIdentityFacts
    presenter: PresenterIdentity
    #: Defaulted rather than required: every existing caller predates this fact
    #: and none of them can supply it, so demanding it would refuse filings that
    #: are legal without it. An absent contact renders as blancos, which is what
    #: AEAT's own header rule prescribes.
    declaration_contact: DeclarationContactFacts = DeclarationContactFacts()
    model_profile: FilingModelProfileFacts
    elections: FilingElectionFacts
    amendment_evidence: AmendmentEvidence | None
    selected_account: SelectedFilingAccount | None
    m303_filing_facts: M303FilingFacts | None
    m390_filing_facts: M390FilingFacts | None = None
    #: The first day of the período impositivo in progress, resolved from the
    #: entity's stated facts, for a period with no calendar span of its own (a
    #: pago fraccionado). ``None`` for a period with a span, whose own start is
    #: the draft's.
    periodo_impositivo_start: date | None = None

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_model_profile(self) -> FilingProducerSnapshot:
        _validate_snapshot_account_selection(self)
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate model-profile and account-page rules against ``authority``."""
        selected = require_explicit_authority(authority, subject="FilingProducerSnapshot")
        _validate_snapshot_model_profile(self, authority=selected)
        _validate_snapshot_account_governed(self, authority=selected)
        return self


def _validate_snapshot_model_profile(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> None:
    _validate_snapshot_cross_model_facts(snapshot, authority=authority)
    _validate_snapshot_modelo_profile(snapshot, authority=authority)


def _validate_snapshot_cross_model_facts(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> None:
    if snapshot.modelo != form_for_role("iva.periodic", authority=authority) and snapshot.m303_filing_facts is not None:
        raise ValueError("M303FilingFacts are valid only for modelo 303")
    if (
        snapshot.modelo != form_for_role("iva.annual_summary", authority=authority)
        and snapshot.m390_filing_facts is not None
    ):
        raise ValueError("M390FilingFacts are valid only for modelo 390")
    if (
        snapshot.modelo != form_for_role("iva.periodic", authority=authority)
        and snapshot.amendment_evidence is not None
        and snapshot.amendment_evidence.m303_rectificativa_motive is not None
    ):
        raise ValueError("M303 rectificativa motive is valid only for modelo 303")


def _validate_snapshot_modelo_profile(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> None:
    if snapshot.modelo == form_for_role("withholding.work_periodic", authority=authority):
        _validate_modelo_111_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("sociedades.annual", authority=authority):
        _validate_modelo_200_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("sociedades.instalment", authority=authority):
        _validate_modelo_202_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("sociedades.group_instalment", authority=authority):
        _validate_modelo_222_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("iva.periodic", authority=authority):
        _validate_modelo_303_snapshot(snapshot, authority=authority)
        return
    if snapshot.modelo == form_for_role("irnr.withholding_annual", authority=authority):
        _validate_modelo_296_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("iva.group_periodic", authority=authority):
        _validate_modelo_353_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("iva.foreign_refund", authority=authority):
        _validate_modelo_360_snapshot(snapshot)
        return
    if snapshot.modelo == form_for_role("iae.census_declaration", authority=authority):
        _validate_modelo_840_snapshot(snapshot)
        return
    _validate_general_modelo_snapshot(snapshot)


def _validate_modelo_200_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 200 carries repeated party, holding and establishment pages of its own.

    Six records of the return are made entirely of projection fields -- the
    administradores, the participaciones, the establecimientos permanentes, the
    INCN communication, the operaciones de reestructuración and the
    transparencia fiscal internacional -- and their rows exist nowhere but this
    profile.  A general profile resolves none of them, so the return would
    render with every one of those pages absent.
    """
    if not isinstance(snapshot.model_profile, Modelo200ProfileFacts):
        raise ValueError("modelo 200 requires Modelo200ProfileFacts")


def _validate_modelo_840_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 840's Anexo lists the stored premises; a general profile carries none of them."""
    if not isinstance(snapshot.model_profile, Modelo840ProfileFacts):
        raise ValueError("modelo 840 requires Modelo840ProfileFacts")


def _validate_modelo_296_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 296 identifies a declarante and an ejercicio; it cannot be filed without them."""
    if not isinstance(snapshot.model_profile, Modelo296ProfileFacts):
        raise ValueError("modelo 296 requires Modelo296ProfileFacts")


def _validate_modelo_353_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 353 is the grupo de entidades aggregate; it cannot be filed without it."""
    if not isinstance(snapshot.model_profile, Modelo353ProfileFacts):
        raise ValueError("modelo 353 requires Modelo353ProfileFacts")


def _validate_modelo_360_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 360 is a solicitud de devolución; DR360 makes its datos bancarios obligatorio.

    Campos 115 and 116 -- the IBAN and the banco-BIC -- are both required, so a solicitud
    without a selected refund account, or with one that carries no BIC, has nowhere to be
    paid and is refused here rather than at the first blank position.
    """
    if not isinstance(snapshot.model_profile, Modelo360ProfileFacts):
        raise ValueError("modelo 360 requires Modelo360ProfileFacts")
    selected = snapshot.selected_account
    if not isinstance(selected, RefundAccountSelection) or selected.account.iban is None:
        raise ValueError("modelo 360 requires a selected refund account")
    if not selected.account.swift_bic.strip():
        raise ValueError("modelo 360 requires the refund account's banco-BIC")


def _validate_modelo_222_snapshot(snapshot: FilingProducerSnapshot) -> None:
    """Modelo 222 is a grupo fiscal return; it cannot be filed without the group."""
    if not isinstance(snapshot.model_profile, Modelo222ProfileFacts):
        raise ValueError("modelo 222 requires Modelo222ProfileFacts")


_COLEGIO_CONCERTADO_PATH: Final = "withholding.colegio_concertado"


def _validate_modelo_111_snapshot(snapshot: FilingProducerSnapshot) -> None:
    if not isinstance(snapshot.model_profile, Modelo111ProfileFacts):
        raise ValueError("modelo 111 requires Modelo111ProfileFacts")
    if snapshot.model_profile.colegio_concertado is None:
        raise FilingProducerSnapshotError(
            "Modelo 111 colegio_concertado must be explicitly declared",
            translated_message="application.filing.export.errors.m111_colegio_concertado_undeclared",
            context={"reason": "m111_colegio_concertado_undeclared", "profile_path": _COLEGIO_CONCERTADO_PATH},
            precondition_verdict=profile_required_facts_missing_verdict(
                modelo=str(snapshot.modelo),
                field_paths=(_COLEGIO_CONCERTADO_PATH,),
            ),
        )


def _validate_modelo_202_snapshot(snapshot: FilingProducerSnapshot) -> None:
    if not isinstance(snapshot.model_profile, Modelo202ProducerProfile):
        raise ValueError("modelo 202 requires Modelo202ProducerProfile")


def _validate_modelo_303_snapshot(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> None:
    if not isinstance(snapshot.model_profile, ModeloIVAProfile):
        raise ValueError("modelo 303 requires the canonical ModeloIVAProfile")
    if snapshot.m303_filing_facts is None:
        raise ValueError("modelo 303 requires complete M303FilingFacts")
    if not isinstance(authority, PinnedAuthorityOperation):
        raise ValueError("M303 filing snapshot validation requires a published generation-pinned authority")
    amendment = snapshot.amendment_evidence
    motive_applicable = m303_rectificativa_motive_is_applicable(
        registry_revision_id=snapshot.m303_filing_facts.regimen_simplificado.regimen_snapshot.orden.registry_revision_id,
        record_design=snapshot.m303_filing_facts.regimen_simplificado.regimen_snapshot.record_design,
        operation=authority,
    )
    has_rectificativa = amendment is not None and amendment.is_rectificativa
    has_motive = amendment is not None and amendment.m303_rectificativa_motive is not None
    if motive_applicable and has_rectificativa != has_motive:
        raise ValueError("applicable M303 rectificativa evidence requires exactly one canonical motive")
    if not motive_applicable and has_motive:
        raise ValueError("M303 rectificativa motive is prohibited outside the admitted record-design sources")


def _validate_general_modelo_snapshot(snapshot: FilingProducerSnapshot) -> None:
    if not isinstance(snapshot.model_profile, GeneralFilingProfileFacts):
        raise ValueError(f"modelo {snapshot.modelo.value} requires GeneralFilingProfileFacts")


def _validate_snapshot_account_selection(snapshot: FilingProducerSnapshot) -> None:
    disposition = snapshot.elections.result_disposition
    if disposition is ResultDisposition.DOMICILIACION:
        _validate_domiciliacion_selection(snapshot)
    elif snapshot.elections.payment is PaymentElection.DOMICILIACION:
        raise ValueError("domiciliacion payment election requires the matching result disposition")
    elif disposition is not None and result_disposition_is_refund(disposition):
        if not isinstance(snapshot.selected_account, RefundAccountSelection):
            raise ValueError("refund disposition requires a selected refund account")
    elif snapshot.selected_account is not None and not isinstance(snapshot.selected_account, RefundAccountSelection):
        raise ValueError("a result disposition without an account must not retain one")


def _validate_snapshot_account_governed(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> None:
    disposition = snapshot.elections.result_disposition
    if disposition is ResultDisposition.DOMICILIACION:
        return
    if disposition is not None and result_disposition_is_refund(disposition):
        return
    if snapshot.selected_account is not None and not _account_page_carries_refund_account(
        snapshot, authority=authority
    ):
        raise ValueError("a result disposition without an account must not retain one")


def _validate_domiciliacion_selection(snapshot: FilingProducerSnapshot) -> None:
    if snapshot.elections.payment is not PaymentElection.DOMICILIACION:
        raise ValueError("domiciliacion disposition requires the matching payment election")
    if not isinstance(snapshot.selected_account, ChargeAccountSelection):
        raise ValueError("domiciliacion disposition requires a selected charge account")


def _account_page_carries_refund_account(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> bool:
    """Whether the record design carries the refund account whatever the disposition says.

    Modelo 303 Nota 3 does so for a rectificativa keeping its prior domiciliation, and
    modelo 360 always does: a solicitud de devolución has no result casilla to derive a
    refund disposition from, yet DR360 campos 113-117 are its obligatorio datos bancarios.
    """
    return _m303_nota_three_shape(snapshot, authority=authority) or snapshot.modelo == form_for_role(
        "iva.foreign_refund", authority=authority
    )


def _m303_nota_three_shape(snapshot: FilingProducerSnapshot, *, authority: GovernedFactSource) -> bool:
    """Whether Modelo 303 Nota 3 may carry the refund account on the account page."""
    amendment = snapshot.amendment_evidence
    return (
        snapshot.modelo == form_for_role("iva.periodic", authority=authority)
        and amendment is not None
        and amendment.is_rectificativa
        and snapshot.elections.prior_domiciliation is PriorDomiciliationElection.KEEP
    )


def _registered_snapshot_refusal(error: ValueError) -> FilingProducerSnapshotError | None:
    """Return the typed refusal a snapshot validator raised, if it raised one.

    The validation boundary re-raises a registered refusal as the builtin
    ``ValueError`` Pydantic requires, keeping the refusal as its cause, and
    Pydantic keeps that ``ValueError`` in the error context. Recovering it
    keeps the refusal's structured context rather than only its message.
    """
    if not isinstance(error, ValidationError):
        return None
    for detail in error.errors(include_url=False):
        context = detail.get("ctx")
        nested = context.get("error") if isinstance(context, dict) else None
        cause = nested.__cause__ if isinstance(nested, BaseException) else None
        if isinstance(cause, FilingProducerSnapshotError):
            return cause
    return None


def build_filing_producer_snapshot(
    *,
    modelo: Modelo,
    taxpayer_tax_id: SubjectTaxId,
    taxpayer_identity: TaxpayerIdentityFacts,
    presenter: PresenterIdentity,
    model_profile: FilingModelProfileFacts,
    elections: FilingElectionFacts,
    amendment_evidence: AmendmentEvidence | None,
    refund_account: RefundAccount | None,
    charge_account: ChargeAccount | None,
    m303_filing_facts: M303FilingFacts | None,
    authority: GovernedFactSource,
    declaration_contact: DeclarationContactFacts | None = None,
    account_page_refund_account: bool = False,
    periodo_impositivo_start: date | None = None,
) -> FilingProducerSnapshot:
    """Build a snapshot retaining only the account selected by disposition.

    The snapshot is validated against ``authority`` before it is returned, so
    the governed model-profile and account-page facts, and those of every nested
    fact, are checked at the point the snapshot is assembled.

    ``declaration_contact`` is optional so every caller that predates the
    informativa contact fact keeps working unchanged; an absent contact renders
    as blancos, which is what AEAT's own header rule prescribes.

    ``account_page_refund_account`` selects the refund account although the
    disposition is not a refund: Modelo 303 Nota 3, and every modelo 360 solicitud.
    """
    selected_account = _select_filing_account(
        elections,
        refund_account=refund_account,
        charge_account=charge_account,
        account_page_refund_account=account_page_refund_account,
    )
    try:
        return validate_governed_model(
            FilingProducerSnapshot(
                modelo=modelo,
                taxpayer_tax_id=taxpayer_tax_id,
                taxpayer_identity=taxpayer_identity,
                presenter=presenter,
                model_profile=model_profile,
                elections=elections,
                amendment_evidence=amendment_evidence,
                selected_account=selected_account,
                m303_filing_facts=m303_filing_facts,
                m390_filing_facts=None,
                declaration_contact=declaration_contact or DeclarationContactFacts(),
                periodo_impositivo_start=periodo_impositivo_start,
            ),
            authority=authority,
        )
    except ValueError as exc:
        raise _registered_snapshot_refusal(exc) or _snapshot_design_fault(
            str(exc), reason="snapshot_inconsistent"
        ) from exc


def _select_filing_account(
    elections: FilingElectionFacts,
    *,
    refund_account: RefundAccount | None,
    charge_account: ChargeAccount | None,
    account_page_refund_account: bool,
) -> SelectedFilingAccount | None:
    if elections.result_disposition is ResultDisposition.DOMICILIACION:
        if charge_account is None:
            raise _snapshot_design_fault("domiciliacion requires a charge account", reason="charge_account_absent")
        return ChargeAccountSelection(role="charge", account=charge_account)
    if elections.result_disposition is not None and result_disposition_is_refund(elections.result_disposition):
        if refund_account is None or refund_account.iban is None:
            raise _snapshot_design_fault("refund disposition requires a refund account", reason="refund_account_absent")
        return RefundAccountSelection(role="refund", account=refund_account)
    if account_page_refund_account:
        # Modelo 303 Nota 3 and modelo 360: the account page carries the refund
        # account even though the disposition itself is not a refund.
        if refund_account is None or refund_account.iban is None:
            raise _snapshot_design_fault(
                "the account page requires a refund account", reason="account_page_refund_account_absent"
            )
        return RefundAccountSelection(role="refund", account=refund_account)
    return None


__all__ = [
    "AmendmentEvidence",
    "ChargeAccountSelection",
    "FilingElectionFacts",
    "FilingModelProfileFacts",
    "FilingProducerSnapshot",
    "FilingProducerSnapshotError",
    "GeneralFilingProfileFacts",
    "M303FilingFacts",
    "M303InsolvencyFilingFact",
    "M303InsolvencyFilingSubtype",
    "Modelo111ProfileFacts",
    "Modelo202ActivityFacts",
    "Modelo202ProducerProfile",
    "PresenterIdentity",
    "RefundAccountSelection",
    "SelectedFilingAccount",
    "TaxpayerIdentityFacts",
    "assert_m303_regularisation_result_matches_bienes_register",
    "build_filing_producer_snapshot",
    "resolve_m303_filing_facts",
]
