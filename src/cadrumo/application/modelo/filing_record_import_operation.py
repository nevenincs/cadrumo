"""Registered exact-profile import of external modelo filing evidence."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    DisclosureCategory,
    DisclosurePermission,
    OperationAccessPolicy,
)

from ...core.async_cleanup import await_cancellation_complete
from ...core.bucket_pointer import require_active_bucket_id
from ...core.hashing import canonical_json_bytes
from ...core.identity.hex_ids import WorkUnitId
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...core.time.clock import now
from ...domain.modelos.work_unit import WorkUnit
from ..ledger.read_access import resolve_ledger_read_access
from ..operations.access_resolution import (
    ADMISSION_REPLAY_ACTIONS,
    OperationAccessContext,
    ResolvedOperationAccess,
    require_single_period_admission,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_terminal_receipt_match
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
)
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .calculation_action_ports import CalculationActionPorts, CalculationActionPortsFactory
from .external_import_actions import (
    ExternalFilingImportResult,
    import_external_filing_evidence,
)
from .filed_record_source import (
    FiledRecordSource,
    head_filing_instance_evidence,
    import_filing_instance_evidence,
    read_filed_record_source,
)
from .filing_chain_reconciliation import (
    FilingReconciliationOutcome,
)
from .filing_record_import_contracts import (
    MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
    ModeloFilingRecordImportOperationReport,
    ModeloFilingRecordImportProjection,
    ModeloFilingRecordImportReconciliationProjection,
    ModeloFilingRecordImportRequest,
)
from .filing_record_import_justificante import HeldJustificanteCustodyFactory
from .filing_record_list_contracts import ModeloFilingRecordListEntryProjection
from .work_address_errors import ModeloWorkRegistryYearMismatchError
from .work_addressing import law_selected_revision_for_work_target
from .work_lifecycle import ActiveWorkUnitUse, require_active_work_unit

if TYPE_CHECKING:
    from ...domain.attachments.protocols import AttachmentStoreProtocol
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.modelos.calculation_revision_m303_handoff import FilingInstanceEvidence


# Leave envelope and operation metadata headroom inside the local runtime frame.
_MAX_RESULT_DOCUMENT_BYTES = 48 * 1024


_PHASES = (
    "modelo-filing-record-import.prepare",
    "modelo-filing-record-import.commit",
    "modelo-filing-record-import.result",
)


def project_filing_record_import(
    result: BaseModel,
    receipt: OperationTerminalReceipt,
    /,
) -> BaseModel:
    """Release the allowlisted result only when the terminal effect agrees."""
    report = ModeloFilingRecordImportOperationReport.model_validate(result, strict=True)
    projection = report.projection
    expected_effect = OperationEffect.UPDATED if report.local_write_performed else OperationEffect.NONE
    require_terminal_receipt_match(
        receipt,
        definition_id=MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(projection.profile_id)),
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=expected_effect,
        message="filing import projection contradicts its terminal receipt",
    )
    return projection


def selected_work_unit(ports: CalculationActionPorts, payload: ModeloFilingRecordImportRequest) -> WorkUnit:
    """Load the exact selected work unit from the worker's profile repositories."""
    profile_id = str(payload.profile_id)
    repository = ports.work_unit_repository
    if repository.bucket_id != profile_id or ports.work_lifecycle_ports.work_unit_repository.bucket_id != profile_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    work_units = repository.load()
    work_unit = work_units.get(payload.work_unit_id)
    if work_unit is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    if work_unit.bucket_id != profile_id or work_unit.work_unit_id != payload.work_unit_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    # A discarded unit is the caller's own record, so its declared lifecycle
    # verdict says why the import stops; an access denial would misstate it.
    return require_active_work_unit(
        work_units, work_unit_id=payload.work_unit_id, repository_bucket_id=profile_id, use=ActiveWorkUnitUse.IMPORT
    )


def _declared_tax_id(ports: CalculationActionPorts, *, profile_id: str) -> str:
    """Read the declared NIF from this worker's exact profile capability."""
    values = ports.profile_read_ports.path_values.load_path_values(bucket_id=profile_id) or {}
    value = values.get("identity.tax_id")
    return value.strip() if isinstance(value, str) else ""


