"""A definition taking a typed financial operand keeps a public error detail only for a no-effect refusal.

Its executor words those refusals without the operator's values; a failure, or
a refusal that may have written something, keeps the registered code alone.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import cast

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ....core.errors.hierarchy import InternalInvariantError
from ....core.operations import OperationEffect
from ...user_profile.access_errors import ProfileAccessRefusedError
from ..persistence.journal import OperationSecureReferenceStore
from ..registry import OperationRegistry
from ..supervisor_execution import _stored_error_detail

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_DEFINITION = "family.financial-apply"
_STORED = "sha256:" + "0" * 64


@dataclass(frozen=True)
class _Definition:
    public_error_detail: bool
    transient_financial_operand: object | None


@dataclass(frozen=True)
class _Registry:
    definition: _Definition

    def lookup(self, definition_id: str) -> _Definition:
        assert definition_id == _DEFINITION
        return self.definition


@dataclass
class _Operands:
    stored: list[BaseModel] = field(default_factory=list)

    async def put(self, detail: BaseModel, *, written_at: datetime) -> str:
        del written_at
        self.stored.append(detail)
        return _STORED


def _stored(definition: _Definition, error: Exception, effect: OperationEffect) -> tuple[object, _Operands]:
    operands = _Operands()
    stored = asyncio.run(
        _stored_error_detail(
            cast("OperationRegistry", _Registry(definition)),
            _DEFINITION,
            cast("OperationSecureReferenceStore", operands),
            error,
            effect=effect,
            written_at=datetime.fromtimestamp(0, UTC),
        )
    )
    return stored, operands


_FINANCIAL = _Definition(public_error_detail=True, transient_financial_operand=object())
_REFUSAL = ProfileAccessRefusedError(AccessDenialCode.PROFILE_LOCKED)


def test_a_financial_refusal_with_no_effect_keeps_its_detail() -> None:
    stored, operands = _stored(_FINANCIAL, _REFUSAL, OperationEffect.NONE)
    assert stored == _STORED
    assert len(operands.stored) == 1


@pytest.mark.parametrize("effect", [OperationEffect.UNKNOWN, OperationEffect.UPDATED])
def test_a_financial_refusal_that_may_have_written_keeps_its_code_alone(effect: OperationEffect) -> None:
    stored, operands = _stored(_FINANCIAL, _REFUSAL, effect)
    assert stored is None
    assert operands.stored == []


def test_a_financial_failure_keeps_its_code_alone() -> None:
    stored, operands = _stored(_FINANCIAL, InternalInvariantError("an invariant broke"), OperationEffect.NONE)
    assert stored is None
    assert operands.stored == []


def test_a_definition_without_a_financial_operand_keeps_a_failure_detail() -> None:
    plain = _Definition(public_error_detail=True, transient_financial_operand=None)
    stored, _operands = _stored(plain, _REFUSAL, OperationEffect.UNKNOWN)
    assert stored == _STORED
