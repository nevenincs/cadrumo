"""A single-phase definition names itself as its only phase and is interrupted on owner loss."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import BaseModel, ValidationError

from ....core.models import STRICT_FROZEN_CONFIG
from ..capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operation_definition import OperationDefinition, build_single_phase_definition
from ..owner import OperationExecutorContext
from ..person_act_declaration import OperationPersonAct
from ..registry import OperationReconciliationPolicy
from ..secret_submission import OperationEphemeralSecretDeclaration
from ..subject_reference import OperationSubjectReferenceV1

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DEFINITION_ID = "test.single-phase"
_INPUT_KIND = "test.document"
"""The kind of one-use input the planted secret operation takes; it names a channel and holds no secret."""


class _Request(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    name: str


class _Result(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    name: str


class _Executor:
    async def execute(self, request: object, context: OperationExecutorContext) -> str | None:
        del request, context
        return None


def _definition(*, executor: object | None = None, public_error_detail: bool = False) -> OperationDefinition:
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=_DEFINITION_ID,
        request_type=_Request,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=_Result,
        executor_type=_Executor,
        build=(lambda: executor) if executor is not None else _Executor,
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        public_error_detail=public_error_detail,
    )


def test_definition_declares_its_own_id_as_the_sole_phase() -> None:
    definition = _definition()

    assert definition.definition_id == _DEFINITION_ID
    assert definition.phase_codes == (_DEFINITION_ID,)
    assert definition.interaction_kinds == frozenset()
    assert definition.reconciliation_policy is OperationReconciliationPolicy.INTERRUPT
    assert definition.capabilities is RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
    assert definition.request_type is _Request
    assert definition.result_type is _Result


def test_definition_builds_the_declared_executor_and_nothing_else() -> None:
    executor = _Executor()

    assert _definition(executor=executor).executor_factory.create() is executor
    with pytest.raises(TypeError):
        _definition(executor=object()).executor_factory.create()


def test_optional_declarations_default_closed_and_pass_through_when_given() -> None:
    assert _definition().public_error_detail is False
    assert _definition(public_error_detail=True).public_error_detail is True


def test_definition_refuses_an_unregistered_error_detail_declaration_without_a_result_model() -> None:
    with pytest.raises(ValidationError):
        build_single_phase_definition(
            person_act=OperationPersonAct.NONE,
            definition_id=_DEFINITION_ID,
            request_type=_Request,
            subject_reference=OperationSubjectReferenceV1.profile(),
            result_type=None,
            executor_type=_Executor,
            build=_Executor,
            capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
            refusal_detail_codes=frozenset({"REFUSED_TEST"}),
        )


def test_a_definition_that_does_not_say_whose_act_it_is_cannot_be_built() -> None:
    """Without the declaration the operation fails to register instead of opening to every session."""
    declared = _definition()
    fields = {name: getattr(declared, name) for name in OperationDefinition.model_fields if name != "person_act"}
    with pytest.raises(ValidationError, match="person_act"):
        OperationDefinition(**fields)


def test_an_operation_that_takes_an_ephemeral_secret_cannot_be_declared_open() -> None:
    secret = OperationEphemeralSecretDeclaration(secret_kind=_INPUT_KIND, lifetime=timedelta(minutes=1))
    with pytest.raises(ValidationError, match="person's act"):
        build_single_phase_definition(
            person_act=OperationPersonAct.NONE,
            definition_id=_DEFINITION_ID,
            request_type=_Request,
            subject_reference=OperationSubjectReferenceV1.profile(),
            result_type=_Result,
            executor_type=_Executor,
            build=_Executor,
            capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
            ephemeral_secret=secret,
        )
    declared = build_single_phase_definition(
        person_act=OperationPersonAct.PERSONS,
        definition_id=_DEFINITION_ID,
        request_type=_Request,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=_Result,
        executor_type=_Executor,
        build=_Executor,
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        ephemeral_secret=secret,
    )
    assert declared.person_act is OperationPersonAct.PERSONS
