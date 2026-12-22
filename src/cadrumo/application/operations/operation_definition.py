"""Canonical operation definition and executor-factory contracts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import TypeIs

from pydantic import BaseModel, Field, field_validator, model_validator

from ...core.auth_provider import AuthProviderKind
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.operations import OperationDeadline, OperationDurability, OperationEffect, OperationInteractionKind
from ..operator_actions.models import ActionReference
from .capabilities import OperationCapabilities, OperationRequestStoragePolicy
from .events import OperationEventCode
from .financial_operand_contract import (
    CredentialFreeFinancialOperationRequest,
    OperationTransientFinancialOperandDeclarationV1,
)
from .models import CredentialFreeOperationRequest, OperationDefinitionId, OperationFailureErrorCode
from .owner import OperationExecutor, OperationResumableExecutor
from .person_act_declaration import OperationPersonAct
from .refusal_evidence import validate_refusal_code
from .registry_schema_validation import strict_model_json_schema, validate_credential_free_schema
from .secret_submission import OperationEphemeralSecretDeclaration
from .subject_reference import OperationSubjectReferenceV1, require_declared_subject_path


def _is_operation_executor(executor: object) -> TypeIs[OperationExecutor[BaseModel]]:
    """Report whether a built executor structurally implements the executor contract."""
    return isinstance(executor, OperationExecutor)


class OperationExecutorFactory(BaseModel):
    """Non-effectful descriptor binding an executor class to its request type."""

    model_config = STRICT_FROZEN_CONFIG

    request_type: type[BaseModel]
    executor_type: type[object]
    build: Callable[[], object]

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_executor_type(self) -> OperationExecutorFactory:
        if not issubclass(self.executor_type, OperationExecutor):
            raise ValueError("operation executor type must structurally implement OperationExecutor")
        return self

    def create(self) -> OperationExecutor[BaseModel]:
        """Construct and validate the declared executor without running it."""
        executor = self.build()
        if not isinstance(executor, self.executor_type) or not _is_operation_executor(executor):
            raise TypeError("operation executor factory returned an undeclared or invalid executor")
        return executor


class OperationDefinition(BaseModel):
    """Complete generic contract registered for one operation type."""

    model_config = STRICT_FROZEN_CONFIG

    definition_id: OperationDefinitionId
    request_type: type[BaseModel]
    subject_reference: OperationSubjectReferenceV1
    result_type: type[BaseModel] | None
    executor_factory: OperationExecutorFactory
    phase_codes: tuple[OperationEventCode, ...] = Field(min_length=1)
    interaction_kinds: frozenset[OperationInteractionKind]
    capabilities: OperationCapabilities
    reconciliation_policy: OperationReconciliationPolicy
    #: Whose act the operation is. Required, so an operation cannot register
    #: as open to every session merely by not saying it is the person's.
    person_act: OperationPersonAct
    action_reference: ActionReference | None = None
    ephemeral_secret: OperationEphemeralSecretDeclaration | None = None
    transient_financial_operand: OperationTransientFinancialOperandDeclarationV1 | None = None
    refusal_detail_codes: frozenset[OperationFailureErrorCode] = frozenset()
    #: The AEAT sign-in providers a run may start when the profile holds no
    #: session they can reuse: the profile's configured one signs in, so a
    #: Cl@ve Movil sign-in asks the person to approve it on the phone. Empty
    #: for an operation that never signs in to AEAT.
    aeat_sign_in: frozenset[AuthProviderKind] = frozenset()
    #: Whether a refused or failed executor's bounded public error detail is
    #: recorded for its frontend. Opt-in: an operation whose refusals may
    #: quote what the operator typed -- a mistyped secret, say -- keeps the
    #: registered code alone, as every operation did before. A definition
    #: taking a typed financial operand keeps a detail only for a registered
    #: refusal settled with no effect, which its executor words without the
    #: operator's values.
    public_error_detail: bool = False
    #: How long an executor that cannot be cancelled may run before the
    #: supervisor stops renewing its owner lease and settles the operation as
    #: interrupted, effect unknown. Without it a hung executor renews its lease
    #: for ever and its subject stays held. ``None`` leaves the run unbounded.
    stall_bound: timedelta | None = Field(default=None, gt=timedelta())

    @field_validator("phase_codes")
    @classmethod
    @pydantic_validation_boundary
    def _canonical_phase_codes(cls, value: tuple[OperationEventCode, ...]) -> tuple[OperationEventCode, ...]:
        if len(set(value)) != len(value):
            raise ValueError("operation definition phase codes must be unique")
        return tuple(sorted(value))

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_factory_request_type(self) -> OperationDefinition:
        self._validate_refusal_evidence_declaration()
        self._validate_factory_request_binding()
        require_declared_subject_path(self.request_type, self.subject_reference)
        self._validate_request_storage()
        self._validate_ephemeral_secret()
        self._validate_person_act()
        self._validate_typed_financial_operand()
        self._validate_owner_loss_effect()
        self._validate_checkpoint_reconciliation()
        self._validate_stall_bound()
        return self

    def _validate_stall_bound(self) -> None:
        if self.stall_bound is not None and self.capabilities.deadline is not OperationDeadline.ABSENT:
            raise ValueError("a stall bound belongs to an operation that declares no aggregate deadline")

    def _validate_refusal_evidence_declaration(self) -> None:
        if self.refusal_detail_codes and self.result_type is None:
            raise ValueError("refusal evidence requires a declared result model")
        for code in self.refusal_detail_codes:
            validate_refusal_code(code)

    def _validate_factory_request_binding(self) -> None:
        if self.executor_factory.request_type is not self.request_type:
            raise ValueError("operation executor factory request type must match the definition request type")

    def _validate_owner_loss_effect(self) -> None:
        if (
            self.capabilities.durability is not OperationDurability.EPHEMERAL
            and OperationEffect.UNKNOWN not in self.capabilities.permitted_effects
        ):
            raise ValueError("operation definition must permit unknown effect for owner-loss reconciliation")

    def _validate_checkpoint_reconciliation(self) -> None:
        if self.reconciliation_policy is not OperationReconciliationPolicy.RESUME_FROM_CHECKPOINT:
            return
        if self.capabilities.durability is not OperationDurability.RESUMABLE:
            raise ValueError("checkpoint reconciliation requires resumable durability")
        if not self.interaction_kinds:
            raise ValueError("checkpoint reconciliation requires a declared interaction checkpoint")
        if not issubclass(self.executor_factory.executor_type, OperationResumableExecutor):
            raise ValueError("checkpoint reconciliation requires a resumable executor")

    def _validate_request_storage(self) -> None:
        if self.capabilities.request_storage is not OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL:
            return
        if not issubclass(self.request_type, CredentialFreeOperationRequest):
            raise ValueError(
                "credential-free journal request type must explicitly inherit CredentialFreeOperationRequest"
            )
        schema = strict_model_json_schema(self.request_type)
        validate_credential_free_schema(schema)

    def _validate_ephemeral_secret(self) -> None:
        if self.ephemeral_secret is None:
            return
        if self.capabilities.durability is not OperationDurability.RECORDED:
            raise ValueError("ephemeral secret operations require recorded durability")
        if self.reconciliation_policy is not OperationReconciliationPolicy.INTERRUPT:
            raise ValueError("ephemeral secret operations cannot resume after owner loss")
        if OperationEffect.NONE not in self.capabilities.permitted_effects:
            raise ValueError("ephemeral secret operations must permit a pre-entry none effect")

    def _validate_person_act(self) -> None:
        if self.ephemeral_secret is not None and self.person_act is OperationPersonAct.NONE:
            raise ValueError("an operation that takes an ephemeral secret is the person's act")

    def _validate_typed_financial_operand(self) -> None:
        if self.transient_financial_operand is None:
            return
        if not issubclass(self.request_type, CredentialFreeFinancialOperationRequest):
            raise ValueError("typed financial operation requires its amount-free baseline request")
        if self.ephemeral_secret is not None:
            raise ValueError("typed financial custody cannot share another input protocol")
        if (
            self.capabilities.durability is not OperationDurability.RECORDED
            or self.reconciliation_policy is not OperationReconciliationPolicy.INTERRUPT
            or self.capabilities.request_storage is not OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL
            or OperationEffect.NONE not in self.capabilities.permitted_effects
            or OperationEffect.UNKNOWN not in self.capabilities.permitted_effects
        ):
            raise ValueError("typed financial custody requires amount-free recorded requests")


# The enum lives in the registry's central contract module. Resolving it here
# happens after the model class exists; registry imports this module after
# defining the enum and completes any deferred Pydantic fields before use.
from .registry import OperationReconciliationPolicy  # noqa: E402

OperationDefinition.model_rebuild(_types_namespace=globals())


def build_single_phase_definition(
    *,
    definition_id: str,
    request_type: type[BaseModel],
    subject_reference: OperationSubjectReferenceV1,
    result_type: type[BaseModel] | None,
    executor_type: type[object],
    build: Callable[[], object],
    capabilities: OperationCapabilities,
    person_act: OperationPersonAct,
    action_reference: ActionReference | None = None,
    ephemeral_secret: OperationEphemeralSecretDeclaration | None = None,
    refusal_detail_codes: frozenset[OperationFailureErrorCode] = frozenset(),
    public_error_detail: bool = False,
    transient_financial_operand: OperationTransientFinancialOperandDeclarationV1 | None = None,
    stall_bound: timedelta | None = None,
) -> OperationDefinition:
    """Declare ``definition_id`` as its own sole phase: no interactions, interrupted on owner loss."""
    return OperationDefinition(
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=subject_reference,
        result_type=result_type,
        executor_factory=OperationExecutorFactory(
            request_type=request_type,
            executor_type=executor_type,
            build=build,
        ),
        phase_codes=(definition_id,),
        interaction_kinds=frozenset(),
        capabilities=capabilities,
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        person_act=person_act,
        action_reference=action_reference,
        ephemeral_secret=ephemeral_secret,
        transient_financial_operand=transient_financial_operand,
        refusal_detail_codes=refusal_detail_codes,
        public_error_detail=public_error_detail,
        stall_bound=stall_bound,
    )


def build_profile_single_phase_definition(
    *,
    definition_id: str,
    request_type: type[BaseModel],
    result_type: type[BaseModel],
    executor_type: type[object],
    build: Callable[[], object],
    capabilities: OperationCapabilities,
) -> OperationDefinition:
    """Declare a single-phase operation on the request's profile that is no person's act."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=result_type,
        executor_type=executor_type,
        build=build,
        capabilities=capabilities,
    )


__all__ = [
    "OperationDefinition",
    "OperationExecutorFactory",
    "build_profile_single_phase_definition",
    "build_single_phase_definition",
]
