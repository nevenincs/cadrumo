"""A key is usable or expired, the clock trusted or not, the key store readable or not; nothing else."""

from __future__ import annotations

import json
from datetime import timedelta
from enum import StrEnum

import pytest
from pydantic import TypeAdapter, ValidationError

from ..access_contracts import (
    DOOR_ADMISSION_SECRET_BYTES,
    DOOR_ADMISSION_SECRET_VALIDITY,
    ClockState,
    KeyState,
    KeyStoreState,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_CLOSED = (
    (KeyState, ("usable", "expired")),
    (ClockState, ("trusted", "clock_untrusted")),
    (KeyStoreState, ("available", "key_store_unavailable")),
)


@pytest.mark.parametrize(("state", "values"), _CLOSED, ids=lambda item: getattr(item, "__name__", ""))
def test_each_state_is_closed_and_round_trips(state: type[StrEnum], values: tuple[str, ...]) -> None:
    assert tuple(member.value for member in state) == values
    adapter = TypeAdapter(state)
    for value in values:
        assert adapter.dump_json(adapter.validate_json(json.dumps(value))) == json.dumps(value).encode()


@pytest.mark.parametrize(
    ("state", "value"),
    [
        (KeyState, "candidate"),
        (KeyState, "suspended"),
        (KeyState, "rotating"),
        (KeyState, "absent"),
        (ClockState, "unknown"),
        (KeyStoreState, "locked"),
        (KeyStoreState, ""),
    ],
)
def test_a_state_outside_the_closed_set_is_refused(state: type[StrEnum], value: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(state).validate_json(json.dumps(value))


def test_a_door_admission_secret_is_32_bytes_presented_within_30_seconds() -> None:
    assert DOOR_ADMISSION_SECRET_BYTES == 32
    assert timedelta(seconds=30) == DOOR_ADMISSION_SECRET_VALIDITY
