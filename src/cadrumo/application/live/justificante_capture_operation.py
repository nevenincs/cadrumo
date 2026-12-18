"""Recorded exact-profile capture of an AEAT justificante and its local evidence."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.aeat_csv import is_aeat_csv
from ...core.bucket_pointer import require_active_bucket_id
from ...core.filing_year import FilingYear
from ...core.identity.bucket import BucketId
from ...core.identity.hex_ids import FilingRecordId, SnapshotId
from ...core.identity.profile import canonical_profile_bucket_id
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.path_confinement import HostPathRefusal, opened_confined_file
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.justificante.errors import JustificanteParseError
from ..calculations.observations_repository import ObservationSourceKind
from ..ledger.read_access import resolve_ledger_request_commit_access
from ..modelo.reconciliation import ReconciliationEvidenceInvalidError
from ..modelo.reconciliation_import_operation import MAX_MODELO_RECONCILIATION_SOURCE_BYTES
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import (
    RECORDED_IDEMPOTENT_JOURNALED_PROCESS_UPDATE_CAPABILITIES,
    RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
)
from ..operations.models import (
    CredentialFreeOperationRequest,
    OperationRequest,
    OperationTerminalReceipt,
    require_succeeded_terminal_receipt,
)
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import OperationPublicDefinitionRegistrationV1, OperationReconciliationPolicy
from ..operations.secret_submission import OperationEphemeralSecretDeclaration
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from ..user_profile.profile_record_repository import ProfileRecordRepository
from ..user_profile.projections import record_to_values
from .errors import LiveApplicationInputError
from .filed_history_operation import FiledHistoryBrowserResourcesFactory, FiledHistoryProviderPreflight
from .justificante import (
    JustificanteCaptureOutcome,
    JustificanteCaptureSnapshotService,
    capture_justificante_snapshot_outcome,
    import_justificante_snapshot_outcome,
)
from .justificante_ports import (
    JustificanteAuthenticityVerifierPort,
    JustificanteLiveReadPort,
    JustificanteRegistrationPorts,
)
from .live_operation_execution import fenced_persistence_guard, own_provider_browser, publish_live_capture_report
from .live_operation_registration import build_live_operation_definition
from .session import LiveSessionWriteReceipt
from .snapshot_base import SnapshotLifecycleState

JUSTIFICANTE_CAPTURE_DEFINITION_ID = "live.justificante.capture"
JUSTIFICANTE_IMPORT_DEFINITION_ID = "live.justificante.import"
_EXPECTED_CSV_KIND = "live.justificante.csv"
_PUBLIC_CONFIG = ConfigDict(strict=True, frozen=True, extra="forbid", validate_default=True)
_PHASES = (
    "justificante-capture.preflight",
    "justificante-capture.acquire",
    "justificante-capture.persist",
    "justificante-capture.result",
)


class JustificanteCaptureRequest(CredentialFreeOperationRequest):
    """Capture the selected filing's AEAT receipt for one exact profile."""

    model_config = _PUBLIC_CONFIG
    profile_id: UUID
    modelo: str
    year: int
    period: str = Field(min_length=1, max_length=16)


class JustificanteImportRequest(JustificanteCaptureRequest):
    """Address a held receipt. Its expected code travels in the secret frame."""

    source_path: str = Field(min_length=1, max_length=4096)


class JustificanteImportPublicResultV1(BaseModel):
    """Safe receipt/evidence summary; the signed PDF stays in encrypted custody."""

    model_config = _PUBLIC_CONFIG
    bucket_id: BucketId
    snapshot_id: SnapshotId
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: str = Field(min_length=1, max_length=16)
    expediente_id: str | None = Field(default=None, min_length=1, max_length=128)
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_kind: ObservationSourceKind
    state: SnapshotLifecycleState
    captured_at: datetime
    justificante_metadata_registered: bool
    calendar_evidence_available: bool
    modelo_filing_record_required: bool
    filing_evidence_stamped: bool
    filing_record_id: FilingRecordId | None = None


