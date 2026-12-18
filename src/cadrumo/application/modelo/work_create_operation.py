"""Registered exact-profile creation or reuse of canonical Modelo work."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import AccessAction

from ...core.async_cleanup import await_cancellation_complete
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.registry.form_codes import form_for_role
from ...domain.contribuyente.ccaa import CCAA
from ...domain.contribuyente.tax_residence import parse_tax_region
from ...domain.modelos.codes import ModeloCodeText
from ..operations.access_resolution import (
    COMMITTING_LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
)
from ..operations.capabilities import RECORDED_COOPERATIVE_IDEMPOTENT_REQUEST_BOUND_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.error_detail import served_words_language
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import (
    OperationRequest,
    OperationTerminalReceipt,
    require_terminal_receipt_match,
    terminal_receipt_matches,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.public_period import PublicPeriod
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..overview.calendar_warnings import PROFILE_FIELD_WARNING_LOCALE_KEYS
from ..overview.status_report import build_filing_obligation_advisories
from ..user_profile.access_errors import ProfileAccessRefusedError
from ..user_profile.projections import record_to_values
from .metadata_projection import ModeloWorkMetadataSnapshot
from .profile_readiness_gate import (
    load_modelo_work_profile,
    open_schedule_facts_decided_by_period_operations,
    require_every_profile_fact_stated,
    require_existing_profile_baseline_ready_for_modelo_work,
    require_profile_ready_for_modelo_work,
    require_taxpayer_projection_facts_declared,
)
from .work_addressing import (
    ModeloWorkEnsureResult,
    ensure_modelo_work_unit_for_active_target,
    law_selected_revision_for_work_target,
)
from .work_create_policy import (
    guard_active_profile_foral_ccaa,
    modelo_work_create_applicability_refusal,
    modelo_work_create_refusal_locale_key,
)
from .work_lifecycle_ports import ActiveWorkLifecyclePortsFactory, WorkLifecyclePorts
from .work_profile import ModeloWorkProfile

MODELO_WORK_CREATE_OPERATION_DEFINITION_ID = "modelo.work.create"
MODELO_WORK_CREATE_APPLICABILITY_REFUSAL_CODE = "REFUSED_MODELO_WORK_CREATE_APPLICABILITY"
MODELO_WORK_CREATE_CEDED_REFUSAL_CODE = "REFUSED_MODELO_WORK_CREATE_CEDED"
_MODELO_WORK_CREATE_REFUSAL_CODES = frozenset(
    {MODELO_WORK_CREATE_APPLICABILITY_REFUSAL_CODE, MODELO_WORK_CREATE_CEDED_REFUSAL_CODE}
)
_NOT_APPLICABLE_WORDS_LOCALE_KEY = "application.modelo.errors.work_create_not_applicable"


class ModeloWorkCreateRequest(BaseModel):
    """Private, bounded work target and operator intent for one profile.

    ``actor`` is recorded as sent for a person's session. An automation's session is
    recorded under its own session label, whatever the request carries.

    ``allow_not_applicable`` creates the work although the profile's facts say
    the model does not apply to it; the result then says the check was bypassed.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    modelo: ModeloCodeText
    period: PublicPeriod
    revision_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    name: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    actor: Annotated[str, Field(min_length=1, max_length=128)]
    causante_ccaa: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    allow_not_applicable: bool = False


class ModeloWorkCreateSuccess(BaseModel):
    """Canonical writer return plus locale-neutral advisory identities."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["success"] = "success"
    unit: ModeloWorkMetadataSnapshot
    reused: bool
    name_applied: Annotated[str, Field(min_length=1, max_length=256)] | None
    applicability_guard_bypassed: bool
    advisory_keys: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...]

    @model_validator(mode="after")
    def _coherent_name(self) -> Self:
        if self.name_applied is not None and (not self.reused or self.name_applied != self.unit.name):
            raise ValueError("work create rename must describe the reused unit")
        return self


class ModeloWorkCreateRefusal(BaseModel):
    """Only the canonical refusal reason, and the words that say it, cross the refusal detail door.

    Under the applicability code ``reason`` is the profile's applicability
    reason; under the ceded code it is the locale key of the regional redirect
    for a tax another administration manages. ``refusal_words`` tell the filer why no declaration was created, in
    ``refusal_words_language``, the language the worker's catalogue renders,
    so a frontend shows them and words none of its own. The refusal names no
    next step: whether a modelo applies is the AEAT's rule, read from the
    profile, not a choice the filer makes here.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["refused"] = "refused"
    modelo: ModeloCodeText
    reason: Annotated[str, Field(min_length=1, max_length=2048)]
    refusal_words: Annotated[str, Field(min_length=1, max_length=4096)]
    refusal_words_language: OutputLanguage


