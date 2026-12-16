"""Real navigation and transition scenarios through the flow engine.

Every test drives the pure engine through its defining module (enums from
``cadrumo.core.flows``)
and asserts against ``PageStatus`` members and structural state, never
localized prose. The scenarios cover navigation and cursor tracking,
answer commit and canonicalisation, the two load-bearing invariants
(staleness-not-deletion on a gating change, deferral never resolving
silently), repeating-group instance expansion and shrink, section-exit
gating across a boundary, and the review submit gate.

The section-exit scenario needs a registered cross-field validator. The
validator registries are process-global and reject duplicate ids, so the
validator is registered exactly once at module import under a
``test.engine.`` id.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from ....core.errors.hierarchy import InternalInvariantError
from ....core.flows import (
    DEFER_TOKEN,
    CheckpointAvailability,
    FlowMode,
    FlowWidgetKind,
    PageStatus,
)
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..definition import FlowCondition, FlowDefinition, FlowPage, FlowRepeatingGroup, FlowSection
from ..engine import (
    SECTION_VERDICT_PREFIX,
    FlowState,
    answer,
    jump_to,
    next_page,
    page_status,
    page_visible,
    reset_page,
    restart_flow,
    start_flow,
    visible_sequence,
)
from ..errors import FlowNavigationError, FlowSubmitError
from ..review import ReviewProjection, assert_submit_eligible, review
from ..validators import (
    NO_FLOW_VALIDATOR_CHECKS,
    FlowValidatorChecks,
    ValidationVerdict,
    register_answer_validator,
    register_cross_field_validator,
)
from .flow_definition_support import copy_ref, flow_choice, flow_page

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_SECTION_EXIT_VALIDATOR_ID = "test.engine.section_exit"


def _section_exit(answers: Mapping[str, str], /, *, authority: GovernedFactSource) -> tuple[ValidationVerdict, ...]:
    """Pass once page ``p_a`` carries a non-blank answer; fail otherwise."""
    del authority
    if answers.get("p_a", "").strip():
        return (ValidationVerdict.passed(),)
    return (ValidationVerdict.failed("test.engine.section_incomplete"),)


register_cross_field_validator(_SECTION_EXIT_VALIDATOR_ID, _section_exit)

_ANSWER_VALIDATOR_ID = "test.engine.answer"
_ANSWER_VALIDATOR_AUTHORITIES: list[GovernedFactSource] = []


def _answer_validator(page: FlowPage, canonical: str, /, *, authority: GovernedFactSource) -> ValidationVerdict:
    """Record the authority the run supplied; refuse the token ``bad``."""
    _ANSWER_VALIDATOR_AUTHORITIES.append(authority)
    if canonical == "bad":
        return ValidationVerdict.failed("test.engine.answer_refused", page_id=page.id)
    return ValidationVerdict.passed()


register_answer_validator(_ANSWER_VALIDATOR_ID, _answer_validator)


class _Answers(BaseModel):
    """Trivial answers model; only the type identity is consumed."""


_FULL_CHECKPOINT: dict[FlowMode, CheckpointAvailability] = {
    FlowMode.CREATE: CheckpointAvailability.AVAILABLE,
    FlowMode.MODIFY: CheckpointAvailability.UNAVAILABLE,
}


def _definition(sections: tuple[FlowSection, ...]) -> FlowDefinition:
    return FlowDefinition(
        id="flows.test.flow",
        title=copy_ref(),
        description=copy_ref(),
        sections=sections,
        answers_model=_Answers,
        checkpoint=dict(_FULL_CHECKPOINT),
    )


def _visible_keys(definition: FlowDefinition, state: FlowState) -> list[str]:
    return [entry.key for entry in visible_sequence(definition, state)]  # type: ignore[arg-type]


# ── Navigation flow: gated dependent, canonicalising widgets ─────────────────
def _nav_definition() -> FlowDefinition:
    return _definition(
        (
            FlowSection(
                id="s1",
                title=copy_ref(),
                items=(
                    flow_page("p_name"),
                    flow_page(
                        "p_kind", widget=FlowWidgetKind.SELECT, choices=(flow_choice("alpha"), flow_choice("beta"))
                    ),
                    flow_page(
                        "p_detail",
                        visible_when=FlowCondition(page_id="p_kind", equals="alpha"),
                    ),
                    flow_page("p_confirm", widget=FlowWidgetKind.CONFIRM, answer_type=bool, required=False),
                    flow_page(
                        "p_tags",
                        widget=FlowWidgetKind.CHECKBOX,
                        choices=(flow_choice("x"), flow_choice("y"), flow_choice("z")),
                        required=False,
                    ),
                    flow_page("p_num", widget=FlowWidgetKind.INTEGER, answer_type=int, required=False),
                ),
            ),
        ),
    )


def test_start_places_cursor_on_first_visible_page() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)
    assert state.cursor == "p_name"
    assert state.visited == ("p_name",)
    # The gated dependent is hidden until its parent selects 'alpha'.
    assert "p_detail" not in _visible_keys(definition, state)


def test_next_and_boundary_stop_track_the_cursor() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = next_page(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.cursor == "p_kind"
    state = next_page(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.cursor == "p_confirm"  # p_detail hidden, skipped
    assert state.visited[-3:] == ("p_name", "p_kind", "p_confirm")

    # Walk to the final page; next_page at the end is a no-op.
    walked = state
    for _ in range(10):
        walked = next_page(definition, walked, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert walked.cursor == "p_num"
    assert next_page(definition, walked, checks=NO_FLOW_VALIDATOR_CHECKS).cursor == "p_num"


def test_jump_to_visible_page_and_refusal_on_hidden_target() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    jumped = jump_to(definition, state, "p_num")
    assert jumped.cursor == "p_num"

    # p_detail is not currently visible (p_kind unanswered) -> refusal.
    with pytest.raises(FlowNavigationError):
        jump_to(definition, state, "p_detail")


def test_answer_commit_canonicalises_confirm_checkbox_and_integer() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = answer(definition, state, "p_confirm", "yes", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["p_confirm"] == "true"
    assert page_status(state, "p_confirm") is PageStatus.ANSWERED

    state = answer(definition, state, "p_tags", "z, x", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["p_tags"] == "x,z"

    state = answer(definition, state, "p_num", "007", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["p_num"] == "7"


def test_failing_validation_leaves_prior_answer_and_records_verdicts() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = answer(definition, state, "p_kind", "alpha", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["p_kind"] == "alpha"

    rejected = answer(definition, state, "p_kind", "zzz", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert rejected.answers["p_kind"] == "alpha"  # prior answer retained
    assert "p_kind" in rejected.verdicts
    assert page_status(rejected, "p_kind") is PageStatus.INVALID


def test_changing_a_gating_answer_marks_dependent_stale_and_review_lists_it() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = answer(definition, state, "p_kind", "alpha", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert "p_detail" in _visible_keys(definition, state)
    state = answer(definition, state, "p_detail", "some detail", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert page_status(state, "p_detail") is PageStatus.ANSWERED

    # Flip the gate: the dependent leaves visibility but is preserved as stale.
    state = answer(definition, state, "p_kind", "beta", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert "p_detail" in state.stale
    assert "p_detail" not in _visible_keys(definition, state)

    projection = review(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)
    stale_rows = [row for row in projection.rows if row.key == "p_detail"]
    assert len(stale_rows) == 1
    assert stale_rows[0].status is PageStatus.STALE
    assert stale_rows[0].jumpable is False
    assert not projection.submit_eligible
    assert any(verdict.message_key == "flows.review.page_stale" for verdict in projection.blocking)


def test_reset_clears_one_answer_and_marks_dependents_stale() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(definition, state, "p_kind", "alpha", checks=NO_FLOW_VALIDATOR_CHECKS)
    state = answer(definition, state, "p_detail", "d", checks=NO_FLOW_VALIDATOR_CHECKS)

    state = reset_page(definition, state, "p_kind")
    assert "p_kind" not in state.answers
    assert "p_detail" in state.stale


def test_restart_wipes_state() -> None:
    definition = _nav_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(definition, state, "p_kind", "alpha", checks=NO_FLOW_VALIDATOR_CHECKS)
    state = answer(definition, state, "p_detail", "d", checks=NO_FLOW_VALIDATOR_CHECKS)
    state = next_page(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)

    restarted = restart_flow(definition, state)
    assert restarted.answers == {}
    assert restarted.stale == frozenset()
    assert restarted.cursor == "p_name"
    assert restarted.visited == ("p_name",)


# ── Repeating groups ─────────────────────────────────────────────────────────
def _repeat_definition() -> FlowDefinition:
    return _definition(
        (
            FlowSection(
                id="s",
                title=copy_ref(),
                items=(
                    flow_page("p_count", widget=FlowWidgetKind.INTEGER, answer_type=int),
                    FlowRepeatingGroup(
                        id="grp",
                        title=copy_ref(),
                        count_from="p_count",
                        pages=(flow_page("g_a"),),
                    ),
                ),
            ),
        ),
    )


def test_count_answer_expands_instances_keyed_by_group_index_page() -> None:
    definition = _repeat_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = answer(definition, state, "p_count", "2", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.instance_counts["grp"] == 2
    assert _visible_keys(definition, state) == ["p_count", "grp#0.g_a", "grp#1.g_a"]

    state = answer(definition, state, "grp#0.g_a", "first", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["grp#0.g_a"] == "first"
    assert page_status(state, "grp#0.g_a") is PageStatus.ANSWERED


def test_shrinking_count_marks_orphaned_instance_answers_stale() -> None:
    definition = _repeat_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)
    state = answer(definition, state, "p_count", "2", checks=NO_FLOW_VALIDATOR_CHECKS)
    state = answer(definition, state, "grp#0.g_a", "a", checks=NO_FLOW_VALIDATOR_CHECKS)
    state = answer(definition, state, "grp#1.g_a", "b", checks=NO_FLOW_VALIDATOR_CHECKS)

    state = answer(definition, state, "p_count", "1", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.instance_counts["grp"] == 1
    assert "grp#1.g_a" in state.stale
    assert "grp#0.g_a" not in state.stale


# ── Compare-select deferral ──────────────────────────────────────────────────
def _compare_definition() -> FlowDefinition:
    return _definition(
        (
            FlowSection(
                id="s",
                title=copy_ref(),
                items=(
                    flow_page(
                        "p_cmp",
                        widget=FlowWidgetKind.COMPARE_SELECT,
                        choices=(
                            flow_choice("cand_a", provenance=copy_ref("prov.a")),
                            flow_choice("cand_b", provenance=copy_ref("prov.b")),
                        ),
                    ),
                ),
            ),
        ),
    )


def test_compare_select_defer_marks_deferred_and_blocks_submission() -> None:
    definition = _compare_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    state = answer(definition, state, "p_cmp", DEFER_TOKEN, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert state.answers["p_cmp"] == DEFER_TOKEN
    assert page_status(state, "p_cmp") is PageStatus.DEFERRED

    projection = review(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert not projection.submit_eligible
    assert any(verdict.message_key == "flows.review.page_deferred" for verdict in projection.blocking)
    with pytest.raises(FlowSubmitError):
        assert_submit_eligible(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)

    # Resolving the deferral to a real candidate clears the block.
    resolved = answer(definition, state, "p_cmp", "cand_a", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert page_status(resolved, "p_cmp") is PageStatus.ANSWERED
    assert review(definition, resolved, checks=NO_FLOW_VALIDATOR_CHECKS).submit_eligible


# ── Section-exit gating across a section boundary ────────────────────────────
def _section_exit_definition() -> FlowDefinition:
    return _definition(
        (
            FlowSection(
                id="s_a",
                title=copy_ref(),
                items=(flow_page("p_a"),),
                exit_validator_ids=(_SECTION_EXIT_VALIDATOR_ID,),
            ),
            FlowSection(
                id="s_b",
                title=copy_ref(),
                items=(flow_page("p_b", required=False),),
            ),
        ),
    )


def test_section_exit_validator_blocks_boundary_then_clears_after_fix() -> None:
    definition = _section_exit_definition()
    checks = FlowValidatorChecks.governed(authority=pinned_operation_for_tests())
    state = start_flow(definition, mode=FlowMode.CREATE)
    assert state.cursor == "p_a"

    # p_a unanswered -> crossing into s_b runs the exit validator, which fails.
    blocked = next_page(definition, state, checks=checks)
    assert blocked.cursor == "p_a"  # cursor held at the boundary
    section_key = f"{SECTION_VERDICT_PREFIX}s_a"
    assert section_key in blocked.verdicts

    # Answer p_a; the boundary now clears and the cursor advances.
    fixed = answer(definition, blocked, "p_a", "present", checks=NO_FLOW_VALIDATOR_CHECKS)
    advanced = next_page(definition, fixed, checks=checks)
    assert advanced.cursor == "p_b"
    assert section_key not in advanced.verdicts


def _answer_validator_definition() -> FlowDefinition:
    page = flow_page("p_checked").model_copy(update={"answer_validator_ids": (_ANSWER_VALIDATOR_ID,)})
    return _definition((FlowSection(id="s", title=copy_ref(), items=(page,)),))


def test_an_answer_validator_runs_against_the_authority_the_checks_carry() -> None:
    definition = _answer_validator_definition()
    authority = pinned_operation_for_tests()
    checks = FlowValidatorChecks.governed(authority=authority)
    state = start_flow(definition, mode=FlowMode.CREATE)
    _ANSWER_VALIDATOR_AUTHORITIES.clear()

    refused = answer(definition, state, "p_checked", "bad", checks=checks)
    assert "p_checked" not in refused.answers
    assert [verdict.message_key for verdict in refused.verdicts["p_checked"]] == ["test.engine.answer_refused"]
    committed = answer(definition, state, "p_checked", "good", checks=checks)
    assert committed.answers["p_checked"] == "good"
    assert [authority, authority] == _ANSWER_VALIDATOR_AUTHORITIES


def test_a_run_without_checks_refuses_a_definition_that_names_an_answer_validator() -> None:
    """The no-checks variant resolves no answer validator either; a named one is a program fault."""
    definition = _answer_validator_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)
    _ANSWER_VALIDATOR_AUTHORITIES.clear()

    with pytest.raises(InternalInvariantError, match=_ANSWER_VALIDATOR_ID):
        answer(definition, state, "p_checked", "good", checks=NO_FLOW_VALIDATOR_CHECKS)
    assert _ANSWER_VALIDATOR_AUTHORITIES == []


def test_a_run_without_checks_refuses_a_definition_that_names_a_cross_field_validator() -> None:
    """The no-checks variant never resolves a validator; a named one is a program fault."""
    definition = _section_exit_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    with pytest.raises(InternalInvariantError, match=_SECTION_EXIT_VALIDATOR_ID):
        next_page(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)


# ── Submit gate ──────────────────────────────────────────────────────────────
def _submit_definition() -> FlowDefinition:
    return _definition(
        (FlowSection(id="s", title=copy_ref(), items=(flow_page("p_only"),)),),
    )


def test_submit_gate_refuses_until_required_pages_are_answered() -> None:
    definition = _submit_definition()
    state = start_flow(definition, mode=FlowMode.CREATE)

    with pytest.raises(FlowSubmitError):
        assert_submit_eligible(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)

    answered = answer(definition, state, "p_only", "value", checks=NO_FLOW_VALIDATOR_CHECKS)
    projection = assert_submit_eligible(definition, answered, checks=NO_FLOW_VALIDATOR_CHECKS)
    assert projection.submit_eligible
    assert projection.required_remaining == 0


def test_review_projection_refuses_contradictory_derived_state() -> None:
    """Direct construction cannot contradict the review rows or their failures."""
    definition = _submit_definition()
    projection = review(definition, start_flow(definition, mode=FlowMode.CREATE), checks=NO_FLOW_VALIDATOR_CHECKS)
    document: dict[str, Any] = dict(projection.model_dump())

    with pytest.raises(ValidationError, match="answered_count"):
        ReviewProjection.model_validate({**document, "answered_count": 1})
    with pytest.raises(ValidationError, match="required_remaining"):
        ReviewProjection.model_validate({**document, "required_remaining": 0})
    with pytest.raises(ValidationError, match="blocking verdicts"):
        ReviewProjection.model_validate({**document, "blocking": ()})
    with pytest.raises(ValidationError, match="submit_eligible"):
        ReviewProjection.model_validate({**document, "submit_eligible": True})
    with pytest.raises(ValidationError, match="flow_verdicts"):
        ReviewProjection.model_validate({**document, "flow_verdicts": (ValidationVerdict.passed(),)})


def test_review_projection_preserves_flow_verdict_refusal_precedence() -> None:
    """The first validator stage remains the flow-verdict coherence guard."""
    definition = _submit_definition()
    projection = review(definition, start_flow(definition, mode=FlowMode.CREATE), checks=NO_FLOW_VALIDATOR_CHECKS)
    document: dict[str, Any] = dict(projection.model_dump())

    with pytest.raises(ValidationError, match="flow_verdicts"):
        ReviewProjection.model_validate(
            {
                **document,
                "flow_verdicts": (ValidationVerdict.passed(),),
                "answered_count": 1,
                "required_remaining": 0,
                "blocking": (),
                "submit_eligible": True,
            },
        )


def test_derived_review_projection_round_trips() -> None:
    """A production-derived complete review remains valid through JSON round-trip."""
    definition = _submit_definition()
    state = answer(
        definition, start_flow(definition, mode=FlowMode.CREATE), "p_only", "value", checks=NO_FLOW_VALIDATOR_CHECKS
    )
    projection = review(definition, state, checks=NO_FLOW_VALIDATOR_CHECKS)

    assert ReviewProjection.model_validate_json(projection.model_dump_json()) == projection


def test_a_gated_page_in_an_instance_holds_on_its_own_sibling_and_fails_without_the_parent_answer() -> None:
    gated = flow_page("p_detail", visible_when=FlowCondition(page_id="p_kind", equals="alpha"))
    prefix = "grp#1"
    assert page_visible(gated, {"grp#1.p_kind": "alpha"}, instance_prefix=prefix)
    # Another instance's answer is not this instance's sibling.
    assert not page_visible(gated, {"grp#0.p_kind": "alpha"}, instance_prefix=prefix)
    assert not page_visible(gated, {"grp#1.p_kind": "beta"}, instance_prefix=prefix)
    assert not page_visible(gated, {}, instance_prefix=prefix)
    # A top-level answer is the fallback only when the instance states none.
    assert page_visible(gated, {"p_kind": "alpha"}, instance_prefix=prefix)
    assert not page_visible(gated, {"p_kind": "alpha", "grp#1.p_kind": "beta"}, instance_prefix=prefix)


def test_an_ungated_page_is_visible_and_a_contains_clause_reads_the_comma_joined_tokens() -> None:
    assert page_visible(flow_page("p_free"), {}, instance_prefix=None)
    tagged = flow_page("p_tagged", visible_when=FlowCondition(page_id="p_tags", contains="y"))
    assert page_visible(tagged, {"p_tags": "x, y"}, instance_prefix=None)
    assert not page_visible(tagged, {"p_tags": "x,z"}, instance_prefix=None)
