"""Staged door provisioning: a rung starts only the stages its parts include, and a missing act is a missing part.

The stand-in here is a recording fixture, so that the staging logic is
isolated from the runtime: it starts a door object and records each act it
is asked for, and refuses the key act as a product without one would.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from cadrumo_client.contracts.service_access import DoorBind
from dev.mcp_eval.door_ladder import probe
from dev.mcp_eval.door_ladder.catalogue import Rung, rung
from dev.mcp_eval.door_ladder.evaluation import CheckOutcome, PartMissingError, evaluate_rung
from dev.mcp_eval.door_ladder.harness import DoorReading, StartedDoor
from dev.mcp_eval.door_ladder.probe import NO_NON_LOOPBACK_ADDRESS, DoorRun, StandIn, door_checks
from dev.mcp_eval.door_ladder.product_facts import ProductFacts
from dev.mcp_eval.door_ladder.verdicts import RungState

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

DOOR_ONLY = ProductFacts(
    door_help="usage: cadrumo-mcp [--profile-id ID] [--http] [--bind BIND] [--port PORT] [--starter-pipe PIPE]",
    operation_ids=frozenset({"user-profile.view"}),
    frame_actions=frozenset({"profile_login", "door_register", "connection_ticket"}),
    frame_kinds=frozenset({"profile_status"}),
    contract_names=frozenset({"ProfileStatus"}),
    door_literals=frozenset({"status"}),
    door_names=frozenset({"DEFAULT_MCP_SURFACE"}),
    redaction_names=frozenset({"RedactionRule"}),
    served_frames=frozenset({"door_register", "connection_ticket"}),
)
"""A product with the door, its pipe, registration and ticket, and neither the switch nor any key act."""

DOOR_AND_SWITCH = replace(DOOR_ONLY, operation_ids=DOOR_ONLY.operation_ids | {"door.switch-set"})
"""The same product once the switch exists, still without key acts."""


@dataclass(slots=True)
class RecordingStandIn:
    """Start a door object and record every act; the key act is absent, as in a product without it."""

    acts: list[str] = field(default_factory=list)

    @property
    def profile_names(self) -> tuple[str, str]:
        return "ladder-a", "ladder-b"

    def spawn_door(self) -> StartedDoor:
        self.acts.append("spawn")
        return StartedDoor(process_id=1, birth=0, url="http://127.0.0.1:1/mcp")

    def register_door(self, door: StartedDoor) -> None:
        self.acts.append("register")

    def set_switch(self, *, on: bool, bind: DoorBind = DoorBind.THIS_COMPUTER_ONLY) -> None:
        self.acts.append(f"switch-{'on' if on else 'off'}")

    @property
    def profile_ids(self) -> tuple[str, str]:
        return "00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000b"

    def add_key(self, profile: str, *, label: str) -> bytearray:
        raise AssertionError("a rung without the key acts asked for a key")

    def remove_key(self, profile: str, *, label: str) -> None:
        raise AssertionError("a rung without the key acts asked for a key's removal")

    def sign_out(self) -> None:
        self.acts.append("sign-out")

    def read_door(self, door: StartedDoor) -> DoorReading:
        self.acts.append("read")
        return DoorReading(parent=2, birth=door.birth, starter=2, running=True)

    def end_door(self) -> int:
        self.acts.append("end")
        return 0


def _door_run(tmp_path: Path, facts: ProductFacts) -> tuple[DoorRun, RecordingStandIn]:
    stand_in = RecordingStandIn()

    def opened(resources: ExitStack, run_directory: Path) -> StandIn:
        return stand_in

    return DoorRun(tmp_path, facts, opened), stand_in


def test_a_door_rung_starts_only_its_stages_and_reads_the_door_its_starter_started(tmp_path: Path) -> None:
    run, stand_in = _door_run(tmp_path, DOOR_AND_SWITCH)
    checks = door_checks(run)

    lifecycle = evaluate_rung(rung("door.lifecycle"), DOOR_AND_SWITCH, frozenset(), checks["door.lifecycle"])
    started = list(stand_in.acts)
    registered = evaluate_rung(rung("door.registered"), DOOR_AND_SWITCH, frozenset(), checks["door.registered"])
    retired = evaluate_rung(rung("retire.starter-exit"), DOOR_AND_SWITCH, frozenset(), checks["retire.starter-exit"])

    assert started == ["spawn", "read"]
    assert stand_in.acts == ["spawn", "read", "register", "read", "end"]
    assert (lifecycle.detail, registered.detail, retired.detail) == ("", "", "")
    assert (lifecycle.state, registered.state, retired.state) == (RungState.PASSED,) * 3


def test_a_setup_act_the_product_lacks_is_a_missing_part_never_a_fail(tmp_path: Path) -> None:
    run, stand_in = _door_run(tmp_path, DOOR_ONLY)

    def needs_switch_and_keys(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        run.keyed()
        run.switched()
        return CheckOutcome(RungState.PASSED)

    verdict = evaluate_rung(rung("door.lifecycle"), DOOR_ONLY, frozenset(), needs_switch_and_keys)

    assert verdict.state is RungState.NOT_REACHABLE
    assert verdict.missing == ("key.add-act",)
    with pytest.raises(PartMissingError) as switch:
        run.switched()
    assert switch.value.part == "runtime.switch"
    assert stand_in.acts == ["spawn"]


def test_a_host_with_no_address_beyond_loopback_leaves_the_non_loopback_rung_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe, "non_loopback_addresses", tuple)
    run, stand_in = _door_run(tmp_path, DOOR_AND_SWITCH)

    verdict = evaluate_rung(
        rung("reach.non-loopback"), DOOR_AND_SWITCH, frozenset(), door_checks(run)["reach.non-loopback"]
    )

    assert verdict.state is RungState.NOT_RUN
    assert verdict.missing == (NO_NON_LOOPBACK_ADDRESS,)
    assert stand_in.acts == ["spawn", "switch-on"]