def _work_create_refusal(modelo: str, reason: str) -> ModeloWorkCreateRefusal:
    """The applicability refusal of ``modelo``, worded in the language the worker's catalogue renders."""
    language = served_words_language()
    return ModeloWorkCreateRefusal(
        modelo=modelo,
        reason=reason,
        refusal_words=tr(_NOT_APPLICABLE_WORDS_LOCALE_KEY, locale=language.value, modelo=modelo, reason=reason),
        refusal_words_language=language,
    )


def _ceded_work_create_refusal(modelo: str, locale_key: str) -> ModeloWorkCreateRefusal:
    """The redirect of a modelo whose tax another administration manages, worded in the worker's language."""
    language = served_words_language()
    return ModeloWorkCreateRefusal(
        modelo=modelo,
        reason=locale_key,
        refusal_words=tr(locale_key, locale=language.value, modelo=modelo),
        refusal_words_language=language,
    )


@dataclass(frozen=True, slots=True)
class _PreparedRefusal:
    """A refusal settled before any write, with the code its detail is published under."""

    refusal_code: str
    refusal: ModeloWorkCreateRefusal


def modelo_work_create_effect(*, reused: bool, name_applied: str | None) -> OperationEffect:
    """Creating a unit, or renaming a reused one, writes; reusing it unchanged does not."""
    return OperationEffect.UPDATED if not reused or name_applied is not None else OperationEffect.NONE


def _require_outcome_for_profile_period(
    outcome: ModeloWorkCreateSuccess | ModeloWorkCreateRefusal,
    *,
    profile_id: UUID,
    period: PublicPeriod,
    message: str,
) -> None:
    """Refuse a success whose work unit belongs to another profile or period."""
    if isinstance(outcome, ModeloWorkCreateSuccess):
        unit = outcome.unit
        if unit.bucket_id != str(profile_id) or unit.period != period:
            raise ValueError(message)


class ModeloWorkCreateResult(BaseModel):
    """Encrypted private result addressed by either terminal condition."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    period: PublicPeriod
    outcome: Annotated[ModeloWorkCreateSuccess | ModeloWorkCreateRefusal, Field(discriminator="kind")]

    @model_validator(mode="after")
    def _bound_outcome(self) -> Self:
        _require_outcome_for_profile_period(
            self.outcome,
            profile_id=self.profile_id,
            period=self.period,
            message="work create result belongs to another profile or period",
        )
        return self


class ModeloWorkCreateProjection(BaseModel):
    """Explicit public fields released only by the terminal projector."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    result_version: Literal[1] = 1
    profile_id: UUID
    period: PublicPeriod
    outcome: Annotated[ModeloWorkCreateSuccess | ModeloWorkCreateRefusal, Field(discriminator="kind")]

    @model_validator(mode="after")
    def _bound_outcome(self) -> Self:
        _require_outcome_for_profile_period(
            self.outcome,
            profile_id=self.profile_id,
            period=self.period,
            message="work create projection belongs to another profile or period",
        )
        return self


