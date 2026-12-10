"""The door's switch record: off by default, changed only at the revision the caller saw, one revision per change."""

from __future__ import annotations

from pathlib import Path

import pytest

from cadrumo.application.user_profile.door_switch_administration import DoorSwitchError, DoorSwitchRefusal
from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT, DoorBind

from ..door_switch import DoorSwitchStore

pytestmark = [pytest.mark.unit, pytest.mark.hex_core]


def test_a_root_with_no_record_reads_off_on_every_interface_and_the_default_port(tmp_path: Path) -> None:
    switch = DoorSwitchStore(tmp_path).read()
    assert (switch.on, switch.bind, switch.address, switch.port, switch.revision) == (
        False,
        DoorBind.ALL_INTERFACES,
        None,
        DOOR_PORT_DEFAULT,
        0,
    )


def test_a_change_publishes_the_next_revision_and_a_stale_revision_is_refused(tmp_path: Path) -> None:
    store = DoorSwitchStore(tmp_path)
    turned_on = store.change(lambda switch: switch.model_copy(update={"on": True, "port": 24000}), expected_revision=0)
    assert (turned_on.on, turned_on.port, turned_on.revision) == (True, 24000, 1)
    assert DoorSwitchStore(tmp_path).read() == turned_on
    with pytest.raises(DoorSwitchError) as refused:
        store.change(lambda switch: switch.model_copy(update={"port": 25000}), expected_revision=0)
    assert refused.value.reason is DoorSwitchRefusal.CHANGED
    # Off needs no revision: it is the safe direction, whatever stands.
    turned_off = store.change(lambda switch: switch.model_copy(update={"on": False}), expected_revision=None)
    assert (turned_off.on, turned_off.port, turned_off.revision) == (False, 24000, 2)


def test_an_unreadable_record_reads_as_off(tmp_path: Path) -> None:
    store = DoorSwitchStore(tmp_path)
    store.change(lambda switch: switch.model_copy(update={"on": True}), expected_revision=0)
    record = next((tmp_path / ".runtime").glob("door-switch.json"))
    record.write_text('{"on": true, "on": false}', encoding="utf-8")
    assert not store.read().on
