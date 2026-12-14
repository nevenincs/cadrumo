"""The goods-only member-state identification fact resolves in every supported filing year.

The Protocolo sobre Irlanda/Irlanda del Norte, art. 8, keeps Northern Ireland in
the Union IVA rules for goods and not for services, and the Modelo 349
instructions refuse the ``XI`` prefix for the service claves ``S`` and ``I``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest

from ..authority import PinnedAuthorityOperation, bundled_indexed_authority
from ..eu_member_state_catalogue import require_eu_member_state
from ..eu_member_state_goods_only import resolve_goods_only_identification
from .authored_editions import filing_year_envelope
from .fact_scope import outside_governed_fact_validation

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


@pytest.fixture
def authority_operation() -> Iterator[PinnedAuthorityOperation]:
    with bundled_indexed_authority().operation() as operation:
        yield operation


@pytest.mark.parametrize("year", filing_year_envelope().years)
def test_northern_ireland_reaches_the_349_for_goods_only_in_every_supported_year(
    year: int,
    authority_operation: PinnedAuthorityOperation,
) -> None:
    on = date(year, 6, 30)
    with outside_governed_fact_validation():
        goods_only = resolve_goods_only_identification(effective_date=on, authority=authority_operation)
        xi = require_eu_member_state("XI", effective_date=on, authority=authority_operation)
        france = require_eu_member_state("FR", effective_date=on, authority=authority_operation)

    assert goods_only.member_states == frozenset({xi})
    assert goods_only.service_claves == frozenset({"S", "I"})
    assert not goods_only.admits(xi, "S")
    assert not goods_only.admits(xi, "I")
    assert goods_only.admits(xi, "E")
    assert goods_only.admits(france, "S")
