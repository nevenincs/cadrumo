"""Registered cross-period dependency inspection under one authority pin.

It reads a :class:`CalculationRevision` against the pinned :class:`RegistrySnapshot`.
"""

from __future__ import annotations

from datetime import date
from functools import partial
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.filing_year import FilingYear
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...domain.calculations.registry.applicability import derive_taxpayer_files_economic_activity
from ...domain.calculations.registry.applicability_modelo202 import derive_modelo_202_modality
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_prior_value_rules import set_aside_binding_ids
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.modelos.calculation_revision import CalculationRevision
from ...domain.modelos.codes import ModeloCodeText
from ...domain.modelos.work_unit import WorkUnitCatalogue, WorkUnitState, derive_work_unit_id
from ..calculations.cross_period_clean_state import (
    cross_period_dependency_inventory,
    cross_period_dependency_requirements,
    evaluate_cross_period_clean_state,
)
from ..calculations.cross_period_models import operator_value_attestations
from ..operations.access_resolution import (
    ADMISSION_REPLAY_ACTIONS,
    LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_admitted_submission,
)
from ..operations.capabilities import RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES
from ..operations.models import CredentialFreeOperationRequest, OperationRequest, OperationTerminalReceipt
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.public_period import PublicPeriod
from ..operations.read_capture import capture_read_result
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.access_errors import ProfileAccessRefusedError
from .dependency_projection import DependencyCleanStateSnapshot, DependencyInventoryItemSnapshot
from .dependency_read_ports import DependencyReadPorts, DependencyReadPortsFactory
from .verification_cross_period import (
    Modelo202ResolverStores,
    cross_period_expected_member_sets_from_profile,
    modelo_202_instalment_resolver_for_snapshot,
)

MODELO_DEPENDENCY_OPERATION_DEFINITION_ID = "modelo.work.dependencies"


class ModeloDependencyRequest(CredentialFreeOperationRequest):
    """Public filing coordinates; taxpayer facts are never supplied by a client."""

    profile_id: UUID
    filing_year: FilingYear
    modelo: ModeloCodeText | None = None
    period: PublicPeriod | None = None

    @model_validator(mode="after")
    def _target(self) -> Self:
        if self.period is not None and (self.modelo is None or self.period.filing_year != self.filing_year):
            raise ValueError("dependency period requires a matching modelo and filing year")
        return self


class ModeloDependencySnapshot(BaseModel):
    """Existing dependency inventory and optional private clean-state facts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    filing_year: FilingYear
    modelo_filter: ModeloCodeText | None
    period_filter: PublicPeriod | None
    target_modelos: tuple[str, ...]
    source_modelos: tuple[str, ...]
    items: tuple[DependencyInventoryItemSnapshot, ...]
    clean_state: DependencyCleanStateSnapshot | None

    @model_validator(mode="after")
    def _coordinates(self) -> Self:
        if any(item.target_filing_year != self.filing_year for item in self.items):
            raise ValueError("dependency inventory contains another filing year")
        if self.modelo_filter is not None and any(item.target_modelo != self.modelo_filter for item in self.items):
            raise ValueError("dependency inventory contains another target modelo")
        _validate_dependency_clean_state(self)
        return self


def _validate_dependency_clean_state(snapshot: ModeloDependencySnapshot) -> None:
    clean = snapshot.clean_state
    if snapshot.period_filter is None:
        if clean is not None:
            raise ValueError("unfiltered dependency inventory cannot contain private clean-state facts")
    elif (
        snapshot.period_filter.filing_year != snapshot.filing_year
        or snapshot.modelo_filter is None
        or clean is None
        or clean.target_modelo != snapshot.modelo_filter
        or clean.target_period != snapshot.period_filter
        or clean.target_filing_year != snapshot.filing_year
    ):
        raise ValueError("dependency clean state differs from its target")


class ModeloDependencyResult(BaseModel):
    """Private encrypted dependency operand."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    result_version: Literal[1] = 1
    profile_id: UUID
    snapshot: ModeloDependencySnapshot


