"""A blocked status reports a fact the status item names on the facts page as present."""

from __future__ import annotations

import pytest

from ..status_rendering import blocked_readiness_status

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def test_a_fact_listed_on_the_facts_page_is_present_and_an_absent_one_missing() -> None:
    result, lines = blocked_readiness_status(
        active_profile="Editor",
        profile_id=None,
        values={"identity.tax_id": ""},
        precondition_action=None,
        listed_on_facts_page=frozenset({"activities.description"}),
    )

    assert result.activity_present is True
    assert result.tax_id_present is False
    assert "activities.description\tpresent" in lines
    assert "identity.tax_id\tmissing" in lines
