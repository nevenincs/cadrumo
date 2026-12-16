"""An imputation election patched for one ejercicio is stored, calculated with and served for that ejercicio only.

The patch is the real ``user-profile.patch`` writer against an encrypted profile, and
the facts view is read the way every surface reads it.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

import pytest

from cadrumo.application.aggregation.renta_imputation import ActivityImputationCriterion
from cadrumo.application.user_profile.view_operation import (
    ProfileViewFactItem,
    ProfileViewOperationRequest,
    ProfileViewPageKind,
)
from cadrumo.application.user_profile.view_reader import read_profile_view_page
from cadrumo.application.wizard.imputation_election import ACCOUNTING_PROFILE_PATH, CRITERION_PROFILE_PATH
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope

from .test_wizard_imputation_election import _election, _facts_at, _World, world

__all__ = ["world"]

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_ELECTED = filing_year_envelope().horizon - 1
_NEXT = _ELECTED + 1


def _served(world: _World) -> dict[str, ProfileViewFactItem]:
    page = read_profile_view_page(
        ProfileViewOperationRequest(profile_id=UUID(world.profile_id), page_kind=ProfileViewPageKind.FACTS),
        authority_operation=world.operation,
    )
    return {item.path: item for item in page.items if isinstance(item, ProfileViewFactItem)}


def _stated(item: ProfileViewFactItem) -> list[tuple[int, str]]:
    return [(statement.ejercicio, statement.value) for statement in item.statements]


def test_an_election_patched_for_one_ejercicio_is_read_for_it_and_not_for_the_next(world: _World) -> None:
    record = world.patch(_election(world, _ELECTED, "devengo"))

    assert _facts_at(record, CRITERION_PROFILE_PATH) == [
        (date(_ELECTED, 1, 1), date(_ELECTED, 12, 31), "devengo"),
    ]
    criteria = world.criteria()
    assert criteria.declared(_ELECTED) is ActivityImputationCriterion.DEVENGO
    assert criteria.declared(_NEXT) is None
    assert criteria.legal_default_applies(_NEXT, authority=world.operation)
    assert not criteria.legal_default_applies(_ELECTED, authority=world.operation)


def test_the_facts_view_names_the_ejercicio_each_statement_is_for(world: _World) -> None:
    world.patch(_election(world, _ELECTED, "cobros_y_pagos", accounting="false"))
    world.patch(_election(world, _NEXT, "cobros_y_pagos"))

    served = _served(world)

    assert _stated(served[CRITERION_PROFILE_PATH]) == [(_ELECTED, "cobros_y_pagos"), (_NEXT, "cobros_y_pagos")]
    assert _stated(served[ACCOUNTING_PROFILE_PATH]) == [(_ELECTED, "false")]


def test_a_fact_that_states_no_ejercicio_is_served_without_statements(world: _World) -> None:
    world.patch(_election(world, _ELECTED, "devengo"))

    others = [item for path, item in _served(world).items() if path != CRITERION_PROFILE_PATH]

    assert others
    assert all("statements" not in item.model_dump() for item in others)
