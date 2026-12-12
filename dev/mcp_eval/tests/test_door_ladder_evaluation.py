"""The ladder's judgement on fixture products: reachability, sub-checks and the expect-green gate.

These cases isolate the ladder's own logic. The product is replaced by
fixture facts, and a rung's check by a function returning a fixed outcome, so
that each case varies exactly one part, input or outcome.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from pydantic import ValidationError

from dev.mcp_eval.door_ladder.catalogue import RUNGS, Rung, RunInput, rung
from dev.mcp_eval.door_ladder.evaluation import (
    CheckOutcome,
    DriverMissingError,
    LadderCheckError,
    PartMissingError,
    evaluate,
    evaluate_rung,
)
from dev.mcp_eval.door_ladder.parts import KEY_PATH, PARTS, missing_parts
from dev.mcp_eval.door_ladder.product_facts import ProductFacts
from dev.mcp_eval.door_ladder.tree_judgement import (
    ORIGIN_PART,
    RelayedStatus,
    judge_relayed,
    origin_sub_check,
    relayed_status,
    tree_session,
)
from dev.mcp_eval.door_ladder.verdicts import (
    LadderReport,
    PackageComparison,
    RungState,
    RungVerdict,
    UnknownRungError,
    expected_green,
    gate_exit_code,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

EMPTY = ProductFacts(
    door_help="usage: cadrumo-mcp [--profile-id PROFILE_ID] [--credential-reference REF] [--surface SURFACE]",
    operation_ids=frozenset({"user-profile.view", "user-profile.patch", "user-profile.automation-request"}),
    frame_actions=frozenset({"session_activity", "attendance_decision", "profile_login"}),
    frame_kinds=frozenset({"secret_ready", "profile_status"}),
    contract_names=frozenset({"ProfileStatus", "SecretReady"}),
    door_literals=frozenset({"status"}),
    door_names=frozenset({"DEFAULT_MCP_SURFACE"}),
    redaction_names=frozenset({"RedactionRule"}),
    contract_fields=frozenset({"SecretReady.request_id", "OperationProjected.document"}),
    door_calls=frozenset({"read_secret", "connect_door"}),
)
"""A product with none of the door's parts, whose existing vocabulary resembles several of them."""

HTTP_ONLY = replace(EMPTY, door_help=EMPTY.door_help + " [--http] [--bind BIND] [--port PORT]")
"""A product whose door serves HTTP but is not yet started from its starter's pipe."""

KEY_PATH_PRODUCT = replace(
    HTTP_ONLY,
    door_help=HTTP_ONLY.door_help + " [--starter-pipe PIPE]",
    operation_ids=EMPTY.operation_ids | {"door.switch-set", "user-profile.key-add"},
    frame_actions=EMPTY.frame_actions | {"door_register", "connection_ticket", "key_verify"},
    contract_fields=EMPTY.contract_fields | {"OperationProjected.secret_byte_count"},
    key_result_schemas={
        "user-profile.key-add": '{"description": "The key: its string went only to the secret reply."}'
    },
    frame_senders={"key_verify": frozenset({"verify_key", "on_door_key"})},
    door_calls=EMPTY.door_calls | {"on_door_key"},
    served_frames=frozenset({"door_register", "connection_ticket", "key_verify"}),
)
"""A product with every part a request with a key needs, and none that joins later."""


