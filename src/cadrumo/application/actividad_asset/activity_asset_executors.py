"""Profile-bound execution stages for activity-asset operations.

Each filing-year lookup pins a :class:`ModeloRevision` before the worker runs an operation.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import ClassVar, Final, override
from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.bucket_pointer import require_active_bucket_id
from ...core.errors.hierarchy import InternalInvariantError
from ...core.external_constants import OutputLanguage
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now, today_madrid
from ...core.tipos_actividad import TipoActividad
from ...domain.calculations.registry.actividad_asset_bindings import (
    resolve_activity_asset_schedule_authority,
)
from ...domain.calculations.registry.actividad_asset_form_options import resolve_activity_asset_class_labels
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.errors import RegistryError
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.calculations.registry.ledger_renta_gastos_estimacion_directa_bindings import (
    activity_asset_amortization_casillas,
)
from ...domain.calculations.registry.ledger_renta_gastos_pago_fraccionado_bindings import (
    renta_gastos_pago_fraccionado_target_casilla,
)
from ...domain.calculations.registry.prorrata_vocabulary import resolve_input_classification_definition
from ...domain.renta.actividad_asset.election import WORKFORCE_CONDITIONED_METHODS
from ...domain.renta.actividad_asset.errors import (
    ActividadAssetAcceleratedDa18DepreciationError,
    ActividadAssetClaimConflictError,
    ActividadAssetError,
    ActividadAssetIncompleteError,
    ActividadAssetUnsupportedError,
    ActividadAssetValidationError,
    collect_faults,
    combined_refusal,
)
from ...domain.renta.actividad_asset.lifecycle import ActivityAssetRevision
from ...domain.renta.actividad_asset.schedule import (
    AssetScheduleHistory,
    ScheduleAuthority,
    ScheduledAmortizationCharge,
)
from ...domain.transactions.tipo_actividad_partitions import tipo_actividad_code_set
from ...domain.user_profile.plantilla_media import plantilla_media_years
from ..aggregation.renta_ledger import resident_territory
from ..calculations.actividad_asset_schedule import forecast_activity_asset_charge
from ..ledger.persistence_ports import LedgerWriteRefusedBeforeWriteError
from ..operations.models import OperationRequest
from ..operations.owner import OperationExecutorContext
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operator_actions.models import PreconditionVerdict
from ..user_profile.access_errors import ProfileAccessRefusedError
from .acquisition_split import AcquisitionPart, KeptPart, apply_acquisition_split, prepare_acquisition_split
from .activity_asset_contracts import (
    ACTIVITY_ASSET_ACQUISITION_CANDIDATES_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_CLAIM_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_CORRECT_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_DESCRIBE_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_DISPOSAL_CALCULATE_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_DISPOSE_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_FILING_HANDOFF_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_FORECAST_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_FORM_OPTIONS_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_INSPECT_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_LIST_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_PLAN_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_REFUSED_ACCELERATED_DA18,
    ACTIVITY_ASSET_REFUSED_CLAIM_CONFLICT,
    ACTIVITY_ASSET_REFUSED_INCOMPLETE,
    ACTIVITY_ASSET_REFUSED_UNSUPPORTED,
    ACTIVITY_ASSET_REFUSED_VALIDATION,
    ACTIVITY_ASSET_SPLIT_ACQUISITION_OPERATION_DEFINITION_ID,
    ACTIVITY_ASSET_TIMELINE_OPERATION_DEFINITION_ID,
    ActivityAssetAcceleratedDa18Facts,
    ActivityAssetAcquisitionCandidatesRequest,
    ActivityAssetAuthorityProvenance,
    ActivityAssetClaimRequest,
    ActivityAssetCorrectRequest,
    ActivityAssetCreateRequest,
    ActivityAssetDescribeRequest,
    ActivityAssetDisposalCalculateRequest,
    ActivityAssetDisposeRequest,
    ActivityAssetFilingHandoffRequest,
    ActivityAssetForecastRequest,
    ActivityAssetFormOptionsRequest,
    ActivityAssetInspectRequest,
    ActivityAssetListRequest,
    ActivityAssetOperationPorts,
    ActivityAssetOperationPortsFactory,
    ActivityAssetPlanRequest,
    ActivityAssetRefusalCode,
    ActivityAssetSplitAcquisitionRequest,
    ActivityAssetTimelineRequest,
)
from .activity_asset_read_models import project_reason_facts, reason_fact_kind, reason_fact_text
from .activity_asset_results import (
    ActivityAssetAcquisitionCandidatesResult,
    ActivityAssetClaimResult,
    ActivityAssetCorrectResult,
    ActivityAssetCreateResult,
    ActivityAssetDescribeResult,
    ActivityAssetDisposalCalculateResult,
    ActivityAssetDisposeResult,
    ActivityAssetFilingHandoffResult,
    ActivityAssetForecastResult,
    ActivityAssetFormOptionsResult,
    ActivityAssetInspectResult,
    ActivityAssetListResult,
    ActivityAssetOperationResult,
    ActivityAssetPlanResult,
    ActivityAssetRefusalResult,
    ActivityAssetSplitAcquisitionResult,
    ActivityAssetTimelineResult,
)
from .disposal_calculation import pinned_disposal_bounds, project_disposal_calculation
from .filing_box_names import pinned_box_name
from .modality import direct_estimation_modality
from .operation_dtos import ActivityAssetCorrectionRevisionSnapshot, ActivityAssetRevisionSnapshot
from .operations import (
    ActivityAssetOperations,
    ActivityAssetRegisterAuthority,
    SupersedingClaimRequest,
    pinned_edition,
    pinned_m130_periods,
    supersede_current_refusal,
)
from .profile_activities import declared_activities
from .register_reads import register_years
from .result_requirements import ActivityAssetInspectionRevision
from .schedule_walk import error_reason_facts
from .served_words import (
    refusal_words,
    worded_advisory,
    worded_disposal_calculation,
    worded_limits,
    worded_list_row,
    worded_plan_row,
)

_AGRARIAN_INSTALMENT_SELECTOR = "rd-439-2007-art-110:selector-m036-actividades-pago-fraccionado-agrarias-pesqueras"
"""The activities whose instalment is a share of income under RIRPF art. 110.1.c."""


def _authority_provenance(operation: PinnedAuthorityOperation) -> ActivityAssetAuthorityProvenance:
    pin = operation.pin()
    return ActivityAssetAuthorityProvenance(
        logical_generation=pin.logical_generation,
        reader_incarnation=pin.reader_incarnation,
    )


def _activity_asset_operations(
    *,
    bucket_id: str,
    ports: ActivityAssetOperationPorts,
    operation: PinnedAuthorityOperation,
) -> ActivityAssetOperations:
    """Bind the canonical domain service to one worker profile and authority pin."""

    def profile_values() -> dict[str, str] | None:
        values = ports.profile_path_values.load_path_values(bucket_id=bucket_id)
        return None if values is None else dict(values)

    def taxpayer_modality():
        values = profile_values()
        token = None if values is None else values.get("irpf.estimation_regime")
        return direct_estimation_modality(token, authority=operation)

    def taxpayer_workforce():
        values = profile_values()
        return () if values is None else plantilla_media_years(values)

    def forecast(
        revision: ActivityAssetRevision,
        *,
        covered_from: date,
        covered_until: date,
        history: AssetScheduleHistory,
        requested_free_amount: Decimal | None = None,
    ) -> ScheduledAmortizationCharge:
        return forecast_activity_asset_charge(
            revision,
            modelo_100_revision=operation.revision_for_context(
                "100",
                filing_year=covered_from.year,
                period="0A",
            ),
            authority_generation=operation.pin().logical_generation,
            covered_from=covered_from,
            covered_until=covered_until,
            history=history,
            taxpayer_workforce=taxpayer_workforce,
            legal_reference=operation.legal_reference,
            requested_free_amount=requested_free_amount,
        )

    def schedule_authority(revision: ActivityAssetRevision, tax_year: int) -> ScheduleAuthority:
        return resolve_activity_asset_schedule_authority(
            operation.revision_for_context("100", filing_year=tax_year, period="0A"),
            tax_year=tax_year,
            asset_revision=revision,
            authority_generation=operation.pin().logical_generation,
            workforce=taxpayer_workforce() if revision.amortization.method in WORKFORCE_CONDITIONED_METHODS else (),
            legal_reference=operation.legal_reference,
        )

    def agrarian_activities(on: date) -> frozenset[TipoActividad]:
        return frozenset(
            TipoActividad(code)
            for code in tipo_actividad_code_set(
                _AGRARIAN_INSTALMENT_SELECTOR,
                effective_date=on,
                authority=operation,
            )
        )

    return ActivityAssetOperations(
        repository=ports.history_repository,
        ledger=ports.ledger,
        forecast_operation=forecast,
        taxpayer_modality=taxpayer_modality,
        register_authority=ActivityAssetRegisterAuthority(
            edition=pinned_edition(operation),
            m100_amortization_casillas=lambda tax_year: activity_asset_amortization_casillas(
                operation.revision_for_context("100", filing_year=tax_year, period="0A"),
            ),
            m130_amortization_casilla=lambda period: renta_gastos_pago_fraccionado_target_casilla(
                operation.revision_for_context("130", filing_year=period.filing_year, period=period.registry_token),
                modelo="130",
            ),
            m130_periods=pinned_m130_periods(operation),
            box_name=pinned_box_name(operation),
            projection_coordinate=operation.supported_filing_years().projection_coordinate,
            clamp_filing_year=operation.supported_filing_years().clamp_coordinate,
            agrarian_activities=agrarian_activities,
            declared_activities=lambda: declared_activities(profile_values()),
            residence_territory=lambda on: resident_territory(bucket_id=bucket_id, operation=operation, as_of=on),
            claim_consumers=ports.claim_consumers,
            today=today_madrid,
            schedule_authority=schedule_authority,
            class_labels=lambda regime, tax_year: resolve_activity_asset_class_labels(
                operation,
                regime=regime,
                tax_year=tax_year,
            ),
            disposal_bounds=pinned_disposal_bounds(operation),
            legal_reference=operation.legal_reference,
            form_for_role=lambda role: form_for_role(role, authority=operation),
            input_classification=lambda value: resolve_input_classification_definition(value, authority=operation),
        ),
    )


def _worker_bucket[T: BaseModel](
    request: OperationRequest[T],
    context: OperationExecutorContext,
    *,
    definition_id: str,
    profile_id: UUID,
) -> str:
    bucket_id = str(profile_id)
    expected_subject = profile_operation_subject(bucket_id)
    if (
        request.definition_id != definition_id
        or request.subject_ref != expected_subject
        or context.identity.definition_id != definition_id
        or context.identity.subject_ref != expected_subject
        or require_active_bucket_id() != bucket_id
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return bucket_id


_REFUSAL_CODES: Final[tuple[tuple[type[ActividadAssetError], ActivityAssetRefusalCode], ...]] = (
    (ActividadAssetIncompleteError, ACTIVITY_ASSET_REFUSED_INCOMPLETE),
    (ActividadAssetAcceleratedDa18DepreciationError, ACTIVITY_ASSET_REFUSED_ACCELERATED_DA18),
    (ActividadAssetUnsupportedError, ACTIVITY_ASSET_REFUSED_UNSUPPORTED),
    (ActividadAssetClaimConflictError, ACTIVITY_ASSET_REFUSED_CLAIM_CONFLICT),
    (ActividadAssetValidationError, ACTIVITY_ASSET_REFUSED_VALIDATION),
)


def _refusal_code(error: ActividadAssetError) -> ActivityAssetRefusalCode | None:
    for item_type, item_code in _REFUSAL_CODES:
        if isinstance(error, item_type):
            return item_code
    return None


def _code_specific_facts(
    error: ActividadAssetError,
) -> tuple[PreconditionVerdict | None, ActivityAssetAcceleratedDa18Facts | None]:
    """The precondition verdict or accelerated-DA18 facts an error carries beyond its common reason."""
    if isinstance(error, ActividadAssetIncompleteError):
        terminal = error.terminal_precondition_verdict
        return (terminal if isinstance(terminal, PreconditionVerdict) else None), None
    if isinstance(error, ActividadAssetAcceleratedDa18DepreciationError):
        return None, ActivityAssetAcceleratedDa18Facts.from_error(error)
    return None, None


def activity_asset_executors_refusal(
    error: Exception, language: OutputLanguage | None = None
) -> ActivityAssetRefusalResult | None:
    """Convert an activity asset error into a translated refusal result, else None."""
    if not isinstance(error, ActividadAssetError):
        return None
    reason_key = error.translated_message
    stated = error_reason_facts(error)
    reason_facts = {name: reason_fact_text(value) for name, value in stated.items()}
    reason_fact_kinds = {name: reason_fact_kind(value) for name, value in stated.items()}
    sentence = refusal_words(
        error, key=reason_key, facts=project_reason_facts(stated, reason_fact_kinds), language=language
    )
    words = None if sentence is None else sentence[0]
    words_language = None if sentence is None else sentence[1]
    code = _refusal_code(error)
    if code is None:
        return None
    verdict, da18 = _code_specific_facts(error)
    return ActivityAssetRefusalResult(
        code=code,
        precondition_verdict=verdict,
        accelerated_da18=da18,
        reason_key=reason_key,
        reason_facts=reason_facts,
        reason_fact_kinds=reason_fact_kinds,
        refusal_words=words,
        refusal_words_language=words_language,
    )


async def _store_refusal(
    context: OperationExecutorContext,
    *,
    result_type: type[ActivityAssetOperationResult],
    profile_id: UUID,
    authority: ActivityAssetAuthorityProvenance,
    error: Exception,
    asset_id: str | None = None,
    tax_year: int | None = None,
    m130_period: str | None = None,
    language: OutputLanguage | None = None,
) -> OperationRefusalEvidence:
    refusal = activity_asset_executors_refusal(error, language)
    if refusal is None:
        raise error
    result = result_type(
        profile_id=profile_id,
        authority=authority,
        outcome="refused",
        refusal=refusal,
        **(
            {"asset_id": asset_id}
            if result_type
            in {
                ActivityAssetInspectResult,
                ActivityAssetPlanResult,
                ActivityAssetTimelineResult,
                ActivityAssetDisposalCalculateResult,
            }
            else {}
        ),
        **(
            {"tax_year": tax_year, "m130_period": m130_period}
            if result_type is ActivityAssetFilingHandoffResult
            else {}
        ),
    )
    detail_ref = await context.operands.put(result, written_at=now())
    await context.events.effect(OperationEffect.NONE)
    return OperationRefusalEvidence(refusal_code=refusal.code, detail_ref=detail_ref)


async def _load_operations(
    ports_factory: ActivityAssetOperationPortsFactory,
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
) -> ActivityAssetOperations:
    ports = await asyncio.to_thread(ports_factory, bucket_id=bucket_id, operation=operation)
    if not isinstance(ports, ActivityAssetOperationPorts):
        raise TypeError("activity-asset composition returned incompatible operation ports")
    return _activity_asset_operations(bucket_id=bucket_id, ports=ports, operation=operation)


class ActivityAssetCreateExecutor:
    """Execute one profile-bound first revision and preserve terminal effect semantics."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetCreateRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID)

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operations = await _load_operations(
                    self._ports_factory,
                    bucket_id=bucket_id,
                    operation=context.authority_operation,
                )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    revision, admission_faults = admitted_creation(payload.revision)
                    history = await asyncio.to_thread(
                        operations.create,
                        revision,
                        payload.descriptor,
                        recorded_at=now(),
                        origin=ACTIVITY_ASSET_CREATE_OPERATION_DEFINITION_ID,
                        admission_faults=admission_faults,
                    )
                except (
                    ActividadAssetClaimConflictError,
                    ActividadAssetIncompleteError,
                    ActividadAssetUnsupportedError,
                    ActividadAssetValidationError,
                ) as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetCreateResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                result = ActivityAssetCreateResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    history=history,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(OperationEffect.UPDATED)
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-create")


