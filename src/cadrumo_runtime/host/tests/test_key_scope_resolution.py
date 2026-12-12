"""A key's stored scope is resolved against the live registry wherever it is evaluated.

A key of all eligible operations admits every operation open to an outside
agent and no person's act, and its disclosure categories release the
registered projections they consent to and no other category.
"""

from __future__ import annotations

from functools import cache
from uuid import uuid4

import pytest

from cadrumo.application.operations.person_acts import eligible_for_outside_agent, operation_policy_table
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.access_policy import intersect_scopes_within, scope_admits_operation
from cadrumo.application.user_profile.api_key_administration import default_api_key_scope
from cadrumo.entrypoints.operation_composition import build_production_operation_registry
from cadrumo_client.contracts.access_vocabulary import (
    AccessScope,
    DisclosureCategory,
    DisclosureCategoryGrant,
    DisclosurePermission,
)

from ..profile_scope import key_profile_scope

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_VIEW = "user-profile.view"


@cache
def _registry() -> OperationRegistry:
    return build_production_operation_registry()


def _key(categories: frozenset[DisclosureCategory]) -> tuple[AccessScope, DisclosureCategoryGrant]:
    stored = default_api_key_scope(None)
    destination = next(iter(stored.disclosure_categories)).destination_id
    grants = frozenset(DisclosureCategoryGrant(destination_id=destination, category=item) for item in categories)
    return stored.model_copy(update={"disclosure_categories": grants}), next(iter(grants))


def _released(key: AccessScope, permission: DisclosurePermission) -> bool:
    ceiling = key_profile_scope(_registry().public_contract_set, key)
    named = frozenset({_VIEW})
    bounded = intersect_scopes_within(
        (ceiling, key), operations=named, disclosures=frozenset({permission}), eligible=named
    )
    return permission in bounded.disclosures


def test_an_all_eligible_key_admits_every_open_operation_and_no_persons_act() -> None:
    key, _ = _key(frozenset(DisclosureCategory))
    table = operation_policy_table(_registry())
    admitted = {
        item
        for item, row in table.items()
        if scope_admits_operation(key, item, eligible=eligible_for_outside_agent(row))
    }
    opened = {item for item, row in table.items() if eligible_for_outside_agent(row)}
    assert _VIEW in admitted
    assert admitted == opened != set(table)


def test_a_key_releases_the_projections_its_categories_cover_and_no_other_category() -> None:
    key, grant = _key(frozenset({DisclosureCategory.PROFILE_VALUES}))
    projection = f"{_VIEW}.result"
    covered = DisclosurePermission(
        destination_id=grant.destination_id, projection_id=projection, category=grant.category
    )
    assert key.disclosures == frozenset()
    assert _released(key, covered)
    assert not _released(key, covered.model_copy(update={"category": DisclosureCategory.TAX_VALUES}))
    assert not _released(key, covered.model_copy(update={"destination_id": uuid4()}))
