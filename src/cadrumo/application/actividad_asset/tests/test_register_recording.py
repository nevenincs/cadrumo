"""The Assets fixtures' scenario register is what the real register answers for its steps.

The producer ``native/desktop/frontend/scripts/assets_register.py`` records the replay
into the build tree; these tests replay the committed scenario directly.
"""

from __future__ import annotations

import json
from datetime import date
from functools import cache
from typing import Any

import pytest

from ....domain.calculations.registry.authority import bundled_indexed_authority
from .register_recording_support import committed_scenario, recording, replayed_register

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]


@cache
def _recorded() -> dict[str, dict[str, Any]]:
    return recording(*committed_scenario())


def test_every_committed_element_is_recorded_under_its_own_name() -> None:
    _frame, elements = committed_scenario()
    recorded = _recorded()

    assert elements, "no element is committed"
    assert {row["asset_id"] for row in recorded["register"]["list"]} == {item["asset_id"] for item in elements}
    assert set(recorded) == {"register", *(item["asset_id"] for item in elements)}


def test_the_recording_stands_on_the_scenario_day_and_lists_only_admitted_years() -> None:
    frame, _elements = committed_scenario()
    register = _recorded()["register"]

    answered = {year for row in register["list"] for year in (*row["years"], *row["projected_years"])}

    assert register["today"] == frame["today"]
    assert register["default_year"] in register["years"]
    assert set(register["years"]) <= answered
    assert {option["tax_year"] for option in register["form_options"]} == answered


def test_every_year_a_plan_reaches_has_its_form_options_recorded() -> None:
    register = _recorded()["register"]
    reached = {
        row["tax_year"]
        for asset_id, element in _recorded().items()
        if asset_id != "register"
        for row in element["rows"]
    }
    recorded_years = {option["tax_year"] for option in register["form_options"]}
    projected = {year for row in register["list"] for year in row["projected_years"]}
    with bundled_indexed_authority().operation() as operation:
        floor = operation.supported_filing_years().floor

    assert projected, "no element reaches a projected year, so the projection is untested"
    assert projected <= recorded_years, "a projected year the list names has no recorded options"
    assert {year for year in reached if year >= floor} <= recorded_years
    below = {year for year in reached if year < floor}
    assert below, "no plan reaches below the floor, so its projection is untested"
    assert below <= recorded_years


def test_a_payment_the_register_offers_names_its_purchase_invoice() -> None:
    register = _recorded()["register"]
    offered = [found for found in register["candidates"] if found["evidence_fingerprint"] is not None]

    assert offered, "no payment the register offers carries purchase evidence"
    for candidate in offered:
        assert candidate["invoice_evidence_id"] == candidate["evidence_fingerprint"]
        assert candidate["non_deductible_iva_state"] == "known"
        assert candidate["non_deductible_iva"] is not None
    unknown = [found for found in register["candidates"] if found["evidence_fingerprint"] is None]
    assert unknown, "every payment carries evidence, so the unknown state is untested"


def test_every_payment_the_scenario_states_is_recorded_under_its_own_name() -> None:
    frame, elements = committed_scenario()
    recorded = _recorded()["register"]["payments"]

    assert {found["provider_id"] for found in recorded} == {
        *(payment["provider_id"] for payment in frame["payments"]),
        *(element["asset_id"] for element in elements),
    }
    owned = {found["provider_id"]: found for found in recorded if found["asset_id"] is not None}
    assert set(owned) == {element["asset_id"] for element in elements}
    for element in elements:
        stated = element["purchase"].get("description", element["asset_id"])
        assert owned[element["asset_id"]]["description"] == stated
    offered = {found["transaction_id"] for found in _recorded()["register"]["candidates"]}
    assert offered.isdisjoint({found["transaction_id"] for found in owned.values()})


def test_a_correction_leaves_the_claim_it_changed_stale() -> None:
    events = _recorded()["servidor"]["events"]

    claims = [event for event in events if event["event_kind"] == "claim_recorded"]
    assert [event["claim"]["stale_reason"] for event in claims] == ["revision_changed"]
    assert not claims[0]["claim"]["matches_current_schedule"]


def test_every_offered_forecast_opens_where_the_plan_leaves_a_span_open() -> None:
    """A recorded charge covers a span the plan leaves open, or its first part.

    The Modelo 130 handoff asks for the part of an open span that falls inside a
    quarter, so a charge is recorded for each open span clipped at a quarter's
    boundary as well as whole. Every recorded span still opens where the plan
    leaves one open and ends no later. A span the register refuses a charge for,
    such as one its method leaves to the person, is recorded for none.
    """
    offered = 0
    for asset_id, element in _recorded().items():
        if asset_id == "register":
            continue
        open_spans = {
            interval["covered_from"]: interval["covered_until"]
            for row in element["rows"]
            for interval in row["claimable_intervals"]
        }
        for span in element["forecasts"]:
            start, end = span.split("/")
            assert start in open_spans, f"{asset_id}: {span} opens where no span of the plan does"
            assert end <= open_spans[start], f"{asset_id}: {span} runs past the span the plan leaves open"
            offered += 1
    assert offered > 0, "the register answered no charge at all"


def test_the_replay_is_deterministic() -> None:
    assert json.dumps(recording(*committed_scenario()), sort_keys=True) == json.dumps(_recorded(), sort_keys=True)


def test_a_step_that_neither_creates_claims_nor_corrects_is_refused() -> None:
    frame, elements = committed_scenario()
    first = elements[0]
    broken = {**first, "steps": [*first["steps"], {"recorded_at": first["steps"][-1]["recorded_at"], "baja": {}}]}

    with pytest.raises(ValueError, match="a step creates, claims or corrects"):
        replayed_register(frame, (broken,))


def test_a_claim_below_the_first_admitted_year_is_recorded() -> None:
    frame, elements = committed_scenario()
    first = elements[0]
    created = first["steps"][0]
    with bundled_indexed_authority().operation() as operation:
        below = operation.supported_filing_years().floor - 1
    early = {
        "recorded_at": created["recorded_at"],
        "claim": {"covered_from": date(below, 1, 1).isoformat(), "covered_through": date(below, 12, 31).isoformat()},
    }

    replayed_register(frame, ({**first, "steps": [created, early]},))


def test_a_claim_for_the_year_after_the_horizon_is_recorded() -> None:
    frame, elements = committed_scenario()
    # An element with no baja and value still pending in the year after the horizon.
    first = next(element for element in elements if element["asset_id"] == "furgoneta")
    created = first["steps"][0]
    with bundled_indexed_authority().operation() as operation:
        beyond = operation.supported_filing_years().horizon + 1
    late = {
        "recorded_at": created["recorded_at"],
        "claim": {"covered_from": date(beyond, 1, 1).isoformat(), "covered_through": date(beyond, 12, 31).isoformat()},
    }

    replayed_register(frame, ({**first, "steps": [created, late]},))