class ActivityAssetInspectExecutor:
    """Execute a read-only full-chain inspection for one activity asset."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetInspectRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_INSPECT_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_INSPECT_OPERATION_DEFINITION_ID)

        async def capture() -> str | OperationRefusalEvidence:
            operations = await _load_operations(
                self._ports_factory,
                bucket_id=bucket_id,
                operation=context.authority_operation,
            )
            try:
                revisions = await asyncio.to_thread(operations.inspect, payload.asset_id)
            except (
                ActividadAssetClaimConflictError,
                ActividadAssetIncompleteError,
                ActividadAssetUnsupportedError,
                ActividadAssetValidationError,
            ) as error:
                return await _store_refusal(
                    context,
                    result_type=ActivityAssetInspectResult,
                    profile_id=payload.profile_id,
                    authority=authority,
                    error=error,
                    asset_id=payload.asset_id,
                )
            result = ActivityAssetInspectResult(
                profile_id=payload.profile_id,
                authority=authority,
                outcome="succeeded",
                asset_id=payload.asset_id,
                revisions=tuple(
                    ActivityAssetInspectionRevision(
                        revision=ActivityAssetRevisionSnapshot.from_domain(revision),
                        revision_id=revision.revision_id,
                    )
                    for revision in revisions
                ),
            )
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="activity-asset-inspect")


def admitted_creation(
    snapshot: ActivityAssetRevisionSnapshot,
) -> tuple[ActivityAssetRevision, tuple[ActividadAssetError, ...]]:
    """Read a new element's first revision and every choice of the taxpayer its election leaves unstated.

    A record that cannot be read is refused at once, naming every fault of it and each unstated
    choice of its election.  A readable one is returned with those unstated choices, which the
    creation refuses together with every fault it finds against the profile and the ledger.
    """
    try:
        revision = snapshot.to_domain()
    except ActividadAssetError as unreadable:
        try:
            election = snapshot.amortization.to_domain()
        except ActividadAssetError:
            raise unreadable from None
        raise combined_refusal([unreadable, *collect_faults(election.require_chosen_facts)]) or unreadable from None
    return revision, tuple(collect_faults(revision.amortization.require_chosen_facts))


def assigned_correction(
    operations: ActivityAssetOperations,
    snapshot: ActivityAssetCorrectionRevisionSnapshot,
) -> ActivityAssetRevision:
    """Give a correction the number after the revision it supersedes, so a retry rebuilds the same revision.

    A correction that changes the election states every choice it takes; one that keeps an
    election recorded before its coefficient had to be chosen leaves it as it was.
    """
    superseded = next(
        (item for item in operations.inspect(snapshot.asset_id) if item.revision_id == snapshot.supersedes_revision_id),
        None,
    )
    if snapshot.revision_number is not None:
        revision = snapshot.to_domain()
    elif superseded is None:
        raise supersede_current_refusal(operations.inspect(snapshot.asset_id)[-1])
    else:
        revision = snapshot.to_domain(revision_number=superseded.revision_number + 1)
    if superseded is not None and revision.amortization != superseded.amortization:
        revision.amortization.require_chosen_facts()
    return revision


class ActivityAssetCorrectExecutor:
    """Append one validated revision through the exact profile repository."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetCorrectRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_CORRECT_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_CORRECT_OPERATION_DEFINITION_ID)

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operations = await _load_operations(
                    self._ports_factory,
                    bucket_id=bucket_id,
                    operation=context.authority_operation,
                )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    history = await asyncio.to_thread(
                        operations.correct,
                        assigned_correction(operations, payload.revision),
                        tuple(
                            SupersedingClaimRequest(
                                supersedes_claim_id=item.supersedes_claim_id,
                                requested_free_amount=(
                                    None
                                    if item.requested_free_amount is None
                                    else Decimal(item.requested_free_amount.decimal)
                                ),
                            )
                            for item in payload.superseding_claims
                        ),
                        recorded_at=now(),
                        origin=ACTIVITY_ASSET_CORRECT_OPERATION_DEFINITION_ID,
                    )
                except (
                    ActividadAssetClaimConflictError,
                    ActividadAssetIncompleteError,
                    ActividadAssetUnsupportedError,
                    ActividadAssetValidationError,
                ) as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetCorrectResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                result = ActivityAssetCorrectResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    history=history,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(OperationEffect.UPDATED)
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-correct")


