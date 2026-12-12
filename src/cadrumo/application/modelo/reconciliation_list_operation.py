"""Registered whole-profile reads of persisted modelo reconciliation history."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, field_validator, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.projection_pages import PROJECTION_RESULT_MAX_BYTES

from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.hashing import canonical_json_bytes, sha256_hex
from ...core.identity.bucket import BucketId
from ...core.identity.digest import ContentDigest
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.time.utc import validate_utc_aware
from ...domain.buckets.event import BucketEventId
from ...domain.modelos.filing_text import ModeloActorLabel
from ..operations.access_resolution import (
    LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_period_independent_access,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.page_contract import PageRequest, PageResult, page_position
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.row_id_pages import row_id_page
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from .reconciliation_records import (
    ModeloReconciliationAdvisory,
    ModeloReconciliationDiff,
    ModeloReconciliationHistoryEntry,
    ModeloReconciliationVerdict,
    count_modelo_reconciliations,
    page_modelo_reconciliations,
)
from .verification_report_public_facts import ModeloVerificationRegistrySnapshotProjection

MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID = "modelo.reconcile.list"
MAX_MODELO_RECONCILIATION_SOURCE_PATH_LENGTH = 4_096

_BoundedSourcePath = Annotated[str, Field(max_length=MAX_MODELO_RECONCILIATION_SOURCE_PATH_LENGTH)]


class ModeloReconciliationListRequest(CredentialFreeOperationRequest, PageRequest):
    """Select one page of one profile's reconciliation history, or of one work unit's."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    work_unit_id: WorkUnitId | None = None


class ModeloReconciliationAdvisoryProjection(BaseModel):
    """Immutable schema-safe copy of a stored advisory's complete context."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    code: str
    message: str
    context: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_advisory(cls, advisory: ModeloReconciliationAdvisory) -> ModeloReconciliationAdvisoryProjection:
        """Copy context pairs without interpreting or dropping them."""
        return cls(code=advisory.code, message=advisory.message, context=tuple(sorted(advisory.context.items())))


class ModeloReconciliationListEntryProjection(BaseModel):
    """Saved history and grounded differences without re-reading external evidence."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    event_id: BucketEventId
    bucket_id: BucketId
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId | None = None
    source_kind: ModeloReconciliationEvidenceKind
    registry_snapshot_ref: ModeloVerificationRegistrySnapshotProjection | None = None
    source_path: _BoundedSourcePath
    source_pdf_sha256: ContentDigest | None = None
    verdict: ModeloReconciliationVerdict
    diff_count: NonNegativeInt
    advisory_count: NonNegativeInt = 0
    diffs: tuple[ModeloReconciliationDiff, ...] = ()
    advisories: tuple[ModeloReconciliationAdvisoryProjection, ...] = ()
    actor: ModeloActorLabel
    reconciled_at: datetime

    @field_validator("reconciled_at")
    @classmethod
    @pydantic_validation_boundary
    def _reconciled_at_is_utc(cls, value: datetime) -> datetime:
        return validate_utc_aware(value)

    @classmethod
    def from_history_entry(cls, entry: ModeloReconciliationHistoryEntry) -> ModeloReconciliationListEntryProjection:
        """Copy only fields admitted by the CLI history result contract."""
        return cls(
            event_id=entry.event_id,
            bucket_id=entry.bucket_id,
            work_unit_id=entry.work_unit_id,
            calculation_revision_id=entry.calculation_revision_id,
            registry_snapshot_ref=(
                ModeloVerificationRegistrySnapshotProjection.from_snapshot(entry.registry_snapshot_ref)
                if entry.registry_snapshot_ref
                else None
            ),
            source_kind=entry.source_kind,
            source_path=entry.source_path,
            source_pdf_sha256=entry.source_pdf_sha256,
            verdict=entry.verdict,
            diff_count=entry.diff_count,
            advisory_count=entry.advisory_count,
            diffs=entry.diffs,
            advisories=tuple(ModeloReconciliationAdvisoryProjection.from_advisory(row) for row in entry.advisories),
            actor=entry.actor,
            reconciled_at=entry.reconciled_at,
        )