class ModeloDependencyProjection(BaseModel):
    """Independent closed projection of authorized dependency facts."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    result_version: Literal[1] = 1
    profile_id: UUID
    snapshot: ModeloDependencySnapshot


def project_modelo_dependency_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only a successful no-effect result for the exact profile subject."""
    if type(result) is not ModeloDependencyResult:
        raise ValueError("invalid dependency result type")
    private = ModeloDependencyResult.model_validate(result.model_dump(mode="python"), strict=True)
    if (
        receipt.identity.definition_id != MODELO_DEPENDENCY_OPERATION_DEFINITION_ID
        or receipt.identity.subject_ref != profile_operation_subject(str(private.profile_id))
        or receipt.condition is not OperationTerminalCondition.SUCCEEDED
        or receipt.effect is not OperationEffect.NONE
    ):
        raise ValueError("dependency result differs from its terminal receipt")
    return ModeloDependencyProjection(profile_id=private.profile_id, snapshot=private.snapshot)


def dependency_access_periods(
    payload: ModeloDependencyRequest, operation: PinnedAuthorityOperation
) -> frozenset[Period]:
    """Cover the target and every possible source period from published authority."""
    if payload.period is None:
        return frozenset[Period]()
    if payload.modelo is None:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
    snapshot = operation.reading_snapshot(payload.modelo, filing_year=payload.filing_year, period=payload.period.code)
    requirements = cross_period_dependency_requirements(snapshot)
    return frozenset({payload.period.to_period(), *(item.period for item in requirements)})


def _require_dependency_profile_ports(ports: DependencyReadPorts, profile_id: str) -> None:
    repositories = ports.repositories
    if ports.bucket_id != profile_id or any(
        repository.bucket_id != profile_id
        for repository in (
            repositories.work_unit,
            repositories.calculation,
            repositories.filing,
            repositories.verification,
            repositories.transaction,
        )
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


def _declaration_revision(
    snapshot: RegistrySnapshot,
    *,
    modelo: str,
    period: Period,
    bucket_id: str,
    work_catalogue: WorkUnitCatalogue,
    ports: DependencyReadPorts,
    operation: PinnedAuthorityOperation,
) -> CalculationRevision | None:
    """The current calculation of the declaration these coordinates address, when one is kept.

    Its operator layer holds the figures the filer stated for earlier returns, so
    the dependency read judges an attested dependency exactly as verification does.
    """
    unit = work_catalogue.get(
        derive_work_unit_id(
            bucket_id=bucket_id,
            modelo=modelo,
            filing_year=period.filing_year,
            period=period,
            revision_id=snapshot.revision.id,
        )
    )
    if unit is None or unit.state is WorkUnitState.DESCARTADO or unit.current_calculation_revision_id is None:
        return None
    return ports.repositories.calculation.load(operation=operation).get(unit.current_calculation_revision_id)


class ModeloDependencyExecutor:
    """Evaluate canonical clean state without opening a new public authority."""

    def __init__(self, factory: DependencyReadPortsFactory) -> None:
        """Retain the host's exact-profile capability factory."""
        self._factory = factory

    def _capture(self, payload: ModeloDependencyRequest, operation: PinnedAuthorityOperation) -> ModeloDependencyResult:
        profile_id = str(payload.profile_id)
        ports = self._factory(bucket_id=profile_id, operation=operation)
        repositories = ports.repositories
        _require_dependency_profile_ports(ports, profile_id)
        inventory = cross_period_dependency_inventory(
            operation,
            filing_year=payload.filing_year,
            modelos=(payload.modelo,) if payload.modelo is not None else None,
        )
        clean_state = None
        if payload.period is not None and payload.modelo is not None:
            snapshot = operation.reading_snapshot(
                payload.modelo, filing_year=payload.filing_year, period=payload.period.code
            )
            work_catalogue = repositories.work_unit.load()
            declaration = _declaration_revision(
                snapshot,
                modelo=payload.modelo,
                period=payload.period.to_period(),
                bucket_id=profile_id,
                work_catalogue=work_catalogue,
                ports=ports,
                operation=operation,
            )
            # The modality is the one verification reads, at the close of the target's year.
            modelo_202_modality = derive_modelo_202_modality(
                ports.profile, effective_date=date(payload.filing_year, 12, 31), authority=operation
            ).modality
            attestations = operator_value_attestations(declaration)
            verdict = evaluate_cross_period_clean_state(
                snapshot,
                operation=operation,
                bucket_id=profile_id,
                observation_repository=repositories.observation,
                filing_repository=repositories.filing,
                calculation_repository=repositories.calculation,
                verification_repository=repositories.verification,
                justificante_repository=repositories.justificante,
                expected_member_sets=cross_period_expected_member_sets_from_profile(ports.profile),
                taxpayer_tax_id=ports.profile.tax_id,
                activity_start_date=ports.profile.activity_start_date,
                taxpayer_files_economic_activity=derive_taxpayer_files_economic_activity(
                    ports.profile, authority=operation
                ),
                m111_no_retenciones_periods=ports.m111_no_retenciones_periods,
                operator_value_attestations=attestations,
                work_catalogue=work_catalogue,
                modelo_202_modality=modelo_202_modality,
                modelo_202_instalment_resolver=modelo_202_instalment_resolver_for_snapshot(
                    snapshot,
                    bucket_id=profile_id,
                    stores=Modelo202ResolverStores(
                        observations=repositories.observation,
                        calculations=repositories.calculation,
                        work_units=repositories.work_unit,
                        transactions=repositories.transaction,
                    ),
                    activity_start_date=ports.profile.activity_start_date,
                    modality=modelo_202_modality,
                    operation=operation,
                ),
                set_aside_binding_ids=set_aside_binding_ids(
                    snapshot.revision, {} if declaration is None else declaration.casilla_values
                ),
            )
            allowed = dependency_access_periods(payload, operation)
            if verdict.bucket_id != profile_id or any(
                item.requirement.period not in allowed for item in verdict.dependencies
            ):
                raise ProfileAccessRefusedError(AccessDenialCode.PERIOD_DENIED)
            clean_state = DependencyCleanStateSnapshot.from_verdict(verdict)
        return ModeloDependencyResult(
            profile_id=payload.profile_id,
            snapshot=ModeloDependencySnapshot(
                filing_year=payload.filing_year,
                modelo_filter=payload.modelo,
                period_filter=payload.period,
                target_modelos=inventory.target_modelos,
                source_modelos=inventory.source_modelos,
                items=tuple(DependencyInventoryItemSnapshot.from_item(item) for item in inventory.items),
                clean_state=clean_state,
            ),
        )

    async def execute(
        self, request: OperationRequest[ModeloDependencyRequest], context: OperationExecutorContext
    ) -> str:
        """Capture and encrypt current facts with cancellation-complete ownership."""
        payload = request.payload
        if request.definition_id != MODELO_DEPENDENCY_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_DEPENDENCY_OPERATION_DEFINITION_ID)

        return await capture_read_result(
            context, partial(self._capture, payload, context.authority_operation), task_name="modelo-dependency-read"
        )