def project_modelo_work_create_result(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
    """Release only a result matching the recorded terminal condition and effect."""
    if (
        type(result) is not ModeloWorkCreateResult
        or receipt.identity.definition_id != MODELO_WORK_CREATE_OPERATION_DEFINITION_ID
    ):
        raise ValueError("invalid work create result identity")
    private = ModeloWorkCreateResult.model_validate(result.model_dump(mode="python"), strict=True)
    subject_ref = profile_operation_subject(str(private.profile_id))
    if receipt.identity.subject_ref != subject_ref:
        raise ValueError("work create result belongs to another subject")
    outcome = private.outcome
    if isinstance(outcome, ModeloWorkCreateRefusal):
        if (
            not terminal_receipt_matches(
                receipt,
                definition_id=MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
                subject_ref=subject_ref,
                condition=OperationTerminalCondition.REFUSED,
                effect=OperationEffect.NONE,
            )
            or receipt.refusal_ref not in _MODELO_WORK_CREATE_REFUSAL_CODES
            or receipt.refusal_detail_ref is None
        ):
            raise ValueError("work create refusal has an incompatible terminal receipt")
    else:
        require_terminal_receipt_match(
            receipt,
            definition_id=MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
            subject_ref=subject_ref,
            condition=OperationTerminalCondition.SUCCEEDED,
            effect=modelo_work_create_effect(reused=outcome.reused, name_applied=outcome.name_applied),
            message="work create success has an incompatible terminal receipt",
        )
    return ModeloWorkCreateProjection(profile_id=private.profile_id, period=private.period, outcome=outcome)


def _bound_ports(factory: ActiveWorkLifecyclePortsFactory, profile_id: str) -> WorkLifecyclePorts:
    ports = factory()
    if ports.work_unit_repository.bucket_id != profile_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return ports


class ModeloWorkCreateExecutor:
    """Use the existing readiness, selector, and atomic work writer in custody."""

    def __init__(
        self,
        factory: ActiveWorkLifecyclePortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain composition's active-profile lifecycle factory."""
        self._factory = factory
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self, request: OperationRequest[ModeloWorkCreateRequest], context: OperationExecutorContext
    ) -> str | OperationRefusalEvidence:
        """Store a private success or bounded applicability refusal operand."""
        payload = request.payload
        profile_id = str(payload.profile_id)
        if request.definition_id != MODELO_WORK_CREATE_OPERATION_DEFINITION_ID:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(MODELO_WORK_CREATE_OPERATION_DEFINITION_ID)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=payload.actor)
        operation = context.authority_operation
        period = payload.period.to_period()

        def prepare() -> _PreparedRefusal | tuple[WorkLifecyclePorts, ModeloWorkProfile, CCAA | None, tuple[str, ...]]:
            # A foral causante levies under its own concierto or convenio, whatever the modelo:
            # that route is named before any other refusal.
            causante = (
                parse_tax_region(payload.causante_ccaa, authority=operation)
                if payload.causante_ccaa is not None
                else None
            )
            # Another administration's tax is redirected before any gate that depends on the profile.
            locale_key = modelo_work_create_refusal_locale_key(payload.modelo, authority=operation)
            if locale_key is not None:
                return _PreparedRefusal(
                    MODELO_WORK_CREATE_CEDED_REFUSAL_CODE, _ceded_work_create_refusal(payload.modelo, locale_key)
                )
            ports = _bound_ports(self._factory, profile_id)
            profile = load_modelo_work_profile(
                bucket_id=profile_id, profile_decode_context=operation.profile_decode_context()
            )
            if profile is None or profile.record.profile_id != profile_id:
                raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
            guard_active_profile_foral_ccaa(profile.record, authority=operation)
            revision = law_selected_revision_for_work_target(
                modelo=payload.modelo,
                filing_year=period.filing_year,
                period=period,
                requested_revision_id=payload.revision_id,
                operation=operation,
            )
            # Every fact the gates below would ask one layer at a time, in one refusal.
            require_every_profile_fact_stated(
                record=profile.record,
                bucket_id=profile_id,
                modelo=payload.modelo,
                filing_year=period.filing_year,
                period=period,
                revision_id=revision,
                enforce_applicability=not payload.allow_not_applicable,
                operation=operation,
                profile_decode_context=profile.profile_decode_context,
                for_filing=False,
            )
            require_taxpayer_projection_facts_declared(
                record=profile.record,
                modelo=payload.modelo,
                filing_year=period.filing_year,
                period=period,
                operation=operation,
            )
            applicability = modelo_work_create_applicability_refusal(
                payload.modelo,
                period=period,
                allow_not_applicable=payload.allow_not_applicable,
                record=profile.record,
                operation=operation,
            )
            if applicability is not None:
                return _PreparedRefusal(
                    MODELO_WORK_CREATE_APPLICABILITY_REFUSAL_CODE,
                    _work_create_refusal(applicability.modelo, applicability.reason),
                )
            require_existing_profile_baseline_ready_for_modelo_work(
                bucket_id=profile_id,
                modelo=payload.modelo,
                filing_year=period.filing_year,
                period=period,
                enforce_applicability=not payload.allow_not_applicable,
                profile_decode_context=operation.profile_decode_context(),
                operation=operation,
                profile=profile,
                for_filing=False,
            )
            require_profile_ready_for_modelo_work(
                bucket_id=profile_id,
                modelo=payload.modelo,
                revision_id=revision,
                filing_year=period.filing_year,
                period=period,
                enforce_applicability=not payload.allow_not_applicable,
                profile_decode_context=operation.profile_decode_context(),
                operation=operation,
                profile=profile,
                for_filing=False,
            )
            advisory_keys = (
                build_filing_obligation_advisories(
                    record_to_values(profile.record, schema=operation.profile_schema()),
                    filing_year=period.filing_year,
                    operation=operation,
                )
                if payload.modelo == form_for_role("renta.annual", authority=operation)
                else ()
            )
            open_schedule_facts = open_schedule_facts_decided_by_period_operations(
                record=profile.record,
                modelo=payload.modelo,
                revision_id=revision,
                period=period,
                operation=operation,
            )
            advisory_keys = (
                *advisory_keys,
                *(
                    PROFILE_FIELD_WARNING_LOCALE_KEYS[fact]
                    for fact in open_schedule_facts
                    if fact in PROFILE_FIELD_WARNING_LOCALE_KEYS
                ),
            )
            return ports, profile, causante, advisory_keys

        async def publish() -> str | OperationRefusalEvidence:
            async with context.cancellation.irreversible_section():
                prepared = await asyncio.to_thread(prepare)
                if isinstance(prepared, _PreparedRefusal):
                    detail = ModeloWorkCreateResult(
                        profile_id=payload.profile_id, period=payload.period, outcome=prepared.refusal
                    )
                    reference = await context.operands.put(detail, written_at=now())
                    await context.events.effect(OperationEffect.NONE)
                    return OperationRefusalEvidence(refusal_code=prepared.refusal_code, detail_ref=reference)
                ports, profile, causante, advisory_keys = prepared
                await context.events.effect(OperationEffect.UNKNOWN)

                def ensure() -> ModeloWorkEnsureResult:
                    return ensure_modelo_work_unit_for_active_target(
                        bucket_id=profile_id,
                        modelo=payload.modelo,
                        filing_year=period.filing_year,
                        period=period,
                        registry_revision_id=payload.revision_id,
                        name=payload.name,
                        actor=actor,
                        causante_ccaa=causante,
                        enforce_applicability=not payload.allow_not_applicable,
                        catalogue=ports.work_unit_repository.load(),
                        ports=ports,
                        operation=operation,
                        profile=profile,
                    )

                ensured = await asyncio.to_thread(ensure)
                await context.events.effect(
                    modelo_work_create_effect(reused=ensured.reused, name_applied=ensured.name_applied)
                )
                unit = ensured.work_unit
                if unit.bucket_id != profile_id or unit.period != period:
                    raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
                outcome = ModeloWorkCreateSuccess(
                    unit=ModeloWorkMetadataSnapshot.from_work_unit(unit),
                    reused=ensured.reused,
                    name_applied=ensured.name_applied,
                    applicability_guard_bypassed=payload.allow_not_applicable,
                    advisory_keys=advisory_keys,
                )
                return await context.operands.put(
                    ModeloWorkCreateResult(profile_id=payload.profile_id, period=payload.period, outcome=outcome),
                    written_at=now(),
                )

        return await await_cancellation_complete(publish(), task_name="modelo-work-create-publication")


