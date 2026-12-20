"""Typed Modelo 303 annual handoff and filing-instance evidence."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Self

from pydantic import BaseModel, field_serializer, field_validator, model_validator

from ...core.aggregation import BindingSourceKind
from ...core.authority_grade import RegistryAuthorityGrade
from ...core.casilla_id import CasillaId
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.filing_projection_ref import M303RegimenSimplificadoFact
from ...core.filing_year import FilingYear
from ...core.hashing import content_hash_hex
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operator_action_enums import NoRecoveryOutcome
from ...core.period import Period
from ..calculations.registry.authority import PinnedAuthorityOperation
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from ..calculations.registry.ids import RevisionId
from ..calculations.registry.m303_orden_projection_models import M303RegimenSimplificadoSnapshot
from ..calculations.registry.schema_references import RegistrySnapshotRef
from ..filing_evidence import FilingEvidenceReference
from ..identifiers import canonical_decimal_string
from ..iva.refund_eligibility import is_last_filing_period_of_year
from ..iva.regimen_simplificado_rows import (
    ActividadNoAgricolaSimplificado,
    M303RegimenSimplificadoScopeDecision,
    RegimenSimplificadoActivity,
    RegimenSimplificadoFilingRows,
)
from .calculation_revision_m303_evidence import (
    M303DANAEligibilityEvidence,
    M303Exonerado390FilingEvidence,
    M303InsolvencyFilingFact,
    M303RegimenSimplificadoActivityCalculationResult,
    M303RegimenSimplificadoCalculationResult,
)
from .errors import ModeloValidatedRecord, ModeloValidationError


def _selected_m303_revision_declares_fact(
    *,
    filing_year: int,
    period: Period,
    operation: GovernedFactSource,
) -> bool:
    """Read a simplified-regime fact declaration from the selected M303 revision."""
    if not isinstance(operation, PinnedAuthorityOperation):
        raise ModeloValidationError(
            "M303 revision selection requires a generation-pinned authority operation",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.REGISTRY_DECLARATION,
        )
    snapshot = operation.snapshot(
        "303",
        filing_year=filing_year,
        period=period.registry_token,
        on=date(filing_year, 12, 31),
        grade=RegistryAuthorityGrade.APPLICABILITY,
    )
    return any(
        getattr(endpoint.projection_ref, "fact", None) is M303RegimenSimplificadoFact.DANA_ELEGIBLE
        for endpoint in snapshot.revision.projection_endpoints
    )


def _resolve_m303_m390_handoff_declarations(
    *,
    source_filing_year: int,
    source_period: str,
    target_filing_year: int,
    target_period: str,
    operation: PinnedAuthorityOperation,
) -> tuple[object, object, object]:
    """Resolve selected cross-model handoff surfaces without local declarations."""
    source_report = operation.revision_for_context(
        "303",
        filing_year=source_filing_year,
        period=source_period,
        on=date(source_filing_year, 12, 31),
    )
    target_report = operation.revision_for_context(
        "390",
        filing_year=target_filing_year,
        period=target_period,
        on=date(target_filing_year, 12, 31),
    )
    if not any(
        binding.provider.kind is BindingSourceKind.M303_REGIMEN_SIMPLIFICADO_ANNUAL_SUMMARY
        for binding in target_report.bindings
    ):
        raise ModeloValidationError(
            "selected Modelo 390 revision has no M303 annual-summary handoff bindings",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.REGISTRY_DECLARATION,
        )
    return source_report, target_report, target_report.bindings


class M303RegimenSimplificadoAnnualSummaryHandoff(BaseModel):
    """One frozen, source-identified cross-model handoff.

    The handoff is calculated before its enclosing target revision has an id.
    Its digest and unsigned identity payload therefore deliberately exclude
    :attr:`target_calculation_revision_id`; persistence derives the target
    revision id from the unsigned payload and then stamps that id on this
    immutable envelope.  No relation, observation replay, or manual binding
    override can substitute for this exact source calculation contract.
    """

    model_config = STRICT_FROZEN_CONFIG

    source_bucket_id: BucketId
    source_modelo: str
    source_work_unit_id: WorkUnitId
    source_calculation_revision_id: CalculationRevisionId
    source_registry_revision_id: RevisionId
    source_filing_year: FilingYear
    source_period: Period
    source_result_digest: ContentDigest
    # An exact empty tuple is meaningful when the immutable, filed 303 evidence
    # positively proves that the simplified-regime activity cohort is empty.
    # It must remain distinguishable from a missing filing-instance envelope,
    # which the application assembler refuses before it reaches this carrier.
    source_evidence_references: tuple[FilingEvidenceReference, ...] = ()
    target_bucket_id: BucketId
    target_modelo: str
    target_work_unit_id: WorkUnitId
    target_registry_revision_id: RevisionId
    target_filing_year: FilingYear
    target_period: Period
    values: Mapping[CasillaId, Decimal]
    target_calculation_revision_id: CalculationRevisionId | None = None
    digest: ContentDigest

    @property
    def source_registry_snapshot_ref(self) -> RegistrySnapshotRef:
        """Canonical source registry coordinate carried by the distributed fields."""
        return RegistrySnapshotRef(
            modelo=self.source_modelo,
            revision_id=self.source_registry_revision_id,
            modelo_year=self.source_filing_year,
            period=self.source_period.registry_token,
        )

    @property
    def target_registry_snapshot_ref(self) -> RegistrySnapshotRef:
        """Canonical target registry coordinate carried by the distributed fields."""
        return RegistrySnapshotRef(
            modelo=self.target_modelo,
            revision_id=self.target_registry_revision_id,
            modelo_year=self.target_filing_year,
            period=self.target_period.registry_token,
        )

    @classmethod
    def assembled(
        cls,
        *,
        source_bucket_id: BucketId,
        source_modelo: str,
        source_work_unit_id: WorkUnitId,
        source_calculation_revision_id: CalculationRevisionId,
        source_registry_revision_id: RevisionId,
        source_filing_year: int,
        source_period_code: str,
        source_result_digest: ContentDigest,
        source_evidence_references: tuple[FilingEvidenceReference, ...],
        target_bucket_id: BucketId,
        target_modelo: str,
        target_work_unit_id: WorkUnitId,
        target_registry_revision_id: RevisionId,
        target_filing_year: int,
        target_period_code: str,
        values: Mapping[CasillaId, Decimal],
        operation: PinnedAuthorityOperation,
    ) -> Self:
        """Build an unsigned handoff with its content digest.

        This is the only pre-persistence constructor.  Revision-selected
        relation metadata supplies model and period coordinates; this carrier
        retains only generic identity and evidence mechanics.
        """
        _resolve_m303_m390_handoff_declarations(
            source_filing_year=source_filing_year,
            source_period=source_period_code,
            target_filing_year=target_filing_year,
            target_period=target_period_code,
            operation=operation,
        )
        source_period = Period.from_year_and_code(source_filing_year, source_period_code)
        target_period = Period.from_year_and_code(target_filing_year, target_period_code)
        unsigned = cls.model_construct(
            source_bucket_id=source_bucket_id,
            source_modelo=source_modelo,
            source_work_unit_id=source_work_unit_id,
            source_calculation_revision_id=source_calculation_revision_id,
            source_registry_revision_id=source_registry_revision_id,
            source_filing_year=source_filing_year,
            source_period=source_period,
            source_result_digest=source_result_digest,
            source_evidence_references=source_evidence_references,
            target_bucket_id=target_bucket_id,
            target_modelo=target_modelo,
            target_work_unit_id=target_work_unit_id,
            target_registry_revision_id=target_registry_revision_id,
            target_filing_year=target_filing_year,
            target_period=target_period,
            values=values,
            target_calculation_revision_id=None,
            digest="",
        )
        return cls(
            source_bucket_id=source_bucket_id,
            source_modelo=source_modelo,
            source_work_unit_id=source_work_unit_id,
            source_calculation_revision_id=source_calculation_revision_id,
            source_registry_revision_id=source_registry_revision_id,
            source_filing_year=source_filing_year,
            source_period=source_period,
            source_result_digest=source_result_digest,
            source_evidence_references=source_evidence_references,
            target_bucket_id=target_bucket_id,
            target_modelo=target_modelo,
            target_work_unit_id=target_work_unit_id,
            target_registry_revision_id=target_registry_revision_id,
            target_filing_year=target_filing_year,
            target_period=target_period,
            values=values,
            digest=_m303_regimen_simplificado_annual_summary_handoff_digest(unsigned),
        )

    def stamped_for_target_calculation_revision(
        self,
        target_calculation_revision_id: CalculationRevisionId,
    ) -> Self:
        """Return this unsigned carrier stamped for its containing revision."""
        return type(self).model_validate(
            {
                **self.model_dump(mode="python"),
                "target_calculation_revision_id": target_calculation_revision_id,
            },
        )

    def unsigned_identity_payload(self) -> dict[str, object]:
        """Return the canonical, target-id-free payload used in revision identity."""
        return _m303_regimen_simplificado_annual_summary_handoff_payload(self)

    @field_validator("values")
    @classmethod
    @pydantic_validation_boundary
    def _freeze_values(cls, value: Mapping[CasillaId, Decimal]) -> Mapping[CasillaId, Decimal]:
        values = dict(value)
        if not values:
            raise ModeloValidationError(
                "cross-model handoff must carry at least one selected value",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return MappingProxyType(values)

    @field_serializer("values")
    def _serialize_values(self, value: Mapping[CasillaId, Decimal]) -> dict[CasillaId, Decimal]:
        """Emit the immutable mapping as an ordinary canonical JSON object."""
        return dict(value)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_immutable_coordinate_and_digest(self) -> M303RegimenSimplificadoAnnualSummaryHandoff:
        if self.source_bucket_id != self.target_bucket_id:
            raise ModeloValidationError(
                "M303 simplified annual-summary handoff source and target bucket must agree",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if self.source_filing_year != self.target_filing_year:
            raise ModeloValidationError(
                "M303 simplified annual-summary handoff source and target filing year must agree",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        expected_digest = _m303_regimen_simplificado_annual_summary_handoff_digest(self)
        if self.digest != expected_digest:
            raise ModeloValidationError(
                "M303 simplified annual-summary handoff digest does not match its immutable unsigned payload",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self


def _m303_regimen_simplificado_annual_summary_handoff_payload(
    handoff: M303RegimenSimplificadoAnnualSummaryHandoff,
) -> dict[str, object]:
    """Canonical target-id-free payload for a selected cross-model handoff."""
    return {
        "source": {
            "bucket_id": handoff.source_bucket_id,
            "modelo": handoff.source_modelo,
            "work_unit_id": handoff.source_work_unit_id,
            "calculation_revision_id": handoff.source_calculation_revision_id,
            "registry_revision_id": handoff.source_registry_revision_id,
            "filing_year": handoff.source_filing_year,
            "period": handoff.source_period.registry_token,
            "result_digest": handoff.source_result_digest,
            "evidence_references": tuple(item.model_dump(mode="json") for item in handoff.source_evidence_references),
        },
        "target": {
            "bucket_id": handoff.target_bucket_id,
            "modelo": handoff.target_modelo,
            "work_unit_id": handoff.target_work_unit_id,
            "registry_revision_id": handoff.target_registry_revision_id,
            "filing_year": handoff.target_filing_year,
            "period": handoff.target_period.registry_token,
        },
        "values": tuple(
            {
                "casilla_id": casilla_id,
                "value": canonical_decimal_string(handoff.values[casilla_id]),
            }
            for casilla_id in sorted(handoff.values, key=str)
        ),
    }


def _m303_regimen_simplificado_annual_summary_handoff_digest(
    handoff: M303RegimenSimplificadoAnnualSummaryHandoff,
) -> str:
    """Return the digest of a handoff without its post-derivation target id."""
    return content_hash_hex(_m303_regimen_simplificado_annual_summary_handoff_payload(handoff))


class M303RegimenSimplificadoFilingEvidence(BaseModel):
    """Taxpayer rows bound to the exact annual Orden and record-design snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    scope_decision: M303RegimenSimplificadoScopeDecision
    rows: RegimenSimplificadoFilingRows
    regimen_snapshot: M303RegimenSimplificadoSnapshot
    dana_eligibility: M303DANAEligibilityEvidence | None
    calculation_result: M303RegimenSimplificadoCalculationResult

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _rows_match_scope_and_snapshot(self) -> M303RegimenSimplificadoFilingEvidence:
        if self.scope_decision != self.regimen_snapshot.scope_decision:
            raise ModeloValidationError(
                "M303 simplified-regime evidence scope disagrees with its annual Orden snapshot",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        # The snapshot binds its filing year to the Orden it applies, which a projected year takes
        # from the nearest published edition; the rows and result carry the filing year itself.
        if self.rows.ejercicio != self.regimen_snapshot.filing_year:
            raise ModeloValidationError(
                "M303 simplified-regime evidence year disagrees with its annual Orden snapshot",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        _validate_m303_regimen_simplificado_result_coordinate(self)
        if self.scope_decision.is_not_claimed:
            if self.rows.activities:
                raise ModeloValidationError(
                    "general M303 scope must not carry simplified-regime activity evidence",
                    no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                    record=ModeloValidatedRecord.CALCULATION_REVISION,
                )
        elif not self.rows.activities:
            raise ModeloValidationError(
                "simplified or mixed M303 scope requires activity evidence",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self


def _validate_m303_regimen_simplificado_result_coordinate(
    evidence: M303RegimenSimplificadoFilingEvidence,
) -> None:
    """Require the retained result to name exactly these rows and annual Orden coordinate."""
    _validate_m303_result_snapshot_coordinate(evidence)
    _validate_m303_result_activity_order(evidence)
    _validate_m303_result_activity_evidence(evidence)


def _validate_m303_result_snapshot_coordinate(evidence: M303RegimenSimplificadoFilingEvidence) -> None:
    result = evidence.calculation_result
    orden = evidence.regimen_snapshot.orden
    record_design = evidence.regimen_snapshot.record_design
    if (
        result.ejercicio,
        result.registry_revision_id,
        result.orden_source_ref,
        result.orden_source_content_digest,
        result.record_design_source_ref,
        result.record_design_content_digest,
        result.record_design_epoch,
    ) != (
        evidence.regimen_snapshot.filing_year,
        orden.registry_revision_id,
        orden.source_ref,
        orden.source_content_digest,
        record_design.id,
        record_design.sha256,
        record_design.record_design_epoch,
    ):
        raise ModeloValidationError(
            "M303 simplified calculation result disagrees with its annual Orden coordinate",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def _validate_m303_result_activity_order(evidence: M303RegimenSimplificadoFilingEvidence) -> None:
    result = evidence.calculation_result
    row_activities = tuple(evidence.rows.activities)
    if tuple(item.activity_id for item in result.activities) != tuple(item.activity_id for item in row_activities):
        raise ModeloValidationError(
            "M303 simplified calculation result must retain every filing activity in row order",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if tuple(item.orden_id for item in result.activities) != tuple(item.orden_id for item in row_activities):
        raise ModeloValidationError(
            "M303 simplified calculation result Orden identities disagree with filing rows",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def _validate_m303_result_activity_evidence(evidence: M303RegimenSimplificadoFilingEvidence) -> None:
    row_activities = tuple(evidence.rows.activities)
    for row, activity_result in zip(row_activities, evidence.calculation_result.activities, strict=True):
        _validate_m303_result_activity_row(activity_result, row)


def _validate_m303_result_activity_row(
    activity_result: M303RegimenSimplificadoActivityCalculationResult,
    row: RegimenSimplificadoActivity,
) -> None:
    if not isinstance(row, ActividadNoAgricolaSimplificado):
        raise ModeloValidationError(
            "M303 simplified calculation result cannot resolve agricultural activity rows",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    expected_evidence = _m303_regimen_simplificado_activity_evidence_references(row)
    if activity_result.evidence_references != expected_evidence:
        raise ModeloValidationError(
            "M303 simplified calculation result evidence references disagree with filing rows",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if tuple(item.module_identity for item in activity_result.module_results) != tuple(
        item.module_identity for item in row.modulos
    ):
        raise ModeloValidationError(
            "M303 simplified calculation result modules disagree with filing rows",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )
    if tuple(item.evidence_reference for item in activity_result.module_results) != tuple(
        item.evidence_reference for item in row.modulos
    ):
        raise ModeloValidationError(
            "M303 simplified calculation result module evidence disagrees with filing rows",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.CALCULATION_REVISION,
        )


def _m303_regimen_simplificado_activity_evidence_references(
    row: RegimenSimplificadoActivity,
) -> tuple[FilingEvidenceReference, ...]:
    """Return the ordered immutable evidence identity carried by one filing row."""
    if not isinstance(row, ActividadNoAgricolaSimplificado):
        return (row.evidence_reference, *(item.evidence_reference for item in row.facts))
    return (
        row.evidence_reference,
        *(item.evidence_reference for item in row.modulos),
        *(item.evidence_reference for item in row.facts),
        *((row.lorca_eligibility.evidence_reference,) if row.lorca_eligibility is not None else ()),
    )


class M303FilingInstanceEvidence(BaseModel):
    """Complete operator-selected facts bound to one Modelo 303 revision."""

    model_config = STRICT_FROZEN_CONFIG

    period: Period
    joint_return_elected: bool
    #: DP30301 Nota 3 prints this answer only for a filer exempt from Modelo 390 in the last period.
    annual_volume_nonzero: bool | None
    insolvency: M303InsolvencyFilingFact | None
    #: DP30301 Nota 4 asks for the Modelo 390 exemption only in the last period of the year.
    exonerado_390: M303Exonerado390FilingEvidence | None
    regimen_simplificado: M303RegimenSimplificadoFilingEvidence

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _all_evidence_uses_the_filing_year(self) -> M303FilingInstanceEvidence:
        if self.exonerado_390 is None and is_last_filing_period_of_year(self.period):
            raise ModeloValidationError(
                "M303 last-period filing evidence requires the Modelo 390 exemption evidence",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        if self.regimen_simplificado.rows.ejercicio != self.period.filing_year:
            raise ModeloValidationError(
                "M303 filing evidence must use the work-period filing year",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        result = self.regimen_simplificado.calculation_result
        if result.period != self.period:
            raise ModeloValidationError(
                "M303 simplified calculation result must use the filing period",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate nested M303 evidence and revision-governed DANA applicability."""
        selected = require_explicit_authority(
            authority,
            subject="M303FilingInstanceEvidence.validate_governed_facts",
        )
        if self.exonerado_390 is not None:
            self.exonerado_390.validate_governed_facts(selected)
        self.regimen_simplificado.calculation_result.validate_governed_facts(selected)
        eligibility = self.regimen_simplificado.dana_eligibility
        requires_dana_eligibility = (
            is_last_filing_period_of_year(self.period)
            and not self.regimen_simplificado.scope_decision.is_not_claimed
            and _selected_m303_revision_declares_fact(
                filing_year=self.period.filing_year,
                period=self.period,
                operation=selected,
            )
        )
        if requires_dana_eligibility != (eligibility is not None):
            raise ModeloValidationError(
                "M303 DANA eligibility evidence is valid only for the 2024 annual simplified result",
                no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
                record=ModeloValidatedRecord.CALCULATION_REVISION,
            )
        return self


class FilingInstanceEvidence(BaseModel):
    """Closed filing-instance evidence envelope persisted on a revision."""

    model_config = STRICT_FROZEN_CONFIG

    m303: M303FilingInstanceEvidence

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Validate wrapped filing-instance evidence against ``authority``."""
        selected = require_explicit_authority(authority, subject="FilingInstanceEvidence.validate_governed_facts")
        self.m303.validate_governed_facts(selected)
        return self


def create_m303_filing_instance_evidence(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> M303FilingInstanceEvidence:
    """Construct and validate one :class:`M303FilingInstanceEvidence` against ``authority``."""
    return load_governed_model(M303FilingInstanceEvidence, fields, authority=authority)


def load_m303_filing_instance_evidence(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> M303FilingInstanceEvidence:
    """Validate serialized ``data`` into a :class:`M303FilingInstanceEvidence` under ``authority``."""
    return load_governed_model(M303FilingInstanceEvidence, data, authority=authority, strict=strict)


def validate_m303_filing_instance_evidence(
    evidence: M303FilingInstanceEvidence,
    *,
    authority: GovernedFactSource,
) -> M303FilingInstanceEvidence:
    """Validate an existing :class:`M303FilingInstanceEvidence` against ``authority``."""
    return validate_governed_model(evidence, authority=authority)


def create_filing_instance_evidence(
    *,
    authority: GovernedFactSource,
    **fields: object,
) -> FilingInstanceEvidence:
    """Construct and validate one :class:`FilingInstanceEvidence` against ``authority``."""
    return load_governed_model(FilingInstanceEvidence, fields, authority=authority)


def load_filing_instance_evidence(
    data: object,
    *,
    authority: GovernedFactSource,
    strict: bool | None = None,
) -> FilingInstanceEvidence:
    """Validate serialized ``data`` into a :class:`FilingInstanceEvidence` under ``authority``."""
    return load_governed_model(FilingInstanceEvidence, data, authority=authority, strict=strict)


def validate_filing_instance_evidence(
    evidence: FilingInstanceEvidence,
    *,
    authority: GovernedFactSource,
) -> FilingInstanceEvidence:
    """Validate an existing :class:`FilingInstanceEvidence` against ``authority``."""
    return validate_governed_model(evidence, authority=authority)
