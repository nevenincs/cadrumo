"""The gate's inputs and outputs: repeated names, a stale package, run conditions, credentials, the probe's directory.

Each case isolates one piece of the ladder's logic on fixture reports,
fixture listings or a temporary directory; no product process is started.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from dev.mcp_eval.door_ladder import command as entry
from dev.mcp_eval.door_ladder.agent_probe import KEY_VARIABLE, probe_directory, probe_environment
from dev.mcp_eval.door_ladder.catalogue import RUNGS, Rung, RunInput, rung
from dev.mcp_eval.door_ladder.evaluation import CheckOutcome, RunConditionError, evaluate, evaluate_rung
from dev.mcp_eval.door_ladder.ladder import LadderRequest, stale_keep_green_verdicts
from dev.mcp_eval.door_ladder.parts import KEY_PATH, SWITCH
from dev.mcp_eval.door_ladder.planted_defect import PlantError, remove_copy, remove_run_directory
from dev.mcp_eval.door_ladder.product_facts import ProductFacts
from dev.mcp_eval.door_ladder.service_tree import (
    ADDRESS_IN_USE,
    STALE_PACKAGE,
    native_differences,
    parse_native_targets,
    run_root_targets,
    run_targets,
    typed_refusal,
)
from dev.mcp_eval.door_ladder.verdicts import LadderReport, RungState, RungVerdict, gate_exit_code
from dev.packaging.native.build_fingerprint import declared_inventory
from dev.packaging.native.build_stamp import RECORD_DIRECTORY, RECORD_SCHEMA, SETTLED
from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

NO_DOOR = ProductFacts(
    door_help="usage: cadrumo-mcp [--profile-id PROFILE_ID] [--credential-reference REF] [--surface SURFACE]",
    operation_ids=frozenset({"user-profile.view"}),
    frame_actions=frozenset({"profile_login"}),
    frame_kinds=frozenset({"profile_status"}),
    contract_names=frozenset({"ProfileStatus"}),
    door_literals=frozenset({"status"}),
    door_names=frozenset({"DEFAULT_MCP_SURFACE"}),
    redaction_names=frozenset({"RedactionRule"}),
)
"""A product without any part of the door."""

DOOR_AND_SWITCH = replace(
    NO_DOOR,
    door_help=NO_DOOR.door_help + " [--http] [--bind BIND] [--port PORT] [--starter-pipe PIPE]",
    operation_ids=NO_DOOR.operation_ids | {"door.switch-set"},
)
"""A product whose door is started from its pipe and has the switch, but no key acts."""


def _passing(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
    return CheckOutcome(RungState.PASSED, sub_checks={name: (RungState.PASSED, "") for name in reachable})


def _report(*states: tuple[str, RungState]) -> LadderReport:
    verdicts = tuple(
        RungVerdict(id=item.id, slug=item.slug, state=dict(states).get(item.slug, RungState.NOT_REACHABLE))
        for item in RUNGS
    )
    return LadderReport(system="windows", mode="harness", rungs=verdicts)


@pytest.fixture
def k1_green_k3_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _report(("inside.bundled-agent", RungState.PASSED), ("legacy.stdio-key", RungState.NOT_RUN))

    def fixture_ladder(request: LadderRequest) -> LadderReport:
        return report

    monkeypatch.setattr(entry, "run_ladder", fixture_ladder)


@pytest.mark.usefixtures("k1_green_k3_not_run")
@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["--expect-green", "inside.bundled-agent"], 0),
        (["--expect-green", "legacy.stdio-key", "--expect-green", "inside.bundled-agent"], 1),
        (["--expect-green", "inside.bundled-agent", "--expect-green", "legacy.stdio-key"], 1),
        (["--expect-green", "K1,K3"], 1),
        (["--expect-green", "K1", "--expect-green", "door.unknown"], 2),
    ],
    ids=["one-green", "red-first", "red-last", "comma-joined", "unknown-repeated"],
)
def test_every_repeated_expect_green_name_is_gated(arguments: list[str], code: int, tmp_path: Path) -> None:
    assert entry.main(["--run-dir", str(tmp_path), *arguments]) == code


_IMAGE = "cadrumo-manager.exe"


def _staged_manager(
    tmp_path: Path, inputs: dict[str, str], *, staged_to: str = "stage/Release/app", image: bytes = b"image"
) -> Path:
    """Lay out a binary directory whose manager record staged one image into its package, with ``inputs``."""
    build = tmp_path / "build"
    package = build / "stage" / "Release" / "app"
    package.mkdir(parents=True)
    (package / _IMAGE).write_bytes(image)
    (build / "build-paths.json").write_text(json.dumps({"paths": {"generated": "generated"}}), encoding="utf-8")
    records = build / "generated" / RECORD_DIRECTORY
    records.mkdir(parents=True)
    fingerprint = "0" * 64
    head = {"schema": RECORD_SCHEMA, "component": "manager", "fingerprint": fingerprint}
    (records / "manager.inputs.json").write_text(json.dumps({**head, "files": inputs}), encoding="utf-8")
    staged = {"Release": {"package": staged_to, "artifacts": {_IMAGE: hashlib.sha256(b"image").hexdigest()}}}
    record = {**head, "state": SETTLED, "inputs": "manager.inputs.json", "staged": staged}
    (records / "manager.json").write_text(json.dumps(record), encoding="utf-8")
    return package


@pytest.fixture(scope="module")
def manager_inputs() -> dict[str, str]:
    """The checkout's own manager inputs, plus inputs that are not checkout files and are never compared."""
    return {**declared_inventory("manager"), "@toolchain": "t", "<generated>/contract.h": "g", "C:/sdk/x.h": "s"}


