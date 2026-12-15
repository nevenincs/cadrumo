"""Resolve revision mutations against the execution profile's persisted scope.

Core types: :class:`~cadrumo.domain.modelos.filing_record.ModeloRecord`.
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.modelos.filing_record import ModeloRecord
from ...domain.modelos.work_unit import WorkUnit
from ..operations.access_port import OperationAccessResolver
from ..operations.access_resolution import (
    COMMITTING_LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_replayed_or_fresh_single_period_access,
)
from ..operations.models import OperationRequest
from ..user_profile.access_errors import ProfileAccessRefusedError
from .credit_resolution_contracts import (
    MODELO_CREDIT_RESOLUTION_ACCEPT_OPERATION_DEFINITION_ID,
    MODELO_CREDIT_RESOLUTION_LIST_OPERATION_DEFINITION_ID,
    MODELO_CREDIT_RESOLUTION_REVOKE_OPERATION_DEFINITION_ID,
    CreditResolutionRequest,
)
from .export_archive_operation import (
    MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID,
    ModeloExportArchiveBuildRequest,
)
from .operation_shared import (
    MODELO_EXPORT_OPERATION_DEFINITION_ID,
    MODELO_WORK_AMEND_OPERATION_DEFINITION_ID,
    MODELO_WORK_FILE_OPERATION_DEFINITION_ID,
    MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
)
from .revision_snapshot_operation import (
    MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID,
    ModeloWorkRevisionSnapshotRequest,
)
from .verification_repository_ports import VerificationRepositoryBundle, VerificationRepositoryBundleFactory
from .work_amend_contracts import ModeloWorkAmendRequest
from .work_export_contracts import ModeloExportRequest
from .work_filing_contracts import ModeloWorkFileRequest
from .work_verification_contracts import ModeloWorkVerifyRequest

_CREDIT_RESOLUTION_DEFINITION_IDS: Final = frozenset(
    {
        MODELO_CREDIT_RESOLUTION_ACCEPT_OPERATION_DEFINITION_ID,
        MODELO_CREDIT_RESOLUTION_REVOKE_OPERATION_DEFINITION_ID,
        MODELO_CREDIT_RESOLUTION_LIST_OPERATION_DEFINITION_ID,
    }
)
_READ_ONLY_DEFINITION_IDS: Final = frozenset(
    {MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID, MODELO_CREDIT_RESOLUTION_LIST_OPERATION_DEFINITION_ID}
)
"""The revision operations that read and never commit, so they hold the read-only admission."""


def compose_modelo_revision_access(factory: VerificationRepositoryBundleFactory) -> OperationAccessResolver:
    """Bind exact revision and work-unit reads without inferring scope from IDs."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        filing_id, revision_id = _revision_target(request, context)
        return bind_replayed_or_fresh_single_period_access(
            context,
            LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS
            if request.definition_id in _READ_ONLY_DEFINITION_IDS
            else COMMITTING_LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
            definition_id=request.definition_id,
            fresh_period=lambda operation: _persisted_revision_period(
                factory, request, context, filing_id, revision_id, operation=operation
            ),
        )

    return resolve


def _revision_target(
    request: OperationRequest[BaseModel], context: OperationAccessContext
) -> tuple[str | None, str | None]:
    target = _verify_revision_target(request)
    if target is not None:
        return target
    target = _file_revision_target(request)
    if target is not None:
        return target
    target = _amend_revision_target(request)
    if target is not None:
        return target
    target = _export_revision_target(request)
    if target is not None:
        return target
    target = _export_archive_revision_target(request, context)
    if target is not None:
        return target
    target = _revision_snapshot_target(request, context)
    if target is not None:
        return target
    target = _credit_resolution_target(request, context)
    if target is not None:
        return target
    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


def _verify_revision_target(request: OperationRequest[BaseModel]) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID and isinstance(
        payload, ModeloWorkVerifyRequest
    ):
        return None, payload.calculation_revision_id
    return None


