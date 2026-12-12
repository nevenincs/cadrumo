"""The installed authority publishes each modelo's applicability rule as its revisions declare it."""

from __future__ import annotations

import pytest

from ..applicability_rule_publication import declared_applicability_fragment, published_applicability_fragment
from ..authority import bundled_indexed_authority

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_the_installed_authority_publishes_every_modelo_s_declared_applicability_rule() -> None:
    with bundled_indexed_authority().operation() as operation:
        modelos = operation.modelo_ids()
        published = {modelo: published_applicability_fragment(operation, modelo) for modelo in modelos}
        declared = {modelo: declared_applicability_fragment(operation, modelo) for modelo in modelos}

    unanswered = sorted(modelo for modelo, (answered, _fragment) in published.items() if not answered)
    assert not unanswered, f"the installed authority publishes no usable rule for {unanswered}; republish it"
    assert any(fragment is not None for _answered, fragment in published.values())
    for modelo in modelos:
        selected = declared[modelo]
        assert published[modelo][1] == (None if selected is None else selected[1]), modelo