def build_modelo_work_create_definition(
    factory: ActiveWorkLifecyclePortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare secure-reference create intent and its two bounded refusal detail codes."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=MODELO_WORK_CREATE_OPERATION_DEFINITION_ID,
        request_type=ModeloWorkCreateRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=ModeloWorkCreateResult,
        executor_type=ModeloWorkCreateExecutor,
        build=lambda: ModeloWorkCreateExecutor(factory, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_COOPERATIVE_IDEMPOTENT_REQUEST_BOUND_SECURE_INPUT_UPDATE_CAPABILITIES,
        refusal_detail_codes=_MODELO_WORK_CREATE_REFUSAL_CODES,
        public_error_detail=True,
    )


def build_modelo_work_create_registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
    """Authorize only the requested profile period and explicit COMMIT."""

    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        payload = require_access_request_profile_payload(
            request,
            definition_id=definition.definition_id,
            payload_type=ModeloWorkCreateRequest,
            access_profile_id=context.profile_id,
        )
        period = payload.period.to_period()
        _require_work_create_admission(request, context, period)
        return bind_operation_access_profile(
            context,
            COMMITTING_LIFECYCLE_SELECTED_PERIODS_REGISTERED_RESULT_TAX_VALUES_ACCESS,
            profile_id=context.profile_id,
            definition_id=request.definition_id,
            periods=frozenset({period}),
        )

    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=ModeloWorkCreateProjection,
        result_projector=project_modelo_work_create_result,
        access_resolver=resolve,
    )


def _require_work_create_admission(
    request: OperationRequest[BaseModel],
    context: OperationAccessContext,
    period: Period,
) -> None:
    admitted = context.admitted_request
    if (
        admitted is not None
        and context.action
        in {
            AccessAction.OBSERVE,
            AccessAction.RESULT,
            AccessAction.COMMIT,
            AccessAction.CANCEL,
            AccessAction.DETACH,
        }
        and (
            admitted.profile_id != context.profile_id
            or admitted.definition_id != request.definition_id
            or admitted.action is not AccessAction.SUBMIT
            or admitted.period_independent
            or admitted.periods != frozenset({period})
        )
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