def _passing(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
    return CheckOutcome(RungState.PASSED, sub_checks={name: (RungState.PASSED, "") for name in reachable})


def test_the_product_vocabulary_that_resembles_a_part_shows_no_part() -> None:
    assert missing_parts(PARTS, EMPTY) == tuple(part.name for part in PARTS)


def test_the_key_parts_need_the_secret_frame_announced_and_the_door_calling_a_key_verification_sender() -> None:
    unannounced = replace(KEY_PATH_PRODUCT, contract_fields=EMPTY.contract_fields)
    unsaid = replace(KEY_PATH_PRODUCT, key_result_schemas={"user-profile.key-add": '{"description": "A key."}'})
    uncalled = replace(KEY_PATH_PRODUCT, door_calls=EMPTY.door_calls | {"verify_password"})

    assert missing_parts(KEY_PATH, unannounced) == ("key.secret-reply",)
    assert missing_parts(KEY_PATH, unsaid) == ("key.secret-reply",)
    assert missing_parts(KEY_PATH, uncalled) == ("door.key-binding",)


def test_a_rung_with_one_part_of_its_capability_and_not_another_is_not_reachable_and_names_the_missing_one() -> None:
    verdict = evaluate_rung(rung("door.lifecycle"), HTTP_ONLY, frozenset(), _passing)

    assert verdict.state is RungState.NOT_REACHABLE
    assert verdict.missing == ("door.starter-pipe",)
    assert all(item.state is RungState.NOT_REACHABLE for item in verdict.sub_checks)


def test_a_rung_whose_parts_are_all_present_runs_its_check_and_passes() -> None:
    verdict = evaluate_rung(rung("key.admitted"), KEY_PATH_PRODUCT, frozenset(), _passing)

    assert missing_parts(KEY_PATH, KEY_PATH_PRODUCT) == ()
    assert verdict.state is RungState.PASSED


def test_a_later_joining_sub_check_stays_not_reachable_on_its_own_and_the_rung_still_passes() -> None:
    verdict = evaluate_rung(rung("key.refused-set"), KEY_PATH_PRODUCT, frozenset(), _passing)
    sub_checks = {item.name: item for item in verdict.sub_checks}

    assert verdict.state is RungState.PASSED
    assert sub_checks["timing-bound"].state is RungState.NOT_REACHABLE
    assert sub_checks["timing-bound"].missing == ("door.refusal-counts",)
    assert sub_checks["removed-key"].missing == ("key.remove-act",)
    assert sub_checks["decision-record"].missing == ("records.decision",)


def test_a_sub_check_that_joined_is_judged_and_its_failure_fails_the_rung() -> None:
    joined = replace(KEY_PATH_PRODUCT, frame_actions=KEY_PATH_PRODUCT.frame_actions | {"refusal_counts"})

    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        return CheckOutcome(RungState.PASSED, sub_checks={"timing-bound": (RungState.FAIL, "bodies differ")})

    verdict = evaluate_rung(rung("key.refused-set"), joined, frozenset(), check)

    assert verdict.state is RungState.FAIL
    assert {item.name: item.state for item in verdict.sub_checks}["timing-bound"] is RungState.FAIL


def test_a_reachable_sub_check_the_check_did_not_evaluate_fails_the_rung() -> None:
    joined = replace(KEY_PATH_PRODUCT, frame_actions=KEY_PATH_PRODUCT.frame_actions | {"refusal_counts"})

    verdict = evaluate_rung(
        rung("key.refused-set"), joined, frozenset(), lambda rung, reachable: CheckOutcome(RungState.PASSED)
    )

    assert verdict.state is RungState.FAIL


def test_a_capability_present_that_the_ladder_cannot_drive_fails_rather_than_hiding_as_not_built() -> None:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        raise DriverMissingError("the key add act")

    verdict = evaluate_rung(rung("key.admitted"), KEY_PATH_PRODUCT, frozenset(), check)

    assert verdict.state is RungState.FAIL
    assert verdict.detail == "the ladder has no driver for: the key add act"


def test_a_rung_whose_input_was_not_given_is_not_run_whatever_the_product_shows() -> None:
    verdict = evaluate_rung(rung("starter.packaged"), KEY_PATH_PRODUCT, frozenset(), _passing)
    given = evaluate_rung(rung("starter.packaged"), KEY_PATH_PRODUCT, frozenset({RunInput.ATTACH_MODE}), _passing)

    assert verdict.state is RungState.NOT_RUN
    assert given.state is RungState.PASSED


def test_a_keep_green_rung_reads_its_missing_parts_from_the_package() -> None:
    inputs = frozenset({RunInput.PACKAGE})

    absent = evaluate_rung(rung("inside.console"), EMPTY, inputs, _passing, ("package.console-helper",))
    present = evaluate_rung(rung("inside.bundled-agent"), EMPTY, inputs, _passing)

    assert absent.state is RungState.NOT_REACHABLE
    assert absent.missing == ("package.console-helper",)
    assert present.state is RungState.PASSED


def _report(*states: tuple[str, RungState]) -> LadderReport:
    verdicts = tuple(
        RungVerdict(id=item.id, slug=item.slug, state=dict(states).get(item.slug, RungState.NOT_REACHABLE))
        for item in RUNGS
    )
    return LadderReport(system="windows", mode="harness", rungs=verdicts)


def test_a_rung_that_was_green_and_is_red_fails_expect_green() -> None:
    green = _report(("inside.bundled-agent", RungState.PASSED), ("legacy.stdio-key", RungState.PASSED))
    turned = _report(("inside.bundled-agent", RungState.PASSED), ("legacy.stdio-key", RungState.FAIL))
    fell_back = _report(("inside.bundled-agent", RungState.NOT_REACHABLE), ("legacy.stdio-key", RungState.PASSED))
    expected = ["inside.bundled-agent", "legacy.stdio-key"]

    assert gate_exit_code(green, expected) == 0
    assert gate_exit_code(turned, expected) == 1
    assert expected_green(fell_back, expected) == ("inside.bundled-agent",)
    assert gate_exit_code(fell_back, ["K1"]) == 1


def test_any_failed_rung_fails_the_gate_even_unexpected() -> None:
    assert gate_exit_code(_report(("door.lifecycle", RungState.FAIL)), []) == 1
    assert gate_exit_code(_report(), []) == 0


def test_expect_green_refuses_a_name_outside_the_catalogue() -> None:
    with pytest.raises(UnknownRungError):
        gate_exit_code(_report(), ["door.unknown"])


def test_the_catalogue_is_closed_at_23_rungs_and_3_keep_green_rungs() -> None:
    assert [item.id for item in RUNGS if not item.keep_green] == [f"R{number:02d}" for number in range(1, 24)]
    assert [item.id for item in RUNGS if item.keep_green] == ["K1", "K2", "K3"]
    assert len({item.slug for item in RUNGS}) == len(RUNGS)


def test_evaluate_reports_every_rung_in_catalogue_order() -> None:
    verdicts = evaluate(RUNGS, EMPTY, frozenset(), {})

    assert tuple(item.slug for item in verdicts) == tuple(item.slug for item in RUNGS)
    assert {item.state for item in verdicts} == {RungState.NOT_REACHABLE, RungState.NOT_RUN}


def test_the_report_names_the_package_checkout_comparison_and_refuses_another_value() -> None:
    compared = _report().model_copy(update={"package": PackageComparison(checkout="mismatch", differing_modules=3)})

    assert compared.package is not None
    assert compared.package.checkout == "mismatch"
    assert _report().package is None
    with pytest.raises(ValidationError):
        PackageComparison(checkout="unknown", differing_modules=0)


def test_a_part_a_check_reads_at_run_time_makes_the_rung_not_reachable_and_names_it() -> None:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        raise PartMissingError("harness.stand-in-model-server")

    verdict = evaluate_rung(rung("inside.bundled-agent"), EMPTY, frozenset({RunInput.PACKAGE}), check)

    assert verdict.state is RungState.NOT_REACHABLE
    assert verdict.missing == ("harness.stand-in-model-server",)
    assert all(item.state is not RungState.PASSED for item in verdict.sub_checks)


def test_a_sub_check_the_check_finds_unexposed_stays_not_reachable_and_names_its_part() -> None:
    def check(rung: Rung, reachable: frozenset[str]) -> CheckOutcome:
        return CheckOutcome(RungState.PASSED, sub_checks={"session-origin": (RungState.NOT_REACHABLE, ORIGIN_PART)})

    verdict = evaluate_rung(rung("inside.bundled-agent"), EMPTY, frozenset({RunInput.PACKAGE}), check)
    origin = {item.name: item for item in verdict.sub_checks}["session-origin"]

    assert verdict.state is RungState.PASSED
    assert origin.state is RungState.NOT_REACHABLE
    assert origin.missing == (ORIGIN_PART,)


_PERSON = {"session_id": "p", "profile_id": "x", "parent_session_id": None, "kind": "human"}
_SERVICE = {
    "session_id": "s",
    "profile_id": "x",
    "parent_session_id": "p",
    "kind": "attended",
    "scope": {"operations": ["a.read", "b.write"]},
}


def _tool_session(**changes: object) -> dict[str, object]:
    session: dict[str, object] = {
        "session_id": "t",
        "profile_id": "x",
        "parent_session_id": "s",
        "kind": "attended",
        "scope": {"operations": ["a.read"]},
    }
    session.update(changes)
    return session


def test_the_tool_servers_session_is_the_one_new_child_of_the_services_session() -> None:
    lingering_cli = {**_PERSON, "session_id": "c2"}
    during = [_PERSON, _SERVICE, _tool_session(), lingering_cli]

    assert tree_session([_PERSON, _SERVICE], during)["session_id"] == "t"


@pytest.mark.parametrize(
    ("session", "before"),
    [
        (_tool_session(parent_session_id="p"), [_PERSON, _SERVICE]),
        (_tool_session(scope={"operations": ["c.delete"]}), [_PERSON, _SERVICE]),
        (_tool_session(scope={"operations": []}), [_PERSON, _SERVICE]),
        (_tool_session(profile_id="y"), [_PERSON, _SERVICE]),
        (_tool_session(), [_PERSON, _SERVICE, _tool_session()]),
    ],
    ids=["under-the-person", "wider-scope", "empty-scope", "other-profile", "there-before"],
)
def test_a_session_that_is_not_a_scoped_child_of_the_service_fails_the_rung(
    session: dict[str, object], before: list[dict[str, object]]
) -> None:
    with pytest.raises(LadderCheckError):
        tree_session(before, [_PERSON, _SERVICE, session])


def test_the_origin_sub_check_waits_for_the_field_and_then_requires_the_hosted_agent() -> None:
    assert origin_sub_check(_tool_session()) == (RungState.NOT_REACHABLE, ORIGIN_PART)
    assert origin_sub_check(_tool_session(origin="hosted_agent"))[0] is RungState.PASSED
    assert origin_sub_check(_tool_session(origin="console"))[0] is RungState.FAIL


def _relayed(content: object) -> str:
    return json.dumps({"is_error": False, "content": json.dumps(content)})


def test_the_relayed_status_is_read_with_the_session_the_tool_server_held() -> None:
    admitted = {"structuredContent": {"authenticated": True, "status": {"session_id": "t"}}}
    refused = {"structuredContent": {"authenticated": False, "status": None}}

    assert relayed_status([_relayed(admitted)]) == RelayedStatus("admitted", "t")
    assert relayed_status([_relayed(refused)]) == RelayedStatus("not admitted")
    assert relayed_status(["not json"]) == RelayedStatus("unreadable")


def test_a_readable_relay_must_name_the_session_that_appeared() -> None:
    session = _tool_session()

    assert "names that session" in judge_relayed(RelayedStatus("admitted", "t"), session)
    assert judge_relayed(RelayedStatus("unreadable"), session) == "relay unreadable"
    with pytest.raises(LadderCheckError):
        judge_relayed(RelayedStatus("admitted", "other"), session)
    with pytest.raises(LadderCheckError):
        judge_relayed(RelayedStatus("not admitted"), session)