class ModeloReconciliationHistoryProjection(BaseModel):
    """A complete, selected reconciliation history in canonical order, as an export renders it."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    work_unit_id: WorkUnitId | None = None
    reconciliation_count: NonNegativeInt
    reconciliations: tuple[ModeloReconciliationListEntryProjection, ...]

    @model_validator(mode="after")
    def _bound_history(self) -> Self:
        """Reject cross-profile, out-of-scope, duplicate, or reordered rows."""
        if self.reconciliation_count != len(self.reconciliations):
            raise ValueError("reconciliation history count does not match its rows")
        if any(row.bucket_id != str(self.profile_id) for row in self.reconciliations):
            raise ValueError("reconciliation history contains another profile")
        if self.work_unit_id is not None and any(row.work_unit_id != self.work_unit_id for row in self.reconciliations):
            raise ValueError("reconciliation history exceeds its requested work unit")
        if len({row.event_id for row in self.reconciliations}) != len(self.reconciliations):
            raise ValueError("reconciliation history repeats an event")
        expected = tuple(sorted(self.reconciliations, key=lambda row: (row.reconciled_at, row.event_id)))
        if self.reconciliations != expected:
            raise ValueError("reconciliation history is not in canonical order")
        return self


class ModeloReconciliationListProjection(PageResult[ModeloReconciliationListEntryProjection]):
    """One page of an exact profile's reconciliation history, newest recorded first.

    ``total`` counts every reconciliation of the profile, or of the requested
    work unit, from the count the store keeps as they are recorded.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    work_unit_id: WorkUnitId | None = None
    total: NonNegativeInt

    @model_validator(mode="after")
    def _bound_history(self) -> Self:
        """Reject cross-profile, out-of-scope or duplicate rows."""
        _require_reconciliation_list_filter(self)
        if len({row.event_id for row in self.items}) != len(self.items):
            raise ValueError("reconciliation history repeats an event")
        return self


def _require_reconciliation_list_filter(projection: ModeloReconciliationListProjection) -> None:
    """Validate profile and optional work-unit scope before identity."""
    if any(row.bucket_id != str(projection.profile_id) for row in projection.items):
        raise ValueError("reconciliation history contains another profile")
    if projection.work_unit_id is not None and any(
        row.work_unit_id != projection.work_unit_id for row in projection.items
    ):
        raise ValueError("reconciliation history exceeds its requested work unit")


def _list_page_operation(request: ModeloReconciliationListRequest) -> str:
    """The name a cursor is bound to: the operation and its work unit, so a cursor serves only its own listing."""
    scope = sha256_hex(canonical_json_bytes([request.work_unit_id]))
    return f"{MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID}:{scope}"


class ModeloReconciliationListExecutor:
    """Read canonical reconciliation records and retain their bounded projection."""

    async def execute(
        self,
        request: OperationRequest[ModeloReconciliationListRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Capture the active profile's history without mutating it."""
        payload = request.payload
        profile_id = str(payload.profile_id)
        if request.definition_id != MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID)
        position = page_position(payload, operation=_list_page_operation(payload), profile_id=payload.profile_id)

        def read() -> ModeloReconciliationListProjection:
            entries, next_cursor = row_id_page(
                lambda before, limit: page_modelo_reconciliations(
                    bucket_id=profile_id, work_unit_id=payload.work_unit_id, before_route_id=before, limit=limit
                ),
                position=position,
            )
            if any(len(entry.source_path) > MAX_MODELO_RECONCILIATION_SOURCE_PATH_LENGTH for entry in entries):
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            projection = ModeloReconciliationListProjection(
                profile_id=payload.profile_id,
                work_unit_id=payload.work_unit_id,
                items=tuple(ModeloReconciliationListEntryProjection.from_history_entry(entry) for entry in entries),
                next_cursor=next_cursor,
                total=count_modelo_reconciliations(bucket_id=profile_id, work_unit_id=payload.work_unit_id),
            )
            if len(canonical_json_bytes(projection.model_dump(mode="json"))) > PROJECTION_RESULT_MAX_BYTES:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            return projection

        return await capture_read_result(context, read, task_name="modelo-reconciliation-list")


def build_modelo_reconciliation_list_definition() -> OperationDefinition:
    """Declare a credential-free, recorded, nonmutating history read."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID,
        request_type=ModeloReconciliationListRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloReconciliationListProjection,
        executor_type=ModeloReconciliationListExecutor,
        build=ModeloReconciliationListExecutor,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def build_modelo_reconciliation_list_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Require unrestricted all-period consent for reconciliation history."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        require_access_request_profile_payload(
            request,
            definition_id=definition.definition_id,
            payload_type=ModeloReconciliationListRequest,
            access_profile_id=context.profile_id,
        )
        return bind_replayed_period_independent_access(
            context, LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS, definition_id=request.definition_id
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloReconciliationListProjection,
        access_resolver=resolve,
    )


__all__ = [
    "MAX_MODELO_RECONCILIATION_SOURCE_PATH_LENGTH",
    "MODELO_RECONCILIATION_LIST_OPERATION_DEFINITION_ID",
    "ModeloReconciliationHistoryProjection",
    "ModeloReconciliationListEntryProjection",
    "ModeloReconciliationListExecutor",
    "ModeloReconciliationListProjection",
    "ModeloReconciliationListRequest",
    "build_modelo_reconciliation_list_definition",
    "build_modelo_reconciliation_list_registration",
]