class ActivityAssetSplitAcquisitionExecutor:
    """Split one purchase into its elements in the ledger and move the element that named it onto its part."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history and ledger port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetSplitAcquisitionRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Check the split, refuse it before any write, or write the ledger split and the correction."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_SPLIT_ACQUISITION_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_SPLIT_ACQUISITION_OPERATION_DEFINITION_ID)
        parts = tuple(
            AcquisitionPart(
                amount=Decimal(part.amount.decimal),
                taxable_base=Decimal(part.taxable_base.decimal),
                iva_amount=Decimal(part.iva_amount.decimal),
                description=part.description,
            )
            for part in payload.parts
        )
        kept = (
            None
            if payload.kept is None
            else KeptPart(
                asset_id=payload.kept.asset_id,
                part_index=payload.kept.part_index,
                basis_amount=Decimal(payload.kept.basis_amount.decimal),
                non_deductible_iva=Decimal(payload.kept.non_deductible_iva.decimal),
            )
        )

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                ports = await asyncio.to_thread(
                    self._ports_factory, bucket_id=bucket_id, operation=context.authority_operation
                )
                if not isinstance(ports, ActivityAssetOperationPorts) or ports.ledger_actions is None:
                    raise InternalInvariantError("a purchase split needs the activity-asset and ledger write ports")
                operations = _activity_asset_operations(
                    bucket_id=bucket_id, ports=ports, operation=context.authority_operation
                )
                ledger_actions = await asyncio.to_thread(ports.ledger_actions)
                try:
                    prepared = await asyncio.to_thread(
                        prepare_acquisition_split,
                        operations=operations,
                        ledger_actions=ledger_actions,
                        transaction_id=payload.transaction_id,
                        parts=parts,
                        kept=kept,
                    )
                except ActividadAssetValidationError as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetSplitAcquisitionResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    split, history = await asyncio.to_thread(
                        apply_acquisition_split,
                        prepared,
                        operations=operations,
                        ledger_actions=ledger_actions,
                        bucket_id=bucket_id,
                        actor="operator",
                        recorded_at=now(),
                        origin=ACTIVITY_ASSET_SPLIT_ACQUISITION_OPERATION_DEFINITION_ID,
                    )
                except LedgerWriteRefusedBeforeWriteError:
                    # The ledger refused a row before storing any byte of the split, the first write.
                    await context.events.effect(OperationEffect.NONE)
                    raise
                result = ActivityAssetSplitAcquisitionResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    parent_transaction_id=split.parent_transaction_id,
                    part_transaction_ids=split.child_transaction_ids,
                    history=history,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(OperationEffect.UPDATED)
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-split-acquisition")


class ActivityAssetForecastExecutor:
    """Build a non-consuming forecast from the exact authority pin."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetForecastRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_FORECAST_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_FORECAST_OPERATION_DEFINITION_ID)

        async def capture() -> str | OperationRefusalEvidence:
            operations = await _load_operations(
                self._ports_factory,
                bucket_id=bucket_id,
                operation=context.authority_operation,
            )
            try:
                forecast = await asyncio.to_thread(
                    operations.forecast,
                    asset_id=payload.asset_id,
                    covered_from=payload.covered_from,
                    covered_until=payload.exclusive_end(),
                    requested_free_amount=(
                        Decimal(payload.requested_free_amount.decimal)
                        if payload.requested_free_amount is not None
                        else None
                    ),
                    supersedes_claim_id=payload.supersedes_claim_id,
                )
            except (
                ActividadAssetClaimConflictError,
                ActividadAssetIncompleteError,
                ActividadAssetUnsupportedError,
                ActividadAssetValidationError,
            ) as error:
                return await _store_refusal(
                    context,
                    result_type=ActivityAssetForecastResult,
                    profile_id=payload.profile_id,
                    authority=authority,
                    error=error,
                )
            result = ActivityAssetForecastResult(
                profile_id=payload.profile_id,
                authority=authority,
                outcome="succeeded",
                forecast=forecast,
            )
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="activity-asset-forecast")


