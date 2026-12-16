"""Registered profile-bound context read for a guided Modelo amendment.

Core types: :class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`,
:class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.
"""

from __future__ import annotations

from functools import partial
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.casilla_id import CasillaId
from ...core.external_constants import OutputLanguage
from ...core.identity.hex_ids import FilingRecordId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import profile_operation_subject
from ...domain.calculations.registry.amendment_regime_policy import permitted_amendment_kind_values_for_period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.calculations.registry.query_reports import ModeloCasillaRow
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.calculation_revision_amendment import (
    AMENDMENT_DECLARATION_KINDS,
    m303_rectificativa_motive_is_applicable,
)
from ...domain.modelos.filing_record import FilingDeclarationKind, ModeloRecord
from ...domain.modelos.work_unit import WorkUnit
from ..operations.access_resolution import (
    LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_or_fresh_single_period_access,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .amendment_evidence import AmendmentEvidenceGap, amendment_evidence_gap
from .calculation_projection import ModeloCalculationSnapshot
from .filing_projection import ModeloFilingRecordSnapshot
from .filing_record_ownership import load_profile_filing_record
from .metadata_projection import ModeloWorkMetadataSnapshot
from .registry_discovery import registry_casillas_for_registry_scope
from .verification_repository_ports import VerificationRepositoryBundle, VerificationRepositoryBundleFactory
from .work_amend_correction import ModeloAmendmentCorrectionContextV1, filed_casilla_values, worded_amendment_context
from .work_form_service import modelo_form_snapshot

MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID = "modelo.work.amendment_context"


class ModeloWorkAmendmentContextRequest(CredentialFreeOperationRequest):
    """Name one exact stored filing in the currently admitted profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    filing_record_id: FilingRecordId
    #: The language to word the correction in; ``None`` reads the facts without words.
    output_language: OutputLanguage | None = None


class ModeloWorkAmendmentContextProjection(BaseModel):
    """Canonical filing, unit, and calculation facts for guided correction."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    record: ModeloFilingRecordSnapshot
    unit: ModeloWorkMetadataSnapshot
    calculation: ModeloCalculationSnapshot
    casilla_rows: tuple[ModeloCasillaRow, ...]
    permitted_amendment_kinds: tuple[FilingDeclarationKind, ...]
    m303_rectificativa_motive_applicable: bool
    #: The evidence the amendment would find missing for any correction of this filing, by the test the
    #: amendment applies; ``None`` when a correction can be prepared.
    amendment_evidence_gap: AmendmentEvidenceGap | None = None
    #: The correction worded in the requested language; ``None`` when no language was requested.
    correction: ModeloAmendmentCorrectionContextV1 | None = None

    @model_validator(mode="after")
    def _bound_result(self) -> Self:
        profile_id = str(self.profile_id)
        if _amendment_context_identity_differs(self, profile_id) or _amendment_context_coordinates_differ(self):
            raise ValueError("amendment context filing, work unit, and calculation do not match")
        row_ids = tuple(row.casilla_id for row in self.casilla_rows)
        if len(set(row_ids)) != len(row_ids):
            raise ValueError("amendment context has duplicate registry casillas")
        if not self.permitted_amendment_kinds or len(set(self.permitted_amendment_kinds)) != len(
            self.permitted_amendment_kinds
        ):
            raise ValueError("amendment context has invalid permitted kinds")
        self._require_correction_matches(row_ids)
        return self

    def _require_correction_matches(self, row_ids: tuple[CasillaId, ...]) -> None:
        correction = self.correction
        if correction is not None and (
            correction.filed.filing_record_id != self.record.filing_record_id
            or tuple(option.kind for option in correction.kinds) != self.permitted_amendment_kinds
            or not {row.casilla_id for row in correction.rows} <= set(row_ids)
            or (None if correction.evidence_missing is None else correction.evidence_missing.gap)
            != self.amendment_evidence_gap
        ):
            raise ValueError("amendment context wording does not match its facts")


def _amendment_context_identity_differs(projection: ModeloWorkAmendmentContextProjection, profile_id: str) -> bool:
    """Compare profile, work-unit and revision identities in their original order."""
    return (
        projection.record.bucket_id != profile_id
        or projection.unit.bucket_id != profile_id
        or projection.calculation.bucket_id != profile_id
        or projection.record.work_unit_id != projection.unit.work_unit_id
        or projection.calculation.work_unit_id != projection.unit.work_unit_id
        or projection.record.calculation_revision_id != projection.calculation.calculation_revision_id
    )


def _amendment_context_coordinates_differ(projection: ModeloWorkAmendmentContextProjection) -> bool:
    """Compare modelo, year and period after the stored identities agree."""
    return (
        projection.record.modelo != projection.unit.modelo
        or projection.calculation.modelo != projection.unit.modelo
        or projection.record.filing_year != projection.unit.filing_year
        or projection.calculation.filing_year != projection.unit.filing_year
        or projection.record.period != projection.unit.period
        or projection.calculation.period != projection.unit.period
    )


def _filing_unit(
    payload: ModeloWorkAmendmentContextRequest,
    bundle: VerificationRepositoryBundle,
    *,
    operation: PinnedAuthorityOperation,
) -> tuple[ModeloRecord, WorkUnit]:
    if bundle.calculation.bucket_id != str(payload.profile_id):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return load_profile_filing_record(
        bundle, profile_id=payload.profile_id, filing_record_id=payload.filing_record_id, operation=operation
    )


def _saved_revision(
    record: ModeloRecord, unit: WorkUnit, bundle: VerificationRepositoryBundle, context: OperationExecutorContext
) -> CalculationRevision:
    """The calculation revision the filing record kept, refused unless it belongs to the unit's own scope."""
    revision = bundle.calculation.load(operation=context.authority_operation).get(record.calculation_revision_id)
    if revision is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if revision.work_unit_id != unit.work_unit_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    saved_scope = revision.registry_snapshot_ref
    if (
        saved_scope.modelo != str(unit.modelo)
        or saved_scope.modelo_year != unit.filing_year
        or saved_scope.period != unit.period.registry_token
        or saved_scope.revision_id != unit.revision_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    return revision


def _rectificativa_motive_applicable(
    revision: CalculationRevision, unit: WorkUnit, context: OperationExecutorContext
) -> bool:
    evidence = revision.filing_instance_evidence
    if evidence is None or str(unit.modelo) != form_for_role("iva.periodic", authority=context.authority_operation):
        return False
    regimen = evidence.m303.regimen_simplificado.regimen_snapshot
    return m303_rectificativa_motive_is_applicable(
        registry_revision_id=regimen.registry_revision_id,
        record_design=regimen.record_design,
        operation=context.authority_operation,
    )


def _permitted_kinds(unit: WorkUnit, context: OperationExecutorContext) -> tuple[FilingDeclarationKind, ...]:
    with validating_governed_facts(context.authority_operation):
        permitted_values = permitted_amendment_kind_values_for_period(str(unit.modelo), unit.period)
    permitted_kinds = tuple(kind for kind in AMENDMENT_DECLARATION_KINDS if kind.value in permitted_values)
    if frozenset(kind.value for kind in permitted_kinds) != permitted_values:
        raise ValueError("amendment context contains an unknown permitted kind")
    return permitted_kinds


def _capture(
    payload: ModeloWorkAmendmentContextRequest,
    bundle: VerificationRepositoryBundle,
    context: OperationExecutorContext,
) -> ModeloWorkAmendmentContextProjection:
    record, unit = _filing_unit(payload, bundle, operation=context.authority_operation)
    revision = _saved_revision(record, unit, bundle, context)
    saved_scope = revision.registry_snapshot_ref
    snapshot = modelo_form_snapshot(
        context.authority_operation, unit.modelo, unit.filing_year, unit.period, saved_scope.revision_id
    )
    motive_applicable = _rectificativa_motive_applicable(revision, unit, context)
    evidence_gap = amendment_evidence_gap(
        bundle.filing.load(operation=context.authority_operation),
        record,
        revision,
        authority=context.authority_operation,
    )
    permitted_kinds = _permitted_kinds(unit, context)
    calculation = ModeloCalculationSnapshot.from_revision(
        revision, work_unit=unit, operation=context.authority_operation
    )
    casilla_rows = registry_casillas_for_registry_scope(
        str(unit.modelo),
        filing_year=unit.filing_year,
        period=unit.period.registry_token,
        operation=context.authority_operation,
    ).rows
    language = payload.output_language
    return ModeloWorkAmendmentContextProjection(
        profile_id=payload.profile_id,
        record=ModeloFilingRecordSnapshot.from_record(record),
        unit=ModeloWorkMetadataSnapshot.from_work_unit(unit),
        calculation=calculation,
        casilla_rows=casilla_rows,
        permitted_amendment_kinds=permitted_kinds,
        m303_rectificativa_motive_applicable=motive_applicable,
        amendment_evidence_gap=evidence_gap,
        correction=(
            None
            if language is None
            else worded_amendment_context(
                record=record,
                unit=unit,
                snapshot=snapshot,
                casilla_rows=casilla_rows,
                filed_values=filed_casilla_values(calculation),
                permitted_kinds=permitted_kinds,
                motive_applicable=motive_applicable,
                language=language,
                evidence_gap=evidence_gap,
            )
        ),
    )


class ModeloWorkAmendmentContextExecutor:
    """Capture persisted amendment operands inside immutable worker custody."""

    def __init__(self, factory: VerificationRepositoryBundleFactory) -> None:
        self._factory = factory

    async def execute(
        self, request: OperationRequest[ModeloWorkAmendmentContextRequest], context: OperationExecutorContext
    ) -> str:
        payload = request.payload
        if (
            request.definition_id != MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID
            or request.subject_ref != profile_operation_subject(str(payload.profile_id))
            or context.identity.subject_ref != request.subject_ref
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        await context.events.phase(MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID)

        return await capture_read_result(
            context,
            partial(
                _capture,
                payload,
                self._factory(str(payload.profile_id), operation=context.authority_operation),
                context,
            ),
            task_name="modelo-amendment-context-read",
        )


def build_modelo_work_amendment_context_definition(factory: VerificationRepositoryBundleFactory) -> OperationDefinition:
    """Declare one credential-free read with an encrypted public result."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID,
        request_type=ModeloWorkAmendmentContextRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloWorkAmendmentContextProjection,
        executor_type=ModeloWorkAmendmentContextExecutor,
        build=lambda: ModeloWorkAmendmentContextExecutor(factory),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def build_modelo_work_amendment_context_registration(
    definition: OperationDefinition, factory: VerificationRepositoryBundleFactory
) -> OperationPublicDefinitionRegistrationV1:
    """Resolve period from the stored filing; retain admitted scope for history."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        payload = require_access_request_profile_payload(
            request,
            definition_id=MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID,
            payload_type=ModeloWorkAmendmentContextRequest,
            access_profile_id=context.profile_id,
        )
        return bind_replayed_or_fresh_single_period_access(
            context,
            LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
            definition_id=request.definition_id,
            fresh_period=lambda operation: (
                _filing_unit(payload, factory(str(payload.profile_id), operation=operation), operation=operation)[
                    1
                ].period
            ),
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloWorkAmendmentContextProjection,
        access_resolver=resolve,
    )


__all__ = [
    "MODELO_WORK_AMENDMENT_CONTEXT_OPERATION_DEFINITION_ID",
    "ModeloWorkAmendmentContextProjection",
    "ModeloWorkAmendmentContextRequest",
    "build_modelo_work_amendment_context_definition",
    "build_modelo_work_amendment_context_registration",
]
