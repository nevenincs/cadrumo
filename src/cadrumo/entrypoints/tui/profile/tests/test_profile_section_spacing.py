"""Closed profile sections sit together as a contents list; an open one keeps its gap below."""

from __future__ import annotations

from itertools import pairwise

import pytest

from .....application.user_profile.overview import ProfileFieldView, ProfileOverview, ProfileSectionView
from .....domain.user_profile.values import ProfileSetupState
from ...components.host import ScreenHostApp
from ...components.widgets import DisclosureGroup
from ...tests.settling import settle
from ..overview import ProfileManagerScreen

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_PROFILE = "00000000-0000-4000-8000-0000000000a2"
_KEYS = ("identidad", "contacto", "residencia", "censo")


def _section(key: str, *, required_missing: bool) -> ProfileSectionView:
    field = ProfileFieldView(
        path=f"{key}.campo",
        label=f"Campo {key}",
        value=None if required_missing else "valor",
        masked=False,
        required=required_missing,
    )
    return ProfileSectionView(key=key, title=key.title(), summary="", repeatable=False, fields=(field,))


def _overview() -> ProfileOverview:
    sections = tuple(_section(key, required_missing=key == _KEYS[-1]) for key in _KEYS)
    return ProfileOverview(
        profile_id=_PROFILE,
        record_revision=1,
        content_digest="b" * 64,
        label="Profile",
        setup_state=ProfileSetupState.COMPLETE,
        sections=sections,
        missing_required=(f"{_KEYS[-1]}.campo",),
    )


@pytest.mark.asyncio
async def test_closed_sections_follow_each_other_with_no_blank_band_between_titles() -> None:
    overview = _overview()
    screen = ProfileManagerScreen(overview, persist=lambda *_args: overview)
    async with ScreenHostApp(screen).run_test(size=(100, 80)) as pilot:
        await settle(pilot)
        folds = [screen.query_one(f"#fold-{key}", DisclosureGroup) for key in _KEYS]
        regions = [fold.region for fold in folds]
        collapsed = [fold.collapsed for fold in folds]

    assert collapsed == [True, True, True, False], "only the section owing a required answer starts open"
    for upper, lower in pairwise(regions):
        # A closed section is its rule and its title, and the next one starts on the row after.
        assert upper.height == 2, upper
        assert lower.y == upper.bottom, (upper, lower)