def build_modelo_dependency_definition(factory: DependencyReadPortsFactory) -> OperationDefinition:
    """Declare the registered read and its independent frontend projection."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_DEPENDENCY_OPERATION_DEFINITION_ID,
        request_type=ModeloDependencyRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloDependencyResult,
        executor_type=ModeloDependencyExecutor,
        build=lambda: ModeloDependencyExecutor(factory),
        capabilities=RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    )


def _resolve_dependency_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /, *, definition: OperationDefinition
) -> ResolvedOperationAccess:
    payload = require_access_request_profile_payload(
        request,
        definition_id=definition.definition_id,
        payload_type=ModeloDependencyRequest,
        access_profile_id=context.profile_id,
    )
    independent = payload.period is None
    admitted = context.admitted_request
    if admitted is not None and context.action in ADMISSION_REPLAY_ACTIONS:
        require_admitted_submission(admitted, profile_id=context.profile_id, definition_id=request.definition_id)
        if (
            admitted.period_independent != independent
            or (payload.period is not None and payload.period.to_period() not in admitted.periods)
            or (independent and admitted.periods)
        ):
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        periods = admitted.periods
    else:
        if context.authority_operation is None:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        periods = dependency_access_periods(payload, context.authority_operation)
    return bind_operation_access_profile(
        context,
        LIFECYCLE_WHOLE_PROFILE_REGISTERED_RESULT_TAX_VALUES_ACCESS
        if independent
        else LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
        profile_id=context.profile_id,
        definition_id=request.definition_id,
        periods=periods,
    )


def build_modelo_dependency_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Require every authority-derived source period before private inspection."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        return _resolve_dependency_access(request, context, definition=definition)

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloDependencyProjection,
        result_projector=project_modelo_dependency_result,
        access_resolver=resolve,
    )