class ActivityAssetClaimExecutor:
    """Record or replay one explicit forecast claim."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetClaimRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_CLAIM_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_CLAIM_OPERATION_DEFINITION_ID)

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operations = await _load_operations(
                    self._ports_factory,
                    bucket_id=bucket_id,
                    operation=context.authority_operation,
                )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    claim_result = await asyncio.to_thread(
                        operations.record_claim,
                        payload.forecast.to_domain(),
                        creating_operation=ACTIVITY_ASSET_CLAIM_OPERATION_DEFINITION_ID,
                        supersedes_claim_id=payload.supersedes_claim_id,
                        recorded_at=now(),
                    )
                except (
                    ActividadAssetClaimConflictError,
                    ActividadAssetIncompleteError,
                    ActividadAssetUnsupportedError,
                    ActividadAssetValidationError,
                ) as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetClaimResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                result = ActivityAssetClaimResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    claim_result=claim_result,
                    claim_id=claim_result.claim.claim_id,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(
                    OperationEffect.NONE if claim_result.reused_existing_claim else OperationEffect.UPDATED
                )
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-claim")


class ActivityAssetFilingHandoffExecutor:
    """Read existing M100 and M130 claim projections for one frame."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetFilingHandoffRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        bucket_id = _worker_bucket(
            request,
            context,
            definition_id=ACTIVITY_ASSET_FILING_HANDOFF_OPERATION_DEFINITION_ID,
            profile_id=payload.profile_id,
        )
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(ACTIVITY_ASSET_FILING_HANDOFF_OPERATION_DEFINITION_ID)

        async def capture() -> str | OperationRefusalEvidence:
            operations = await _load_operations(
                self._ports_factory,
                bucket_id=bucket_id,
                operation=context.authority_operation,
            )
            try:
                handoff = await asyncio.to_thread(
                    operations.filing_handoff,
                    tax_year=payload.tax_year,
                    m130_period=payload.requested_period(operation=context.authority_operation),
                    language=payload.output_language,
                )
            except (
                ActividadAssetClaimConflictError,
                ActividadAssetIncompleteError,
                ActividadAssetUnsupportedError,
                ActividadAssetValidationError,
            ) as error:
                return await _store_refusal(
                    context,
                    result_type=ActivityAssetFilingHandoffResult,
                    profile_id=payload.profile_id,
                    authority=authority,
                    error=error,
                    tax_year=payload.tax_year,
                    m130_period=payload.m130_period,
                    language=payload.output_language,
                )
            result = ActivityAssetFilingHandoffResult(
                profile_id=payload.profile_id,
                authority=authority,
                outcome="succeeded",
                tax_year=payload.tax_year,
                m130_period=payload.m130_period,
                filing_handoff=handoff,
            )
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name="activity-asset-filing-handoff")


