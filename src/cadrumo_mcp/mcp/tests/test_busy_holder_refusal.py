"""An agent refused for a busy subject is told which operation holds it, to report to the person."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.contracts import RefusalCode
from cadrumo_client.transport.frontend_client_contracts import (
    CustodyRecoveringEffectUnknownError,
    CustodyRecoveringError,
    FrontendRefusedError,
)

from ..protocol_contract import refusal_code, refusal_facts

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_HOLDER = "cd" * 32


_STARTED = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
_RELEASED = datetime(2001, 2, 3, 4, 20, 6, tzinfo=UTC)


def test_a_busy_refusal_names_its_holder_to_the_agent() -> None:
    refused = FrontendRefusedError(AccessDenialCode.SUBJECT_BUSY.value, holder_operation_id=_HOLDER)

    assert refusal_facts(refused) == {
        "holder_operation_id": _HOLDER,
        "message_key": "errors.refused.profile_access_subject_busy",
    }


def test_a_busy_refusal_tells_the_agent_when_its_holder_began_and_frees_the_subject() -> None:
    refused = FrontendRefusedError(
        AccessDenialCode.SUBJECT_BUSY.value,
        holder_operation_id=_HOLDER,
        holder_started_at=_STARTED,
        holder_releases_by=_RELEASED,
    )

    assert refusal_facts(refused) == {
        "holder_operation_id": _HOLDER,
        "holder_started_at": "2001-02-03T04:05:06+00:00",
        "holder_releases_by": "2001-02-03T04:20:06+00:00",
        "message_key": "errors.refused.refused_runtime_subject_busy_bound",
    }


def test_a_busy_refusal_without_a_release_bound_keys_the_holder_sentence() -> None:
    refused = FrontendRefusedError(
        AccessDenialCode.SUBJECT_BUSY.value, holder_operation_id=_HOLDER, holder_started_at=_STARTED
    )

    assert refusal_facts(refused) == {
        "holder_operation_id": _HOLDER,
        "holder_started_at": "2001-02-03T04:05:06+00:00",
        "message_key": "errors.refused.refused_runtime_subject_busy_holder",
    }


def test_a_timeout_carries_its_sentence_key() -> None:
    refused = FrontendRefusedError(RefusalCode.TIMEOUT.value)

    assert refusal_facts(refused) == {"message_key": "errors.refused.refused_runtime_timeout"}


def test_a_refusal_without_a_holder_adds_nothing() -> None:
    assert refusal_facts(FrontendRefusedError(AccessDenialCode.OPERATION_DENIED.value)) == {}


def test_a_change_the_lost_worker_was_serving_tells_the_agent_its_effect_is_unknown() -> None:
    refused = CustodyRecoveringEffectUnknownError(remaining_seconds=90, operation_id=_HOLDER)

    assert refusal_code(refused) == AccessDenialCode.CUSTODY_RECOVERING.value
    assert refusal_facts(refused) == {"effect": "unknown", "operation_id": _HOLDER}
    assert refusal_facts(CustodyRecoveringEffectUnknownError(remaining_seconds=None, operation_id=None)) == {
        "effect": "unknown"
    }
    # A session refused before anything reached the worker has nothing unknown to report.
    assert refusal_facts(CustodyRecoveringError(remaining_seconds=90)) == {}
