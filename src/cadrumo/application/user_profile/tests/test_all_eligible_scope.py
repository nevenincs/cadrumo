"""A scope of all eligible operations: what it covers is resolved where it is evaluated, and fails closed unresolved."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, OperationsMode

from ..access_policy import intersect_scopes, intersect_scopes_within, scope_is_subset

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_READ = "domain.records.read"
_WRITE = "domain.records.write"
_PERSONS = "domain.persons.act"


def _scope(*operations: str, mode: OperationsMode = OperationsMode.LISTED) -> AccessScope:
    return AccessScope(
        operations=frozenset(operations),
        actions=frozenset({AccessAction.SUBMIT, AccessAction.RESULT}),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=True,
        operations_mode=mode,
    )


_ALL = _scope(mode=OperationsMode.ALL_ELIGIBLE)
_ELIGIBLE = frozenset({_READ, _WRITE})
"""What the policy table would open to an outside agent here: the person's act is not among them."""


def test_a_scope_of_all_eligible_operations_lists_none() -> None:
    with pytest.raises(ValidationError, match="lists none"):
        _scope(_READ, mode=OperationsMode.ALL_ELIGIBLE)


def test_a_listed_scope_is_written_exactly_as_before_the_mode_existed() -> None:
    """Stored scopes and the digests over them keep their bytes; only the new mode is written."""
    listed = _scope(_READ).model_dump_json()
    assert "operations_mode" not in listed
    assert AccessScope.model_validate_json(listed) == _scope(_READ)
    written = _ALL.model_dump_json()
    assert '"operations_mode":"all_eligible"' in written
    assert AccessScope.model_validate_json(written) == _ALL


def test_a_listed_operation_narrows_all_eligible_only_when_it_is_eligible() -> None:
    assert scope_is_subset(_scope(_READ, _WRITE), _ALL, eligible=_ELIGIBLE)
    assert not scope_is_subset(_scope(_READ, _PERSONS), _ALL, eligible=_ELIGIBLE)


def test_an_unresolved_all_eligible_parent_covers_no_listed_operation() -> None:
    assert not scope_is_subset(_scope(_READ), _ALL)
    assert scope_is_subset(_scope(), _ALL)


def test_all_eligible_narrows_itself_and_no_list() -> None:
    """No list covers what an upgrade registers later, however much it lists."""
    assert scope_is_subset(_ALL, _ALL)
    assert not scope_is_subset(_ALL, _scope(_READ, _WRITE, _PERSONS), eligible=_ELIGIBLE)


def test_a_listed_scope_keeps_its_subset_rule() -> None:
    assert scope_is_subset(_scope(_READ), _scope(_READ, _WRITE))
    assert not scope_is_subset(_scope(_READ, _PERSONS), _scope(_READ, _WRITE))


def test_intersecting_all_eligible_scopes_keeps_the_mode() -> None:
    both = intersect_scopes((_ALL, _ALL))
    assert both.operations_mode is OperationsMode.ALL_ELIGIBLE
    assert both.operations == frozenset()


def test_intersecting_with_a_list_keeps_only_the_listed_eligible_operations() -> None:
    narrowed = intersect_scopes((_ALL, _scope(_READ, _PERSONS)), eligible=_ELIGIBLE)
    assert narrowed.operations_mode is OperationsMode.LISTED
    assert narrowed.operations == frozenset({_READ})
    assert intersect_scopes((_ALL, _scope(_READ))).operations == frozenset()


def test_the_named_intersection_resolves_all_eligible_for_the_named_operation_only() -> None:
    for named, expected in ((_READ, {_READ}), (_PERSONS, set())):
        within = intersect_scopes_within(
            (_ALL, _ALL),
            operations=frozenset({named}),
            disclosures=frozenset(),
            eligible=_ELIGIBLE & {named},
        )
        assert within.operations == expected, named
        assert within.operations_mode is OperationsMode.LISTED