def require_law_current_source_work_unit(
    work_unit: WorkUnit,
    *,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse source import unless its exact work unit remains law-current."""
    try:
        selected_revision_id = law_selected_revision_for_work_target(
            modelo=str(work_unit.modelo),
            filing_year=work_unit.filing_year,
            period=work_unit.period,
            requested_revision_id=work_unit.revision_id,
            stored_revision_id=work_unit.revision_id,
            operation=operation,
        )
    except ModeloWorkRegistryYearMismatchError as exc:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED) from exc
    if selected_revision_id != work_unit.revision_id:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)


def _record_projection(
    imported: ExternalFilingImportResult,
    *,
    profile_id: UUID,
    expected_work_unit_id: WorkUnitId | None,
    request: ModeloFilingRecordImportRequest,
) -> ModeloFilingRecordImportProjection:
    """Copy the writer receipt while correlating the result to the submitted intent."""
    record = imported.filing_record
    reconciliation = imported.reconciliation
    if (
        record.bucket_id != str(profile_id)
        or record.external_evidence is None
        or record.external_evidence.kind is not request.evidence_kind
        or record.external_evidence.reference_id != request.evidence_reference_id
        or (expected_work_unit_id is not None and record.work_unit_id != expected_work_unit_id)
        or reconciliation.bucket_id != str(profile_id)
        or reconciliation.filing_record_id != record.filing_record_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return ModeloFilingRecordImportProjection(
        profile_id=profile_id,
        record=ModeloFilingRecordListEntryProjection.from_record(record),
        reconciliation=ModeloFilingRecordImportReconciliationProjection.from_result(reconciliation),
    )


@dataclass(frozen=True, slots=True)
class _PreparedFilingImport:
    """What an import read before it writes: the profile's ports, the filed figures and the filing facts."""

    ports: CalculationActionPorts
    expected_tax_id: str
    source: FiledRecordSource
    filing_instance_evidence: FilingInstanceEvidence | None


class ModeloFilingRecordImportExecutor:
    """Run the existing external-import writer inside exact-profile custody."""

    def __init__(
        self,
        ports_factory: CalculationActionPortsFactory,
        *,
        justificante_custody_factory: HeldJustificanteCustodyFactory,
        attachment_store_factory: Callable[[str], AttachmentStoreProtocol],
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the per-profile capabilities, receipt custody, attestation store and the caller reader."""
        self._ports_factory = ports_factory
        self._justificante_custody_factory = justificante_custody_factory
        self._attachment_store_factory = attachment_store_factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self,
        request: OperationRequest[ModeloFilingRecordImportRequest],
        context: OperationExecutorContext,
    ) -> str:
        """Import one filing while guarding every possible domain write."""
        payload = request.payload
        profile_id = str(payload.profile_id)
        if request.definition_id != MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)

        await context.events.phase(_PHASES[0])
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=payload.actor)

        def prepare_import() -> _PreparedFilingImport:
            # The brought file is read and every refusal it can raise is raised
            # here, before the irreversible section: a file that cannot be read
            # leaves nothing to settle.
            if require_active_bucket_id() != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            ports = self._ports_factory(bucket_id=profile_id, operation=context.authority_operation)
            if (
                ports.operation is not context.authority_operation
                or ports.filing_repository.bucket_id != profile_id
                or ports.calculation_repository.bucket_id != profile_id
            ):
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            work_unit = selected_work_unit(ports, payload)
            expected_tax_id = _declared_tax_id(ports, profile_id=profile_id)
            if payload.source_path is not None:
                require_law_current_source_work_unit(work_unit, operation=context.authority_operation)
                source = read_filed_record_source(
                    Path(payload.source_path),
                    work_unit=work_unit,
                    evidence_kind=payload.evidence_kind,
                    evidence_reference_id=payload.evidence_reference_id,
                    tax_id=expected_tax_id,
                    operation=context.authority_operation,
                )
            else:
                source = FiledRecordSource(
                    casilla_values={key: Decimal(lexical) for key, lexical in payload.casilla_values},
                    source_lexicals=None,
                    headers=(),
                )
            return _PreparedFilingImport(
                ports=ports,
                expected_tax_id=expected_tax_id,
                source=source,
                filing_instance_evidence=import_filing_instance_evidence(
                    work_unit,
                    headers=source.headers,
                    supplied=payload.ordinary_m303_filing_evidence,
                    replayed=head_filing_instance_evidence(
                        work_unit,
                        calculation_repository=ports.calculation_repository,
                        operation=context.authority_operation,
                    ),
                    attachment_store_factory=self._attachment_store_factory,
                    operation=context.authority_operation,
                ),
            )

        prepared = await await_cancellation_complete(
            asyncio.to_thread(prepare_import),
            task_name="modelo-filing-record-import-source-read",
        )

        def import_record() -> tuple[ModeloFilingRecordImportProjection, bool]:
            if require_active_bucket_id() != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            ports = prepared.ports
            source = prepared.source
            # The receipt is kept before the record that names it, which the
            # import binds only to a receipt already in custody.
            receipt_written = source.justificante is not None and self._justificante_custody_factory(
                profile_id, context.authority_operation
            ).keep(source.justificante)
            imported = import_external_filing_evidence(
                work_unit_id=payload.work_unit_id,
                casilla_values=source.casilla_values,
                source_lexical_values_by_casilla_id=source.source_lexicals,
                source_headers=source.headers,
                filing_instance_evidence=prepared.filing_instance_evidence,
                evidence_kind=payload.evidence_kind,
                evidence_reference_id=payload.evidence_reference_id,
                declared_kind=payload.declared_kind,
                actor=actor,
                expected_tax_id=prepared.expected_tax_id,
                work_unit_repository=ports.work_unit_repository,
                calculation_repository=ports.calculation_repository,
                filing_repository=ports.filing_repository,
                bucket_event_repository=ports.bucket_event_repository,
                justificante_repository=None,
                observation_repository=ports.observation_repository,
                operation=context.authority_operation,
            )

            projection = _record_projection(
                imported,
                profile_id=payload.profile_id,
                expected_work_unit_id=payload.work_unit_id,
                request=payload,
            )
            recorded = imported.reconciliation.outcome is not FilingReconciliationOutcome.ALREADY_RECORDED
            return projection, recorded or receipt_written

        await context.events.phase(_PHASES[1])
        async with context.cancellation.irreversible_section():
            await context.events.effect(OperationEffect.UNKNOWN)
            projection, local_write_performed = await await_cancellation_complete(
                asyncio.to_thread(import_record),
                task_name="modelo-filing-record-import",
            )
            effect = OperationEffect.UPDATED if local_write_performed else OperationEffect.NONE
            await context.events.effect(effect)
            report = ModeloFilingRecordImportOperationReport(
                projection=projection,
                local_write_performed=local_write_performed,
            )
            if len(canonical_json_bytes(projection.model_dump(mode="json"))) > _MAX_RESULT_DOCUMENT_BYTES:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            await context.events.phase(_PHASES[2])
            return await context.operands.put(report, written_at=now())


def build_modelo_filing_record_import_definition(
    ports_factory: CalculationActionPortsFactory,
    *,
    justificante_custody_factory: HeldJustificanteCustodyFactory,
    attachment_store_factory: Callable[[str], AttachmentStoreProtocol],
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare an interrupt-on-restart import with confidential request custody."""
    return OperationDefinition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_FILING_RECORD_IMPORT_OPERATION_DEFINITION_ID,
        request_type=ModeloFilingRecordImportRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloFilingRecordImportOperationReport,
        executor_factory=OperationExecutorFactory(
            request_type=ModeloFilingRecordImportRequest,
            executor_type=ModeloFilingRecordImportExecutor,
            build=lambda: ModeloFilingRecordImportExecutor(
                ports_factory,
                justificante_custody_factory=justificante_custody_factory,
                attachment_store_factory=attachment_store_factory,
                execution_caller_reader=execution_caller_reader,
            ),
        ),
        phase_codes=_PHASES,
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        # A refusal's registered message, context and verdict reach every frontend.
        public_error_detail=True,
    )


def _resolve_import_period(
    payload: ModeloFilingRecordImportRequest,
    context: OperationAccessContext,
    ports_factory: CalculationActionPortsFactory,
) -> Period:
    """Resolve exact filing period from the selected unit in worker custody."""
    if context.authority_operation is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    profile_id = str(payload.profile_id)
    ports = ports_factory(bucket_id=profile_id, operation=context.authority_operation)
    repository = ports.work_unit_repository
    if repository.bucket_id != profile_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    unit = repository.load().get(payload.work_unit_id)
    if unit is None or unit.bucket_id != profile_id or unit.work_unit_id != payload.work_unit_id:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    return unit.period


def build_modelo_filing_record_import_registration(
    definition: OperationDefinition,
    ports_factory: CalculationActionPortsFactory,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the CLI-compatible result and exact filing-period COMMIT policy."""

    def resolve(
        request: OperationRequest[BaseModel],
        context: OperationAccessContext,
        /,
    ) -> ResolvedOperationAccess:
        payload = require_access_request_profile_payload(
            request,
            definition_id=definition.definition_id,
            payload_type=ModeloFilingRecordImportRequest,
            access_profile_id=context.profile_id,
        )

        admitted = context.admitted_request
        if admitted is not None and context.action in ADMISSION_REPLAY_ACTIONS:
            periods = require_single_period_admission(
                admitted, profile_id=context.profile_id, definition_id=request.definition_id
            )
        else:
            period = _resolve_import_period(payload, context, ports_factory)
            periods = frozenset({period})

        resolved = resolve_ledger_read_access(
            request,
            context,
            profile_id=payload.profile_id,
            periods=periods,
        )
        disclosures = resolved.policy.disclosures
        policy = OperationAccessPolicy.model_validate(
            {**dict(resolved.policy), "actions": resolved.policy.actions | {AccessAction.COMMIT}}
        )
        if context.action is AccessAction.RESULT:
            schema = context.contract.result_schema
            if schema is None:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
            disclosures = frozenset(
                (
                    DisclosurePermission(
                        destination_id=context.destination_id,
                        projection_id=schema.schema_id,
                        category=DisclosureCategory.TAX_VALUES,
                    ),
                )
            )
            policy = policy.model_copy(update={"disclosures": disclosures})
        return ResolvedOperationAccess(request=resolved.request, policy=policy)

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloFilingRecordImportProjection,
        result_projector=project_filing_record_import,
        access_resolver=resolve,
    )
