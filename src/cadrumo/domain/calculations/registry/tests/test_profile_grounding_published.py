"""The installed authority publishes the profile grounding index its own registry walk inverts.

The bundled authority is read through the real runtime reader: the published
rows are used without decoding a revision, and they equal what inverting every
published revision's profile bindings yields.
"""

from __future__ import annotations

import pytest

from .. import profile_grounding
from ..authority import bundled_indexed_authority
from ..profile_grounding import build_profile_grounding_index, derive_profile_grounding, published_profile_grounding

pytestmark = [pytest.mark.unit, pytest.mark.hex_domain]


def test_the_installed_authority_publishes_the_grounding_its_registry_walk_inverts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(profile_grounding, "_grounding_index_cache", {})
    with bundled_indexed_authority().operation() as operation:
        published = published_profile_grounding(operation)
        index = build_profile_grounding_index(operation)
        walked = derive_profile_grounding(operation)

    assert published is not None, "the installed authority publishes no usable profile grounding; republish it"
    assert published.members, "the installed registry consumes no profile key"
    assert published.members == walked.members
    assert published.contract == walked.contract
    assert sorted(index) == sorted(walked.members)
    for key, grounding in index.items():
        members = walked.members[key]
        assert tuple(code.value for code in grounding.modelos) == members.modelos
        assert grounding.legal_refs == members.legal_refs
        assert grounding.source_refs == members.source_refs
