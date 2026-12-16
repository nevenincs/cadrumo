"""Focused contracts for repository-owned production workbench fixtures."""

from __future__ import annotations

import ast
from typing import Any

import pytest
from textual.app import App
from textual.widgets import DataTable

from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.entrypoints.tui.tests.frame import geometry_band, screen_text
from cadrumo.entrypoints.tui.tests.workbench_fixtures import WORKBENCH_FIXTURES, WorkbenchFixtureScenario
from cadrumo.tests.persona_identities import identity_catalogue
from dev.paths import REPO_ROOT

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_FORBIDDEN_IMPORT_PARTS = frozenset({"adapter", "network", "filesystem", "random", "storage", "clock"})
_PROTECTED_SENTINELS = (
    next(identity.value for identity in identity_catalogue().identities if identity.primary),
    "SECRET_PROFILE_NAME",
    "PRIVATE_DOCUMENT_TEXT",
    "https://sede.example.invalid/private",
    "CERTIFICATE_PRIVATE_ID",
)


def _hosted(app: App[Any]) -> object:
    """Return the public hosted screen when the fixture uses ScreenHostApp."""
    return getattr(app, "hosted_screen", app)


def _projection_snapshot(app: App[Any]) -> str:
    """Capture only public projection JSON, never runtime/private attributes."""
    screen = _hosted(app)
    projection = getattr(screen, "projection", None)
    if projection is None:
        controller = getattr(screen, "controller", None)
        projection = getattr(controller, "projection", None)
    if projection is None:
        return type(screen).__qualname__
    return f"{type(screen).__qualname__}:{projection.model_dump_json()}"


def _visible_tables(app: App[Any]) -> tuple[DataTable[Any], ...]:
    """The tables the operator can actually see.

    The name was previously a lie: this returned every table on the screen,
    including the ones a screen hides when their zone is empty. A hidden table
    is `display: none` at size 0x0, and Textual still computes a scroll extent
    for it from its cell padding, so it reports horizontal overflow while
    painting nothing at all. Asserting geometry there tests a widget that does
    not exist on screen.

    That was latent rather than harmless: it went unnoticed only because Home's
    three lists happened to carry `cell_padding=0`, and it surfaced the moment
    table density became one shared token. Measured across every fixture at
    every supported width when this was written: 45 hidden tables report an
    overflow and NO displayed table does.
    """
    return tuple(table for table in app.screen.query(DataTable) if table.display)


def test_fixture_catalogue_has_stable_ids_metadata_and_closed_state_coverage() -> None:
    ids = tuple(spec.fixture_id for spec in WORKBENCH_FIXTURES)
    assert len(ids) == len(set(ids))
    assert ids == tuple(sorted(ids))
    assert all(
        spec.metadata == (("source", "application projection"), ("composition", "production screen"))
        for spec in WORKBENCH_FIXTURES
    )
    assert {spec.scenario for spec in WORKBENCH_FIXTURES} >= {
        WorkbenchFixtureScenario.READY,
        WorkbenchFixtureScenario.EMPTY,
        WorkbenchFixtureScenario.STALE,
        WorkbenchFixtureScenario.UNAVAILABLE,
        WorkbenchFixtureScenario.BLOCKED,
        WorkbenchFixtureScenario.REFUSAL,
        WorkbenchFixtureScenario.FAILURE,
    }
    surfaces = {spec.surface_id for spec in WORKBENCH_FIXTURES}
    assert {
        "home",
        "workbench-root",
        "declarations-calendar",
        "declarations-revisions",
        "declarations-filing-history",
        "declarations-modelo-launcher",
        "aeat-sync-overview",
        "aeat-sync-census",
        "aeat-sync-filed-declarations",
        "aeat-sync-notifications",
        "aeat-sync-evidence-comparison",
        "aeat-sync-reconciliation",
        "operation-modal",
    } <= surfaces


def test_fixture_builds_are_deterministic_and_redacted_by_public_screen_output(
    operation: PinnedAuthorityOperation,
) -> None:
    for spec in WORKBENCH_FIXTURES:
        first = spec.build(operation)
        second = spec.build(operation)
        assert _projection_snapshot(first) == _projection_snapshot(second), spec.fixture_id
        rendered = _projection_snapshot(first)
        assert all(secret not in rendered for secret in _PROTECTED_SENTINELS), spec.fixture_id


@pytest.mark.asyncio
@pytest.mark.parametrize("width", (80, 100, 120))
async def test_every_production_fixture_mounts_at_supported_width_without_geometry_defects(
    width: int, operation: PinnedAuthorityOperation
) -> None:
    for spec in WORKBENCH_FIXTURES:
        app = spec.build(operation)
        async with app.run_test(size=(width, 30)) as pilot:
            await pilot.pause()
            assert geometry_band(app, width) == [], spec.fixture_id
            assert all(table.max_scroll_x == 0 for table in _visible_tables(app)), spec.fixture_id
            assert all(len(table.columns) <= 8 for table in _visible_tables(app)), spec.fixture_id
            rendered = screen_text(app, width, 30)
            assert all(secret not in rendered for secret in _PROTECTED_SENTINELS), spec.fixture_id


def test_fixture_module_has_no_adapter_or_implicit_io_import_boundary() -> None:
    path = REPO_ROOT / "src" / "cadrumo" / "entrypoints" / "tui" / "tests" / "workbench_fixtures.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports = [node.module or "" for node in tree.body if isinstance(node, ast.ImportFrom)] + [
        alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names
    ]
    assert not any(any(part in module.casefold() for part in _FORBIDDEN_IMPORT_PARTS) for module in imports)
