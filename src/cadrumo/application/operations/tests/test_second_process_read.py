"""A read handed to a second process is stored and published exactly as one run here."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import cast

import pytest
from pydantic import BaseModel

from ....core.hashing import sha256_hex
from ....core.identity.digest import ContentDigest
from ....core.operations import OperationEffect
from ..capabilities import (
    EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES,
    OperationCapabilities,
)
from ..models import CredentialFreeOperationRequest, OperationIdentity, OperationRequest
from ..operation_definition import OperationDefinition, build_single_phase_definition
from ..owner import OperationExecutorContext
from ..person_act_declaration import OperationPersonAct
from ..second_process_read import SecondProcessAnswer, execute_read, reads_elsewhere, reads_in_second_process
from ..subject_reference import OperationSubjectReferenceV1

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DEFINITION_ID = "test.read"


class _Payload(CredentialFreeOperationRequest):
    value: int


@reads_in_second_process
class _OptedIn:
    def __init__(self) -> None:
        self.ran = 0

    async def execute(self, request: OperationRequest[_Payload], context: OperationExecutorContext) -> str:
        self.ran += 1
        return "ran-here"


class _NotOptedIn(_OptedIn):
    """A subclass does not inherit its parent's opt-in."""


class _Events:
    def __init__(self) -> None:
        self.published: list[object] = []

    async def phase(self, phase_code: str) -> None:
        self.published.append(phase_code)

    async def effect(self, effect: OperationEffect) -> None:
        self.published.append(effect)


class _Operands:
    def __init__(self) -> None:
        self.stored: list[bytes] = []

    async def put_serialized(self, payload: bytes, *, written_at: datetime) -> ContentDigest:
        assert written_at.tzinfo is not None
        self.stored.append(payload)
        return sha256_hex(payload)


class _Reads:
    def __init__(self, answer: SecondProcessAnswer | None) -> None:
        self.answer = answer
        self.asked: list[OperationIdentity] = []

    async def read[RequestPayloadT: BaseModel](
        self, request: OperationRequest[RequestPayloadT], identity: OperationIdentity
    ) -> SecondProcessAnswer | None:
        self.asked.append(identity)
        return self.answer


def _definition(capabilities: OperationCapabilities, executor_type: type[_OptedIn] = _OptedIn) -> OperationDefinition:
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=_DEFINITION_ID,
        request_type=_Payload,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=_Payload,
        executor_type=executor_type,
        build=executor_type,
        capabilities=capabilities,
    )


class _Context:
    def __init__(self, operands: object) -> None:
        self.identity = OperationIdentity(
            operation_id="a" * 64, definition_id=_DEFINITION_ID, subject_ref="profile:active"
        )
        self.events = _Events()
        self.operands = operands


def _request() -> OperationRequest[_Payload]:
    return OperationRequest(definition_id=_DEFINITION_ID, subject_ref="profile:active", payload=_Payload(value=1))


def test_only_an_opted_in_executor_of_a_read_with_no_effect_reads_elsewhere() -> None:
    read = _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES)

    assert reads_elsewhere(read, _OptedIn())
    assert reads_elsewhere(_definition(RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES), _OptedIn())
    assert not reads_elsewhere(read, _NotOptedIn())
    assert not reads_elsewhere(_definition(RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES), _OptedIn())


def test_an_answer_is_stored_as_given_after_its_phases_and_before_its_effect() -> None:
    operands = _Operands()
    context = _Context(operands)
    executor = _OptedIn()
    reads = _Reads(SecondProcessAnswer(phases=("test.read",), result=b'{"value":1}'))

    reference = asyncio.run(
        execute_read(
            reads,
            _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES),
            executor,
            _request(),
            cast(OperationExecutorContext, context),
        )
    )

    assert reference == sha256_hex(b'{"value":1}')
    assert operands.stored == [b'{"value":1}']
    assert context.events.published == ["test.read", OperationEffect.NONE]
    assert executor.ran == 0
    assert [identity.definition_id for identity in reads.asked] == ["test.read"]


@pytest.mark.parametrize(
    ("reads", "executor", "operands", "asked"),
    [
        pytest.param(None, _OptedIn(), _Operands(), 0, id="no-second-process"),
        pytest.param(_Reads(None), _OptedIn(), _Operands(), 1, id="declined"),
        pytest.param(
            _Reads(SecondProcessAnswer(phases=(), result=b"{}")), _NotOptedIn(), _Operands(), 0, id="not-opted-in"
        ),
        pytest.param(
            _Reads(SecondProcessAnswer(phases=(), result=b"{}")), _OptedIn(), object(), 0, id="store-takes-no-bytes"
        ),
    ],
)
def test_a_read_the_second_process_does_not_answer_runs_here(
    reads: _Reads | None, executor: _OptedIn, operands: object, asked: int
) -> None:
    context = _Context(operands)

    result = asyncio.run(
        execute_read(
            reads,
            _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES),
            executor,
            _request(),
            cast(OperationExecutorContext, context),
        )
    )

    assert result == "ran-here"
    assert executor.ran == 1
    assert context.events.published == []
    assert (0 if reads is None else len(reads.asked)) == asked
