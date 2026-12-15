"""Generation-pinned governed-fact scope for the contribuyente domain tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from ...calculations.registry.authority import PinnedAuthorityOperation, bundled_indexed_authority


@pytest.fixture(scope="module", autouse=True)
def governed_fact_scope() -> Iterator[PinnedAuthorityOperation]:
    """Project registry tokens through one pinned authority generation per module."""
    with bundled_indexed_authority().operation() as operation:
        yield operation
