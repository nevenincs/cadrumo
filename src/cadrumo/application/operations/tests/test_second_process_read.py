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
    OperationOwnedResource,
)
from ..models import CredentialFreeOperationRequest, OperationIdentity, OperationRequest
from ..operation_definition import OperationDefinition, build_single_phase_definition
from ..owner import OperationExecutorContext
from ..person_act_declaration import OperationPersonAct
from ..second_process_read import SecondProcessAnswer, execute_read, reads_elsewhere, reads_in_serving_process
from ..subject_reference import OperationSubjectReferenceV1

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DEFINITION_ID = "test.read"


class _Payload(CredentialFreeOperationRequest):
    value: int


class _Reader:
    def __init__(self) -> None:
        self.ran = 0

    async def execute(self, request: OperationRequest[_Payload], context: OperationExecutorContext) -> str:
        self.ran += 1
        return "ran-here"


@reads_in_serving_process
class _NeedsServingProcess(_Reader):
    """A read that uses what only the serving process holds."""


class _Inheritor(_NeedsServingProcess):
    """A subclass does not inherit its parent's mark."""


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
        self.beside_writes: list[bool] = []

    async def read[RequestPayloadT: BaseModel](
        self, request: OperationRequest[RequestPayloadT], identity: OperationIdentity, *, beside_writes: bool
    ) -> SecondProcessAnswer | None:
        self.asked.append(identity)
        self.beside_writes.append(beside_writes)
        return self.answer


def _definition(capabilities: OperationCapabilities, executor_type: type[_Reader] = _Reader) -> OperationDefinition:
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


def test_a_read_with_no_effect_reads_elsewhere_unless_its_executor_needs_the_serving_process() -> None:
    read = _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES)

    assert reads_elsewhere(read, _Reader())
    assert reads_elsewhere(_definition(RECORDED_IDEMPOTENT_JOURNALED_READ_CAPABILITIES), _Reader())
    assert reads_elsewhere(read, _Inheritor())
    assert not reads_elsewhere(read, _NeedsServingProcess())
    assert not reads_elsewhere(_definition(RECORDED_IDEMPOTENT_JOURNALED_UPDATE_CAPABILITIES), _Reader())


def test_a_read_that_owns_a_process_is_run_where_it_is_supervised() -> None:
    read = _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES)
    owning = read.model_copy(
        update={
            "capabilities": read.capabilities.model_copy(
                update={"owned_resources": frozenset({OperationOwnedResource.PROCESS})}
            )
        }
    )

    assert not reads_elsewhere(owning, _Reader())


def test_an_answer_is_stored_as_given_after_its_phases_and_before_its_effect() -> None:
    operands = _Operands()
    context = _Context(operands)
    executor = _Reader()
    reads = _Reads(SecondProcessAnswer(phases=("test.read",), declared_no_effect=True, result=b'{"value":1}'))

    reference = asyncio.run(
        execute_read(
            reads,
            _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES),
            executor,
            _request(),
            cast(OperationExecutorContext, context),
            beside_writes=True,
        )
    )

    assert reference == sha256_hex(b'{"value":1}')
    assert operands.stored == [b'{"value":1}']
    assert context.events.published == ["test.read", OperationEffect.NONE]
    assert executor.ran == 0
    assert [identity.definition_id for identity in reads.asked] == ["test.read"]
    assert reads.beside_writes == [True]


def test_an_answer_that_declared_no_effect_publishes_none() -> None:
    context = _Context(_Operands())
    reads = _Reads(SecondProcessAnswer(phases=("test.read",), declared_no_effect=False, result=b"{}"))

    asyncio.run(
        execute_read(
            reads,
            _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES),
            _Reader(),
            _request(),
            cast(OperationExecutorContext, context),
            beside_writes=False,
        )
    )

    assert context.events.published == ["test.read"]
    assert reads.beside_writes == [False]


@pytest.mark.parametrize(
    ("reads", "executor", "operands", "asked"),
    [
        pytest.param(None, _Reader(), _Operands(), 0, id="no-second-process"),
        pytest.param(_Reads(None), _Reader(), _Operands(), 1, id="declined"),
        pytest.param(
            _Reads(SecondProcessAnswer(phases=(), declared_no_effect=True, result=b"{}")),
            _NeedsServingProcess(),
            _Operands(),
            0,
            id="needs-serving-process",
        ),
        pytest.param(
            _Reads(SecondProcessAnswer(phases=(), declared_no_effect=True, result=b"{}")),
            _Reader(),
            object(),
            0,
            id="store-takes-no-bytes",
        ),
    ],
)
def test_a_read_the_second_process_does_not_answer_runs_here(
    reads: _Reads | None, executor: _Reader, operands: object, asked: int
) -> None:
    context = _Context(operands)

    result = asyncio.run(
        execute_read(
            reads,
            _definition(EPHEMERAL_CREDENTIAL_FREE_READ_CAPABILITIES),
            executor,
            _request(),
            cast(OperationExecutorContext, context),
            beside_writes=True,
        )
    )

    assert result == "ran-here"
    assert executor.ran == 1
    assert context.events.published == []
    assert (0 if reads is None else len(reads.asked)) == asked