def test_a_package_whose_native_images_and_inputs_match_the_checkout_is_not_stale(
    tmp_path: Path, manager_inputs: dict[str, str]
) -> None:
    assert native_differences(_staged_manager(tmp_path, manager_inputs)) == ()


def test_a_changed_native_input_makes_the_package_stale(tmp_path: Path, manager_inputs: dict[str, str]) -> None:
    key = next(key for key in manager_inputs if key.startswith("native/manager/"))

    package = _staged_manager(tmp_path, {**manager_inputs, key: "f" * 64})

    assert native_differences(package) == (f"{key} (manager)",)


def test_a_native_input_the_build_never_read_makes_the_package_stale(
    tmp_path: Path, manager_inputs: dict[str, str]
) -> None:
    key = next(key for key in manager_inputs if key.startswith("native/manager/"))
    recorded = {name: value for name, value in manager_inputs.items() if name != key}

    assert native_differences(_staged_manager(tmp_path, recorded)) == (f"{key} (manager, new)",)


def test_a_native_image_that_is_not_the_recorded_one_makes_the_package_stale(
    tmp_path: Path, manager_inputs: dict[str, str]
) -> None:
    package = _staged_manager(tmp_path, manager_inputs, image=b"another image")

    assert native_differences(package) == (f"{_IMAGE} (manager image)",)


def test_a_package_no_build_record_vouches_for_is_stale(tmp_path: Path, manager_inputs: dict[str, str]) -> None:
    loose = tmp_path / "loose"
    loose.mkdir()
    elsewhere = _staged_manager(tmp_path, manager_inputs, staged_to="stage/Debug/app")

    assert native_differences(loose) == ("native (no build records beside the package)",)
    assert native_differences(elsewhere) == ("native (no native component recorded for the package)",)


def test_on_a_stale_package_the_keep_green_rungs_are_not_run_and_fail_expect_green() -> None:
    evaluated = evaluate(tuple(item for item in RUNGS if not item.keep_green), NO_DOOR, frozenset(), {})
    stale = ("cadrumo/application/x.py", "cadrumo_mcp/mcp/main.py")

    verdicts = stale_keep_green_verdicts(evaluated, RUNGS, stale)
    report = LadderReport(system="windows", mode="harness", rungs=verdicts)
    k1 = {item.slug: item for item in verdicts}["inside.bundled-agent"]

    assert report.slugs() == tuple(item.slug for item in RUNGS)
    assert k1.state is RungState.NOT_RUN
    assert k1.missing == (STALE_PACKAGE,)
    assert "cadrumo/application/x.py" in k1.detail
    assert "cadrumo_mcp/mcp/main.py" in k1.detail
    assert gate_exit_code(report, ["inside.bundled-agent"]) == 1
    assert gate_exit_code(report, []) == 0


def test_an_occupied_harness_address_is_not_run_and_never_the_products_fail() -> None:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        raise RunConditionError(ADDRESS_IN_USE)

    verdict = evaluate_rung(rung("inside.bundled-agent"), NO_DOOR, frozenset({RunInput.PACKAGE}), check)

    assert verdict.state is RungState.NOT_RUN
    assert verdict.missing == (ADDRESS_IN_USE,)
    assert all(item.state is RungState.NOT_RUN for item in verdict.sub_checks)


def test_k1_waits_for_the_switch_to_judge_every_switch_state() -> None:
    absent = evaluate_rung(rung("inside.bundled-agent"), NO_DOOR, frozenset({RunInput.PACKAGE}), _passing)
    present = evaluate_rung(
        rung("inside.bundled-agent"),
        DOOR_AND_SWITCH,
        frozenset({RunInput.PACKAGE}),
        lambda rung, reachable: CheckOutcome(RungState.PASSED),
    )

    assert {item.name: item.missing for item in absent.sub_checks}["switch-states"] == (SWITCH.name,)
    assert absent.state is RungState.PASSED
    assert present.state is RungState.FAIL


