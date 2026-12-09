"""A runtime frame is a part only once a runtime serves it; a probe not ported to a system is ``not_run`` there.

Each case isolates the ladder's own logic: fixture facts, a fixture frame
exchange, a fixture custody tree, or the real keep-green entry asked on a
system it has no port for. No product process is started.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.persistence.storage.custody.automation_native_identity import (
    CLIENT_NAMESPACE,
    CONTROL_NAMESPACE,
    WRAP_NAMESPACE,
    automation_native_account,
    automation_root_digest,
)
from cadrumo_client.contracts.service_access import DoorRegistration, DoorTicketRequest, KeyVerification
from dev.mcp_eval.door_ladder.catalogue import RunInput, rung
from dev.mcp_eval.door_ladder.evaluation import CheckOutcome, UnportedPlatformError, evaluate_rung
from dev.mcp_eval.door_ladder.native_custody import owned_by_run
from dev.mcp_eval.door_ladder.parts import CONNECTION_TICKET, DOOR_REGISTRATION, KEY_VERIFICATION, missing_parts
from dev.mcp_eval.door_ladder.product_facts import ProductFacts
from dev.mcp_eval.door_ladder.served_frames import door_frames, frame_action, served_actions
from dev.mcp_eval.door_ladder.service_tree import (
    NativeCredential,
    PackageInput,
    ServiceTreeRun,
    native_targets,
    package_python,
    recorded_credentials,
    run_credentials,
    service_tree_checks,
)
from dev.mcp_eval.door_ladder.verdicts import RungState

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_RUNTIME_FRAMES = (DOOR_REGISTRATION, CONNECTION_TICKET, KEY_VERIFICATION)

CONTRACT_ONLY = ProductFacts(
    door_help="usage: cadrumo-mcp [--http] [--bind BIND] [--port PORT] [--starter-pipe PIPE]",
    operation_ids=frozenset({"user-profile.view"}),
    frame_actions=frozenset({"door_registration", "door_ticket", "key_verification"}),
    frame_kinds=frozenset({"profile_status"}),
    contract_names=frozenset({"DoorRegistration", "DoorTicketRequest", "KeyVerification"}),
    door_literals=frozenset({"status"}),
    door_names=frozenset({"DEFAULT_MCP_SURFACE"}),
    redaction_names=frozenset({"RedactionRule"}),
)
"""A product whose contracts carry the door frames while its runtime refuses every one of them."""

SERVED = replace(CONTRACT_ONLY, served_frames=frozenset({"door_registration", "door_ticket", "key_verification"}))
"""The same product once a real runtime serves the door frames."""


def test_a_door_frame_in_the_contracts_that_the_runtime_refuses_is_not_a_part() -> None:
    assert missing_parts(_RUNTIME_FRAMES, CONTRACT_ONLY) == (
        "runtime.door-registration",
        "runtime.connection-ticket",
        "runtime.key-verification",
    )
    verdict = evaluate_rung(
        rung("door.registered"), CONTRACT_ONLY, frozenset(), lambda *_: CheckOutcome(RungState.FAIL)
    )
    assert verdict.state is RungState.NOT_REACHABLE
    assert verdict.missing == ("runtime.door-registration", "runtime.connection-ticket")


def test_a_door_frame_the_runtime_serves_is_a_part() -> None:
    assert missing_parts(_RUNTIME_FRAMES, SERVED) == ()
    assert missing_parts(_RUNTIME_FRAMES, replace(SERVED, served_frames=frozenset({"door_ticket"}))) == (
        "runtime.door-registration",
        "runtime.key-verification",
    )


class _Runtime:
    """A fixture runtime: it answers the frames in ``answers``; its guard refuses those in ``guarded``."""

    def __init__(self, answers: frozenset[str], guarded: frozenset[str]) -> None:
        self.answers = answers
        self.guarded = guarded
        self.refusals = 0

    def exchange(self, frame: BaseModel) -> bool:
        action = frame_action(frame)
        if action in self.guarded:
            self.refusals += 1
        return action in self.answers


def test_a_frame_is_served_unless_the_runtime_wrote_nothing_and_its_guard_named_it() -> None:
    frames = door_frames()
    actions = {frame_action(item) for item in frames}

    refused = _Runtime(frozenset(), frozenset(actions))
    assert served_actions(frames, refused.exchange, lambda: refused.refusals) == frozenset()

    answered = _Runtime(frozenset({"door_registration"}), frozenset(actions - {"door_registration"}))
    assert served_actions(frames, answered.exchange, lambda: answered.refusals) == {"door_registration"}

    other_refusal = _Runtime(frozenset(), frozenset(actions - {"door_ticket"}))
    assert served_actions(frames, other_refusal.exchange, lambda: other_refusal.refusals) == {"door_ticket"}


def test_the_probe_sends_each_door_frame_the_runtime_parts_are_detected_from() -> None:
    frames = door_frames()

    assert [type(item) for item in frames] == [DoorRegistration, DoorTicketRequest, KeyVerification]
    assert all(
        not missing_parts((part,), replace(CONTRACT_ONLY, served_frames=frozenset(map(frame_action, frames))))
        for part in _RUNTIME_FRAMES
    )


def test_an_unported_probe_is_not_run_naming_the_system_never_fail_nor_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    def check(*_: object) -> CheckOutcome:
        raise UnportedPlatformError("the held person session")

    verdict = evaluate_rung(rung("inside.bundled-agent"), SERVED, frozenset({RunInput.PACKAGE}), check)

    assert verdict.state is RungState.NOT_RUN
    assert verdict.missing == ("platform.linux",)
    assert verdict.detail == "not yet ported to this system: the held person session"
    assert {item.state for item in verdict.sub_checks} == {RungState.NOT_RUN}


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("slug", ["inside.bundled-agent", "inside.console", "legacy.stdio-key"])
def test_every_keep_green_rung_is_not_run_off_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, slug: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    run = ServiceTreeRun(PackageInput(tmp_path / "package", "", True, 0), tmp_path / "run")
    try:
        verdict = evaluate_rung(rung(slug), SERVED, frozenset({RunInput.PACKAGE}), service_tree_checks(run)[slug])
    finally:
        run.close()

    system = "macos" if platform == "darwin" else "linux"
    assert verdict.state is RungState.NOT_RUN
    assert verdict.missing == (f"platform.{system}",)
    assert not (tmp_path / "run").exists()


def test_off_windows_no_store_is_listed_and_the_package_interpreter_is_not_guessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    assert native_targets() is None
    with pytest.raises(UnportedPlatformError):
        package_python(tmp_path)


def test_the_run_names_its_credentials_by_namespace_and_account_from_its_own_records(tmp_path: Path) -> None:
    root = tmp_path / "root"
    profile, other_profile = UUID(int=1), UUID(int=2)
    installation, other_installation = UUID(int=10), UUID(int=11)
    (root / ".automation-v1" / str(installation) / str(profile)).mkdir(parents=True)
    (root / ".automation-v1" / str(other_installation) / str(other_profile)).mkdir(parents=True)
    (root / ".automation-v1" / "not-an-installation").mkdir()
    reference = UUID(int=7)

    recorded = recorded_credentials(root, profile, reference)

    assert recorded == (
        NativeCredential(CLIENT_NAMESPACE, str(reference)),
        NativeCredential(CONTROL_NAMESPACE, automation_native_account(root, installation, profile)),
    )
    assert recorded_credentials(tmp_path / "empty", profile, None) == ()


def test_the_listing_diff_adds_only_the_runs_root_and_only_where_a_store_lists(tmp_path: Path) -> None:
    digest = automation_root_digest(tmp_path)
    control = NativeCredential(CONTROL_NAMESPACE, f"{digest}/i/p")
    wrap = f"{WRAP_NAMESPACE}:{digest}/i/p/w"
    foreign = f"{WRAP_NAMESPACE}:other/i/p/w"
    before = frozenset({"fileserver"})

    assert run_credentials((control,), before | {wrap, foreign}, before, digest) == (
        control,
        NativeCredential(WRAP_NAMESPACE, f"{digest}/i/p/w"),
    )
    assert run_credentials((control,), None, None, digest) == (control,)


def test_the_custody_removal_refuses_any_identifier_outside_the_runs_root_and_key(tmp_path: Path) -> None:
    digest = automation_root_digest(tmp_path)

    assert owned_by_run(CONTROL_NAMESPACE, f"{digest}/i/p", root=tmp_path, reference=None)
    assert owned_by_run(WRAP_NAMESPACE, f"{digest}/i/p/w", root=tmp_path, reference=None)
    assert owned_by_run(CLIENT_NAMESPACE, "k", root=tmp_path, reference="k")
    assert not owned_by_run(CLIENT_NAMESPACE, "k", root=tmp_path, reference=None)
    assert not owned_by_run(CLIENT_NAMESPACE, "other", root=tmp_path, reference="k")
    assert not owned_by_run(CONTROL_NAMESPACE, f"{digest}x/i/p", root=tmp_path, reference=None)
    assert not owned_by_run("cadrumo.automation.other.v1", f"{digest}/i/p", root=tmp_path, reference=None)
