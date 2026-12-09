"""An access decision is one typed bounded record, and an outside agent cannot tell refused keys apart."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from cadrumo.core.hashing import canonical_json_bytes
from cadrumo_client.contracts.access_refusals import (
    AccessDecisionKind,
    AccessDecisionRecord,
    AccessDenialCode,
    AccessDenied,
    DoorAnswer,
    KeyVerificationOutcome,
    ServiceTreeOrigin,
    door_answer,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


_REFUSED_KEYS = (
    KeyVerificationOutcome.KEY_ABSENT,
    KeyVerificationOutcome.KEY_REMOVED,
    KeyVerificationOutcome.KEY_MISMATCH,
    KeyVerificationOutcome.KEY_EXPIRED,
)


def test_absent_removed_wrong_secret_and_expired_keys_get_one_and_the_same_answer() -> None:
    answers = {door_answer(outcome) for outcome in _REFUSED_KEYS}
    assert answers == {DoorAnswer.UNAUTHORIZED}


@pytest.mark.parametrize("outcome", [member for member in KeyVerificationOutcome if member.denial is not None])
def test_every_refused_key_is_unauthorized_and_only_a_verified_key_is_admitted(
    outcome: KeyVerificationOutcome,
) -> None:
    assert door_answer(outcome) is DoorAnswer.UNAUTHORIZED
    assert door_answer(KeyVerificationOutcome.VERIFIED) is DoorAnswer.ADMITTED


def test_each_outcome_records_its_own_typed_refusal() -> None:
    assert {outcome: outcome.denial for outcome in KeyVerificationOutcome} == {
        KeyVerificationOutcome.VERIFIED: None,
        KeyVerificationOutcome.KEY_ABSENT: AccessDenialCode.KEY_INACTIVE,
        KeyVerificationOutcome.KEY_REMOVED: AccessDenialCode.KEY_INACTIVE,
        KeyVerificationOutcome.KEY_MISMATCH: AccessDenialCode.KEY_INACTIVE,
        KeyVerificationOutcome.KEY_EXPIRED: AccessDenialCode.KEY_EXPIRED,
        KeyVerificationOutcome.CLOCK_UNTRUSTED: AccessDenialCode.CLOCK_UNTRUSTED,
        KeyVerificationOutcome.KEY_STORE_UNAVAILABLE: AccessDenialCode.KEY_STORE_UNAVAILABLE,
    }


@pytest.mark.parametrize("code", ["door_unavailable", "door_switched_off", "clock_untrusted", "key_store_unavailable"])
def test_each_new_denial_crosses_the_wire_as_a_refusal(code: str) -> None:
    denied = AccessDenied.model_validate_json(json.dumps({"outcome": "denied", "code": code}))
    assert denied.code.value == code
    assert AccessDenied.model_validate_json(canonical_json_bytes(denied.model_dump(mode="json"))) == denied


_GATE = {"door_live": True, "switch_on": True, "clock": "trusted", "key_store": "available"}


_FIRST_AT = datetime.now(UTC).replace(microsecond=0)


def _instant(offset: timedelta = timedelta()) -> str:
    """An instant as a record states it on the wire: whole seconds in UTC, ``offset`` from the first sighting."""
    return (_FIRST_AT + offset).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(**members: Any) -> dict[str, Any]:
    return {"first_at": _instant(), "last_at": _instant(), **members}


_KEY_ID = str(uuid4())
_SESSION_ID = str(uuid4())
_PROFILE_ID = str(uuid4())

_RECORDS = (
    _record(kind="key_verification", key_outcome="verified", key_id=_KEY_ID, gate=_GATE, source_address="10.0.0.7"),
    _record(
        kind="key_verification",
        key_outcome="key_absent",
        code="key_inactive",
        gate=_GATE,
        source_address="2001:db8::/64",
        count=40,
        last_at=_instant(timedelta(seconds=9)),
    ),
    _record(kind="key_verification", key_outcome="key_mismatch", code="key_inactive", key_id=_KEY_ID, gate=_GATE),
    _record(
        kind="key_verification",
        key_outcome="clock_untrusted",
        code="clock_untrusted",
        key_id=_KEY_ID,
        gate={**_GATE, "clock": "clock_untrusted"},
    ),
    _record(
        kind="key_session_admitted",
        key_id=_KEY_ID,
        session_id=_SESSION_ID,
        profile_id=_PROFILE_ID,
        gate=_GATE,
        client_name="an outside client",
    ),
    _record(
        kind="key_session_retired",
        code="door_switched_off",
        key_id=_KEY_ID,
        session_id=_SESSION_ID,
        gate={**_GATE, "switch_on": False},
    ),
    _record(
        kind="service_tree_admitted",
        session_id=_SESSION_ID,
        profile_id=_PROFILE_ID,
        image_path="/opt/cadrumo/bin/cadrumo-mcp",
        client_name="a console program",
        origin="console",
    ),
    _record(
        kind="service_tree_refused",
        code="profile_mismatch",
        image_path="C:\\Cadrumo\\bin\\cadrumo-mcp.exe",
        origin="hosted_agent",
    ),
)


@pytest.mark.parametrize("document", _RECORDS, ids=lambda document: f"{document['kind']}")
def test_a_decision_record_round_trips(document: dict[str, Any]) -> None:
    record = AccessDecisionRecord.model_validate_json(json.dumps(document))
    assert AccessDecisionRecord.model_validate_json(canonical_json_bytes(record.model_dump(mode="json"))) == record


def test_a_service_tree_record_carries_its_origin() -> None:
    record = AccessDecisionRecord.model_validate_json(json.dumps(_RECORDS[6]))
    assert record.origin is ServiceTreeOrigin.CONSOLE
    assert record.kind is AccessDecisionKind.SERVICE_TREE_ADMITTED


_MALFORMED = (
    _record(kind="key_verification", key_outcome="verified"),
    _record(kind="key_verification", gate=_GATE),
    _record(kind="key_verification", key_outcome="key_absent", code="key_inactive", key_id=_KEY_ID, gate=_GATE),
    _record(kind="key_verification", key_outcome="key_expired", code="key_inactive", gate=_GATE),
    _record(kind="key_verification", key_outcome="verified", code="key_inactive", gate=_GATE),
    _record(kind="key_verification", key_outcome="verified", gate=_GATE, origin="console", image_path="/x"),
    _record(kind="key_session_admitted", key_id=_KEY_ID, session_id=_SESSION_ID, gate=_GATE, code="key_inactive"),
    _record(kind="key_session_admitted", session_id=_SESSION_ID, gate=_GATE),
    _record(kind="key_session_retired", key_id=_KEY_ID, session_id=_SESSION_ID, gate=_GATE),
    _record(kind="service_tree_admitted", image_path="/x", origin="console", gate=_GATE),
    _record(kind="service_tree_admitted", image_path="/x"),
    _record(kind="service_tree_admitted", origin="console"),
    _record(kind="service_tree_admitted", image_path="/x", origin="console", key_id=_KEY_ID),
    _record(kind="service_tree_admitted", image_path="/x", origin="outside"),
    _record(kind="service_tree_refused", image_path="/x", origin="console"),
    _record(kind="service_tree_admitted", image_path="/x", origin="console", count=0),
    _record(kind="service_tree_admitted", image_path="/x", origin="console", last_at=_instant(timedelta(seconds=-1))),
    _record(kind="service_tree_admitted", image_path="/x", origin="console", key="cadrumo-api-v2.x.y"),
    _record(kind="key_verification", key_outcome="verified", gate={**_GATE, "clock": "rotating"}),
    _record(kind="key_verification", key_outcome="verified", gate=_GATE, client_name="x" * 257),
)


@pytest.mark.parametrize("document", _MALFORMED)
def test_a_malformed_decision_record_is_refused(document: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AccessDecisionRecord.model_validate_json(json.dumps(document))