def test_k3_asserts_its_decision_records_once_they_exist() -> None:
    verdict = evaluate_rung(rung("legacy.stdio-key"), NO_DOOR, frozenset({RunInput.PACKAGE}), _passing)

    assert {item.name: item.missing for item in verdict.sub_checks} == {"decision-record": ("records.decision",)}


def test_r20_is_reachable_with_the_door_and_switch_and_its_key_admission_joins_later() -> None:
    verdict = evaluate_rung(rung("reach.non-loopback"), DOOR_AND_SWITCH, frozenset(), _passing)
    key_admitted = {item.name: item for item in verdict.sub_checks}["key-admitted"]

    assert verdict.state is RungState.PASSED
    assert key_admitted.state is RungState.NOT_REACHABLE
    assert set(key_admitted.missing) <= {part.name for part in KEY_PATH}
    assert "key.add-act" in key_admitted.missing


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ('{"error": {"code": "credential_reference_retired", "message": "x"}}', "credential_reference_retired"),
        ("log line\n" + '{"code": "key_door_retired"}', "key_door_retired"),
        ("usage: cadrumo-mcp [-h]\ncadrumo-mcp: error: unrecognized arguments: --credential-reference", None),
        ('{"error": {"message": "no code"}}', None),
    ],
    ids=["enveloped", "bare", "usage-error", "codeless"],
)
def test_the_inverted_k3_launch_needs_a_typed_refusal(output: str, code: str | None) -> None:
    assert typed_refusal(output) == code


_LISTING = """
Currently stored credentials:

    Target: LegacyGeneric:target=cadrumo.automation.control-anchor.v1:aaaa/i/p
    Type: Generic
    User: aaaa/i/p
    Local machine persistence

    Target: LegacyGeneric:target=cadrumo.automation.grant-wrap.v1:aaaa/i/p/w
    Type: Generic

    Target: LegacyGeneric:target=cadrumo.automation.control-anchor.v1:bbbb/i/p
    Type: Generic

    Target: Domain:target=fileserver
    Type: Domain Password
"""


def test_the_native_listing_is_read_by_exact_target_and_only_the_runs_root_is_removable() -> None:
    targets = parse_native_targets(_LISTING)

    assert targets == {
        "cadrumo.automation.control-anchor.v1:aaaa/i/p",
        "cadrumo.automation.grant-wrap.v1:aaaa/i/p/w",
        "cadrumo.automation.control-anchor.v1:bbbb/i/p",
        "fileserver",
    }
    assert run_root_targets(targets, "aaaa") == (
        "cadrumo.automation.control-anchor.v1:aaaa/i/p",
        "cadrumo.automation.grant-wrap.v1:aaaa/i/p/w",
    )
    assert run_root_targets(targets, "aaa") == ()


def test_k3_compares_only_the_credentials_of_its_own_root_and_key() -> None:
    reference = UUID(int=7)
    own_key = f"cadrumo.automation.client-key.v1:{reference}"
    other_key = f"cadrumo.automation.client-key.v1:{UUID(int=8)}"
    targets = parse_native_targets(_LISTING) | {own_key, other_key}

    assert run_targets(targets, "aaaa", reference) == {
        "cadrumo.automation.control-anchor.v1:aaaa/i/p",
        "cadrumo.automation.grant-wrap.v1:aaaa/i/p/w",
        own_key,
    }
    assert run_targets(targets, "cccc", None) == frozenset()


def test_the_planted_copy_is_removed_only_inside_its_run_directory(tmp_path: Path) -> None:
    run_directory = tmp_path / "run"
    copy = run_directory / "planted-package"
    (copy / "bin").mkdir(parents=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    remove_copy(copy, run_directory)
    remove_copy(copy, run_directory)

    assert not copy.exists()
    with pytest.raises(PlantError):
        remove_copy(outside, run_directory)
    assert outside.is_dir()


def test_the_planted_run_removes_its_own_run_directory(tmp_path: Path) -> None:
    run_directory = tmp_path / "run"
    (run_directory / "tree").mkdir(parents=True)
    (run_directory / "tree" / "runtime.log").write_text("", encoding="utf-8")

    remove_run_directory(run_directory)

    assert not run_directory.exists()
    with pytest.raises(PlantError):
        remove_run_directory(run_directory)


def test_the_agent_probe_runs_outside_the_checkout_without_memory_or_product_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CADRUMO_STORAGE_ROOT", "x")
    directory = probe_directory()
    try:
        assert not directory.is_relative_to(REPO_ROOT.resolve())
        assert not any(directory.iterdir())
    finally:
        directory.rmdir()
    environment = probe_environment(bytearray(b"k-1"))

    assert environment[KEY_VARIABLE] == "k-1"
    assert environment["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert environment["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert "CADRUMO_STORAGE_ROOT" not in environment