class JustificanteCapturePublicResultV1(JustificanteImportPublicResultV1):
    """The live pull projection also carries the code received from AEAT."""

    csv: str = Field(min_length=1, max_length=128)


class JustificanteCaptureOperationReport(BaseModel):
    """Private result with the operation's actual local effect evidence."""

    model_config = _PUBLIC_CONFIG
    projection: JustificanteCapturePublicResultV1
    local_write_performed: bool


class JustificanteImportOperationReport(BaseModel):
    """Record the settled import without the receipt's verification code."""

    model_config = _PUBLIC_CONFIG
    projection: JustificanteImportPublicResultV1


@dataclass(frozen=True, slots=True)
class JustificanteCapturePorts:
    """Worker-bound local custody and remote receipt capabilities."""

    service: JustificanteCaptureSnapshotService
    read_port: JustificanteLiveReadPort
    registration_ports: JustificanteRegistrationPorts
    verifier: JustificanteAuthenticityVerifierPort


type JustificanteCaptureCompositionFactory = Callable[[str, PinnedAuthorityOperation], JustificanteCapturePorts]


_RECEIPT_CONTRADICTION = "justificante capture result contradicts its terminal receipt"


def _project_capture(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = JustificanteCaptureOperationReport.model_validate(result, strict=True)
    projection = report.projection
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=JUSTIFICANTE_CAPTURE_DEFINITION_ID,
        subject_ref=profile_operation_subject(projection.bucket_id),
        effect=OperationEffect.UPDATED if report.local_write_performed else OperationEffect.NONE,
        message=_RECEIPT_CONTRADICTION,
    )
    return projection