def _file_revision_target(request: OperationRequest[BaseModel]) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_WORK_FILE_OPERATION_DEFINITION_ID and isinstance(payload, ModeloWorkFileRequest):
        return None, payload.approval.calculation_revision_id
    return None


def _amend_revision_target(request: OperationRequest[BaseModel]) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_WORK_AMEND_OPERATION_DEFINITION_ID and isinstance(
        payload, ModeloWorkAmendRequest
    ):
        return payload.baseline.from_filing_record_id, None
    return None


def _export_revision_target(request: OperationRequest[BaseModel]) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_EXPORT_OPERATION_DEFINITION_ID and isinstance(payload, ModeloExportRequest):
        return None, payload.calculation_revision_id
    return None


def _export_archive_revision_target(
    request: OperationRequest[BaseModel], context: OperationAccessContext
) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_EXPORT_ARCHIVE_BUILD_OPERATION_DEFINITION_ID and isinstance(
        payload, ModeloExportArchiveBuildRequest
    ):
        if payload.profile_id != context.profile_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return None, payload.calculation_revision_id
    return None


def _revision_snapshot_target(
    request: OperationRequest[BaseModel], context: OperationAccessContext
) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id == MODELO_WORK_REVISION_SNAPSHOT_OPERATION_DEFINITION_ID and isinstance(
        payload, ModeloWorkRevisionSnapshotRequest
    ):
        if payload.profile_id != context.profile_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return None, payload.calculation_revision_id
    return None


def _credit_resolution_target(
    request: OperationRequest[BaseModel], context: OperationAccessContext
) -> tuple[str | None, str | None] | None:
    payload = request.payload
    if request.definition_id in _CREDIT_RESOLUTION_DEFINITION_IDS and isinstance(payload, CreditResolutionRequest):
        if payload.profile_id != context.profile_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return None, payload.calculation_revision_id
    return None


def _persisted_revision_period(
    factory: VerificationRepositoryBundleFactory,
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    filing_id: str | None,
    revision_id: str | None,
    *,
    operation: PinnedAuthorityOperation,
) -> Period:
    repositories = _scoped_repositories(factory, context, operation=operation)
    filing = (
        _scoped_filing(repositories, str(context.profile_id), filing_id, operation=operation)
        if filing_id is not None
        else None
    )
    selected_revision_id = filing.calculation_revision_id if filing is not None else revision_id
    unit = _revision_work_unit(repositories, operation, request, context, selected_revision_id)
    if filing is not None:
        _require_filing_coordinates(filing, unit)
    return unit.period


def _scoped_repositories(
    factory: VerificationRepositoryBundleFactory,
    context: OperationAccessContext,
    *,
    operation: PinnedAuthorityOperation,
) -> VerificationRepositoryBundle:
    bucket_id = str(context.profile_id)
    repositories = factory(bucket_id, operation=operation)
    if repositories.calculation.bucket_id != bucket_id or repositories.work_unit.bucket_id != bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return repositories


def _scoped_filing(
    repositories: VerificationRepositoryBundle,
    bucket_id: str,
    filing_id: str,
    *,
    operation: PinnedAuthorityOperation,
) -> ModeloRecord:
    if repositories.filing.bucket_id != bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    filing = repositories.filing.load(operation=operation).get(filing_id)
    if filing is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if filing.bucket_id != bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return filing


def _revision_work_unit(
    repositories: VerificationRepositoryBundle,
    operation: PinnedAuthorityOperation,
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    revision_id: str | None,
) -> WorkUnit:
    if revision_id is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    revision = repositories.calculation.load(operation=operation).get(revision_id)
    if revision is None or request.subject_ref != revision.work_unit_id:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    unit = repositories.work_unit.load().get(revision.work_unit_id)
    if unit is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if unit.bucket_id != str(context.profile_id):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return unit


def _require_filing_coordinates(filing: ModeloRecord, unit: WorkUnit) -> None:
    if (
        filing.work_unit_id != unit.work_unit_id
        or filing.modelo != unit.modelo
        or filing.filing_year != unit.filing_year
        or filing.period != unit.period
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