class ActivityAssetDescribeExecutor:
    """Append one element's descriptive facts through the exact profile repository."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetDescribeRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        definition_id = ACTIVITY_ASSET_DESCRIBE_OPERATION_DEFINITION_ID
        bucket_id = _worker_bucket(request, context, definition_id=definition_id, profile_id=payload.profile_id)
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(definition_id)

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operations = await _load_operations(
                    self._ports_factory,
                    bucket_id=bucket_id,
                    operation=context.authority_operation,
                )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    history = await asyncio.to_thread(
                        operations.describe,
                        payload.asset_id,
                        payload.descriptor,
                        recorded_at=now(),
                        origin=definition_id,
                    )
                except ActividadAssetError as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetDescribeResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                result = ActivityAssetDescribeResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    history=history,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(OperationEffect.UPDATED)
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-describe")


class ActivityAssetDisposeExecutor:
    """Record one element's baja through the exact profile repository."""

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    async def execute(
        self,
        request: OperationRequest[ActivityAssetDisposeRequest],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        definition_id = ACTIVITY_ASSET_DISPOSE_OPERATION_DEFINITION_ID
        bucket_id = _worker_bucket(request, context, definition_id=definition_id, profile_id=payload.profile_id)
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(definition_id)

        async def commit() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                operations = await _load_operations(
                    self._ports_factory,
                    bucket_id=bucket_id,
                    operation=context.authority_operation,
                )
                await context.events.effect(OperationEffect.UNKNOWN)
                try:
                    history = await asyncio.to_thread(
                        operations.dispose,
                        payload.asset_id,
                        payload.disposal.to_domain(),
                        recorded_at=now(),
                        origin=definition_id,
                    )
                except ActividadAssetError as error:
                    return await _store_refusal(
                        context,
                        result_type=ActivityAssetDisposeResult,
                        profile_id=payload.profile_id,
                        authority=authority,
                        error=error,
                    )
                result = ActivityAssetDisposeResult(
                    profile_id=payload.profile_id,
                    authority=authority,
                    outcome="succeeded",
                    history=history,
                )
                reference = await context.operands.put(result, written_at=now())
                await context.events.effect(OperationEffect.UPDATED)
                return reference

        return await await_cancellation_complete(commit(), task_name="activity-asset-dispose")


type _ReadRequest = (
    ActivityAssetListRequest
    | ActivityAssetDisposalCalculateRequest
    | ActivityAssetPlanRequest
    | ActivityAssetTimelineRequest
    | ActivityAssetFormOptionsRequest
    | ActivityAssetAcquisitionCandidatesRequest
)


def _request_language(payload: _ReadRequest) -> OutputLanguage | None:
    """The language a read asks its sentences in, or ``None`` for a read that serves no sentence of its own."""
    if isinstance(payload, (ActivityAssetListRequest, ActivityAssetPlanRequest, ActivityAssetDisposalCalculateRequest)):
        return payload.output_language
    return None


class _ActivityAssetReadExecutor[RequestT: _ReadRequest]:
    """One read of the register: bind the profile, run, keep the result or the typed refusal."""

    definition_id: ClassVar[str]
    result_type: ClassVar[type[ActivityAssetOperationResult]]

    def __init__(self, ports_factory: ActivityAssetOperationPortsFactory) -> None:
        """Bind the worker-scoped history port factory."""
        self._ports_factory = ports_factory

    def _read(self, operations: ActivityAssetOperations, payload: RequestT) -> dict[str, object]:
        """Return the result's payload fields."""
        raise NotImplementedError

    async def execute(
        self,
        request: OperationRequest[RequestT],
        context: OperationExecutorContext,
    ) -> str | OperationRefusalEvidence:
        """Run the typed operation and return its terminal reference or refusal."""
        payload = request.payload
        profile_id: UUID = payload.profile_id
        bucket_id = _worker_bucket(request, context, definition_id=self.definition_id, profile_id=profile_id)
        authority = _authority_provenance(context.authority_operation)
        await context.events.phase(self.definition_id)

        async def capture() -> str | OperationRefusalEvidence:
            operations = await _load_operations(
                self._ports_factory,
                bucket_id=bucket_id,
                operation=context.authority_operation,
            )
            try:
                fields = await asyncio.to_thread(self._read, operations, payload)
            except ActividadAssetError as error:
                return await _store_refusal(
                    context,
                    result_type=self.result_type,
                    profile_id=profile_id,
                    authority=authority,
                    error=error,
                    asset_id=getattr(payload, "asset_id", None),
                    language=_request_language(payload),
                )
            result = self.result_type.model_validate(
                {"profile_id": profile_id, "authority": authority, "outcome": "succeeded", **fields},
            )
            reference = await context.operands.put(result, written_at=now())
            await context.events.effect(OperationEffect.NONE)
            return reference

        return await await_cancellation_complete(capture(), task_name=self.definition_id)


class ActivityAssetListExecutor(_ActivityAssetReadExecutor[ActivityAssetListRequest]):
    """Summarise the exact profile's register."""

    definition_id = ACTIVITY_ASSET_LIST_OPERATION_DEFINITION_ID
    result_type = ActivityAssetListResult

    @override
    def _read(self, operations: ActivityAssetOperations, payload: ActivityAssetListRequest) -> dict[str, object]:
        rows = tuple(worded_list_row(row, payload.output_language) for row in operations.list_elements())
        years = register_years(rows)
        return {"rows": rows, "years": years, "default_year": operations.default_register_year(years)}


class ActivityAssetPlanExecutor(_ActivityAssetReadExecutor[ActivityAssetPlanRequest]):
    """Work out one element's amortization plan."""

    definition_id = ACTIVITY_ASSET_PLAN_OPERATION_DEFINITION_ID
    result_type = ActivityAssetPlanResult

    @override
    def _read(self, operations: ActivityAssetOperations, payload: ActivityAssetPlanRequest) -> dict[str, object]:
        language = payload.output_language
        return {
            "asset_id": payload.asset_id,
            "rows": tuple(worded_plan_row(row, language) for row in operations.plan(payload.asset_id)),
            "limits": worded_limits(operations.plan_limits(payload.asset_id), language),
            "advisories": tuple(
                worded_advisory(item, language) for item in operations.plan_advisories(payload.asset_id)
            ),
        }


class ActivityAssetTimelineExecutor(_ActivityAssetReadExecutor[ActivityAssetTimelineRequest]):
    """List one element's ordered history."""

    definition_id = ACTIVITY_ASSET_TIMELINE_OPERATION_DEFINITION_ID
    result_type = ActivityAssetTimelineResult

    @override
    def _read(self, operations: ActivityAssetOperations, payload: ActivityAssetTimelineRequest) -> dict[str, object]:
        return {"asset_id": payload.asset_id, "events": operations.timeline(payload.asset_id)}


class ActivityAssetDisposalCalculateExecutor(_ActivityAssetReadExecutor[ActivityAssetDisposalCalculateRequest]):
    """Work out one baja's figures, recording nothing."""

    definition_id = ACTIVITY_ASSET_DISPOSAL_CALCULATE_OPERATION_DEFINITION_ID
    result_type = ActivityAssetDisposalCalculateResult

    @override
    def _read(
        self,
        operations: ActivityAssetOperations,
        payload: ActivityAssetDisposalCalculateRequest,
    ) -> dict[str, object]:
        stated = None if payload.disposal is None else payload.disposal.to_domain()
        disposal, calculation = operations.disposal_calculation(payload.asset_id, stated)
        return {
            "asset_id": payload.asset_id,
            "calculation": worded_disposal_calculation(
                project_disposal_calculation(disposal, calculation), payload.output_language
            ),
        }


class ActivityAssetFormOptionsExecutor(_ActivityAssetReadExecutor[ActivityAssetFormOptionsRequest]):
    """Read what the registry admits for an asset kind and tax year."""

    definition_id = ACTIVITY_ASSET_FORM_OPTIONS_OPERATION_DEFINITION_ID
    result_type = ActivityAssetFormOptionsResult

    @override
    def _read(self, operations: ActivityAssetOperations, payload: ActivityAssetFormOptionsRequest) -> dict[str, object]:
        try:
            options = operations.form_options(asset_kind=payload.asset_kind, tax_year=payload.tax_year)
        except RegistryError as error:
            raise ActividadAssetUnsupportedError(
                context={"tax_year": payload.tax_year},
                translated_message="ledger.actividad_asset.errors.tax_year_without_edition",
            ) from error
        return {"options": options}


class ActivityAssetAcquisitionCandidatesExecutor(_ActivityAssetReadExecutor[ActivityAssetAcquisitionCandidatesRequest]):
    """List the ledger payments an element could name as its acquisition."""

    definition_id = ACTIVITY_ASSET_ACQUISITION_CANDIDATES_OPERATION_DEFINITION_ID
    result_type = ActivityAssetAcquisitionCandidatesResult

    @override
    def _read(
        self,
        operations: ActivityAssetOperations,
        payload: ActivityAssetAcquisitionCandidatesRequest,
    ) -> dict[str, object]:
        del payload
        return {"candidates": operations.acquisition_candidates()}