def _project_import(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    report = JustificanteImportOperationReport.model_validate(result, strict=True)
    require_succeeded_terminal_receipt(
        receipt,
        definition_id=JUSTIFICANTE_IMPORT_DEFINITION_ID,
        subject_ref=profile_operation_subject(report.projection.bucket_id),
        effect=OperationEffect.UPDATED,
        message=_RECEIPT_CONTRADICTION,
    )
    return report.projection


class JustificanteCaptureExecutor:
    """Own browser cleanup and fence each local receipt/evidence write."""

    def __init__(
        self,
        composition_factory: JustificanteCaptureCompositionFactory,
        browser_resources_factory: FiledHistoryBrowserResourcesFactory,
        provider_preflight: FiledHistoryProviderPreflight,
    ) -> None:
        self._composition_factory = composition_factory
        self._browser_resources_factory = browser_resources_factory
        self._provider_preflight = provider_preflight

    async def execute(
        self, request: OperationRequest[JustificanteCaptureRequest], context: OperationExecutorContext
    ) -> str:
        """Fetch and register one signed receipt with correlated local effects."""
        payload = request.payload
        is_import = isinstance(payload, JustificanteImportRequest)
        definition_id = JUSTIFICANTE_IMPORT_DEFINITION_ID if is_import else JUSTIFICANTE_CAPTURE_DEFINITION_ID
        bucket_id = canonical_profile_bucket_id(payload.profile_id)
        if (
            request.definition_id != definition_id
            or require_active_bucket_id() != bucket_id
            or request.subject_ref != profile_operation_subject(bucket_id)
            or context.identity.definition_id != request.definition_id
            or context.identity.subject_ref != request.subject_ref
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        period = Period.from_year_and_code(payload.year, payload.period)
        await context.events.phase(_PHASES[0])
        ports = self._composition_factory(bucket_id, context.authority_operation)
        if isinstance(payload, JustificanteImportRequest):
            outcome = await self._import_receipt(payload, context, ports, bucket_id=bucket_id, period=period)
        else:
            self._provider_preflight(payload.profile_id, context.authority_operation)
            browser_resources = await own_provider_browser(
                context, self._browser_resources_factory, acquire_phase=_PHASES[1]
            )
            with browser_resources.activate():
                session_receipt = LiveSessionWriteReceipt(context.events.effect)
                outcome = await capture_justificante_snapshot_outcome(
                    bucket_id=bucket_id,
                    modelo=payload.modelo,
                    year=payload.year,
                    period=period,
                    service=ports.service,
                    read_port=ports.read_port,
                    registration_ports=ports.registration_ports,
                    verifier=ports.verifier,
                    effect_guard=fenced_persistence_guard(context, persist_phase=_PHASES[2]),
                    on_session_write=session_receipt,
                    authority_operation=context.authority_operation,
                )
        snapshot = outcome.snapshot
        if (
            snapshot.bucket_id != bucket_id
            or snapshot.modelo != payload.modelo
            or snapshot.filing_year != payload.year
            or snapshot.period != period
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        projection = JustificanteImportPublicResultV1(
            bucket_id=snapshot.bucket_id,
            snapshot_id=snapshot.snapshot_id,
            modelo=snapshot.modelo,
            filing_year=snapshot.filing_year,
            period=snapshot.period.registry_token,
            expediente_id=snapshot.expediente_id,
            pdf_sha256=snapshot.pdf_sha256,
            source_kind=snapshot.source_kind,
            state=snapshot.state,
            captured_at=snapshot.captured_at,
            justificante_metadata_registered=outcome.justificante_metadata_registered,
            calendar_evidence_available=outcome.justificante_metadata_registered,
            modelo_filing_record_required=not outcome.filing_evidence_stamped,
            filing_evidence_stamped=outcome.filing_evidence_stamped,
            filing_record_id=outcome.filing_record_id,
        )
        report = (
            JustificanteImportOperationReport(projection=projection)
            if is_import
            else JustificanteCaptureOperationReport(
                projection=JustificanteCapturePublicResultV1(**projection.model_dump(), csv=snapshot.csv),
                local_write_performed=True,
            )
        )
        return await publish_live_capture_report(
            context, report, result_phase=_PHASES[3], effect=OperationEffect.UPDATED
        )

    async def _import_receipt(
        self,
        payload: JustificanteImportRequest,
        context: OperationExecutorContext,
        ports: JustificanteCapturePorts,
        *,
        bucket_id: str,
        period: Period,
    ) -> JustificanteCaptureOutcome:
        async with context.ephemeral_secret.consume() as secret:
            try:
                csv = str(secret, "ascii")
            except UnicodeDecodeError:
                raise _invalid_import_secret() from None
            if not is_aeat_csv(csv):
                raise _invalid_import_secret()
            with opened_confined_file(
                Path(payload.source_path), max_bytes=MAX_MODELO_RECONCILIATION_SOURCE_BYTES
            ) as opened:
                content = opened if isinstance(opened, HostPathRefusal) else opened.read_bytes()
            if isinstance(content, HostPathRefusal):
                raise ReconciliationEvidenceInvalidError(
                    translated_message="errors.refused.justificante_import_invalid",
                    context={"reason": content.value, "source_kind": "justificante"},
                )
            decode = context.authority_operation.profile_decode_context()
            profile = ProfileRecordRepository.for_current_session(bucket_id, profile_decode_context=decode).load(
                bucket_id
            )
            values = record_to_values(profile, schema=decode.schema)
            tax_id = values.get("identity.tax_id") or values.get("tax.id") or ""
            if not tax_id.strip():
                raise LiveApplicationInputError(
                    translated_message="application.live.justificante.errors.filing_identity_unresolved",
                )
            try:
                return await import_justificante_snapshot_outcome(
                    bucket_id=bucket_id,
                    modelo=payload.modelo,
                    year=payload.year,
                    period=period,
                    csv=csv,
                    pdf_bytes=content,
                    expected_tax_id=tax_id,
                    service=ports.service,
                    registration_ports=ports.registration_ports,
                    effect_guard=fenced_persistence_guard(context, persist_phase=_PHASES[2]),
                    authority_operation=context.authority_operation,
                )
            except JustificanteParseError as exc:
                raise ReconciliationEvidenceInvalidError(
                    translated_message="errors.refused.justificante_import_invalid",
                    context={"source_kind": "justificante"},
                ) from exc


def _invalid_import_secret() -> LiveApplicationInputError:
    return LiveApplicationInputError(translated_message="cli.app.live.justificante.import_csv_help")


def build_justificante_capture_definition(
    composition_factory: JustificanteCaptureCompositionFactory,
    browser_resources_factory: FiledHistoryBrowserResourcesFactory,
    provider_preflight: FiledHistoryProviderPreflight,
) -> OperationDefinition:
    """Declare one recorded browser-owning justificante capture."""

    def build() -> JustificanteCaptureExecutor:
        return JustificanteCaptureExecutor(composition_factory, browser_resources_factory, provider_preflight)

    return build_live_operation_definition(
        person_act=OperationPersonAct.NONE,
        signs_in_to_aeat=True,
        definition_id=JUSTIFICANTE_CAPTURE_DEFINITION_ID,
        request_type=JustificanteCaptureRequest,
        result_type=JustificanteCaptureOperationReport,
        executor_type=JustificanteCaptureExecutor,
        build=build,
        phase_codes=_PHASES,
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_PROCESS_UPDATE_CAPABILITIES,
    )


def resolve_justificante_capture_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile disclosure and a fresh COMMIT fence."""
    return resolve_ledger_request_commit_access(
        request, context, definition_id=JUSTIFICANTE_CAPTURE_DEFINITION_ID, request_type=JustificanteCaptureRequest
    )


def build_justificante_capture_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the closed summary and exact-profile capture policy."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=JustificanteCapturePublicResultV1,
        result_projector=_project_capture,
        access_resolver=resolve_justificante_capture_access,
    )


def build_justificante_import_definition(
    composition_factory: JustificanteCaptureCompositionFactory,
    browser_resources_factory: FiledHistoryBrowserResourcesFactory,
    provider_preflight: FiledHistoryProviderPreflight,
) -> OperationDefinition:
    """Declare local import with a required, one-use worker secret."""
    return OperationDefinition(
        person_act=OperationPersonAct.PERSONS,
        definition_id=JUSTIFICANTE_IMPORT_DEFINITION_ID,
        request_type=JustificanteImportRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=JustificanteImportOperationReport,
        executor_factory=OperationExecutorFactory(
            request_type=JustificanteImportRequest,
            executor_type=JustificanteCaptureExecutor,
            build=partial(
                JustificanteCaptureExecutor, composition_factory, browser_resources_factory, provider_preflight
            ),
        ),
        phase_codes=_PHASES,
        interaction_kinds=frozenset(),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        public_error_detail=True,
        ephemeral_secret=OperationEphemeralSecretDeclaration(
            secret_kind=_EXPECTED_CSV_KIND, lifetime=timedelta(minutes=1)
        ),
    )


def build_justificante_import_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the code-free result and exact-profile write policy for local import."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=JustificanteImportPublicResultV1,
        result_projector=_project_import,
        access_resolver=_resolve_justificante_import_access,
    )


def _resolve_justificante_import_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    return resolve_ledger_request_commit_access(
        request, context, definition_id=JUSTIFICANTE_IMPORT_DEFINITION_ID, request_type=JustificanteImportRequest
    )


__all__ = [
    "JUSTIFICANTE_CAPTURE_DEFINITION_ID",
    "JUSTIFICANTE_IMPORT_DEFINITION_ID",
    "JustificanteCaptureCompositionFactory",
    "JustificanteCapturePorts",
    "JustificanteCapturePublicResultV1",
    "JustificanteCaptureRequest",
    "JustificanteImportPublicResultV1",
    "JustificanteImportRequest",
    "build_justificante_capture_definition",
    "build_justificante_capture_registration",
    "build_justificante_import_definition",
    "build_justificante_import_registration",
    "resolve_justificante_capture_access",
]
