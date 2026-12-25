"""Every operation the palette and the Operations view offer is listed by its name, in the person's language.

``tr`` does not raise on a missing key: it humanises the last dotted segment,
so an unworded operation would read "Name" in every language and nothing
would fail. The coverage tests read the catalogues themselves, and the set
they require is whatever the production registry publishes, so an operation
registered later must be worded in every locale before this module passes.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import cast, override

import pytest
import yaml
from textual import events
from textual.app import App, ComposeResult
from textual.command import CommandList, CommandPalette
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static

from cadrumo_client.transport.frontend_client import FrontendClient

from .....application.operations.definition_wording import operation_name
from .....application.search.workbench import WorkbenchDestinationAdmissionState, WorkbenchSearchService
from .....core.config import override_settings
from ....tests.production_operation_registry import production_operation_registry
from ...navigation import (
    TUI_DESTINATION_CATALOGUE,
    TuiDestinationAdmissionV1,
    TuiDestinationCatalogueV1,
    TuiNavigationTargetV1,
    TuiScreenContextV1,
    TuiScreenFactoryV1,
    build_destination_catalogue,
)
from ...palette_matching import AccentBlindMatcher
from ...tests.settling import settle, settle_until
from ..catalogue import OperationCatalogueSourceV1, OperationCatalogueV1, build_operation_catalogue
from ..destination import OPERATIONS_DESTINATION, OperationsCatalogueScreen, OperationsDestinationV1
from ..palette import WorkbenchOperationProviderV1

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_LOCALES = ("en", "es", "ca", "hu")
_LOCALES_ROOT = Path(__file__).resolve().parents[4] / "locales"


@lru_cache(maxsize=1)
def _catalogue() -> OperationCatalogueV1:
    return build_operation_catalogue(production_operation_registry())


@lru_cache(maxsize=len(_LOCALES))
def _locale(locale: str) -> dict[str, object]:
    loaded = yaml.safe_load((_LOCALES_ROOT / locale / "common.yml").read_text(encoding="utf-8"))
    return {str(key): value for key, value in loaded.items()}


def _resolve(locale: str, dotted: str) -> str:
    node: object = _locale(locale)
    for segment in dotted.split("."):
        if not isinstance(node, dict) or segment not in node:
            return ""
        node = node[segment]
    return node.strip() if isinstance(node, str) else ""


@pytest.mark.parametrize("locale", _LOCALES)
def test_every_offered_operation_has_a_name_and_a_description_in_this_locale(locale: str) -> None:
    entries = _catalogue().entries
    assert len(entries) > 200

    unworded = [
        f"{entry.definition_id}.{part}"
        for entry in entries
        for part in ("name", "description")
        if not _resolve(locale, f"operation.definition.{entry.definition_id}.{part}")
    ]
    unnamed_families = sorted(
        {entry.family for entry in entries if not _resolve(locale, f"operation.family.{entry.family}")}
    )

    assert not unworded, f"{locale} has no words for: {unworded}"
    assert not unnamed_families, f"{locale} has no family name for: {unnamed_families}"


@pytest.mark.parametrize("locale", _LOCALES)
def test_no_operation_word_outlives_its_operation(locale: str) -> None:
    """Words for an operation that is no longer registered read as coverage while naming nothing."""
    entries = _catalogue().entries
    offered = {entry.definition_id for entry in entries}
    families = {entry.family for entry in entries}
    operation = _locale(locale)["operation"]
    assert isinstance(operation, dict)

    def worded(prefix: str, node: object) -> set[str]:
        if not isinstance(node, dict):
            return set()
        found: set[str] = {prefix} if "name" in node else set()
        for key, child in node.items():
            if key not in {"name", "description"}:
                found |= worded(f"{prefix}.{key}" if prefix else str(key), child)
        return found

    assert worded("", operation["definition"]) <= offered
    assert set(cast(dict[str, object], operation["family"])) <= families


@pytest.mark.parametrize("locale", ("es", "ca", "hu"))
def test_the_descriptions_are_translated_rather_than_left_in_english(locale: str) -> None:
    untranslated = [
        entry.definition_id
        for entry in _catalogue().entries
        if _resolve(locale, f"operation.definition.{entry.definition_id}.description")
        == _resolve("en", f"operation.definition.{entry.definition_id}.description")
    ]

    assert not untranslated


@pytest.mark.parametrize("locale", _LOCALES)
def test_the_words_show_no_operation_identifier(locale: str) -> None:
    with override_settings(cadrumo_output_language=locale):
        shown = [(entry.definition_id, entry.text, entry.family_name) for entry in _catalogue().entries]

    leaking = [definition_id for definition_id, text, family in shown if definition_id in text or "." in family]

    assert not leaking


def _admitted(source: OperationCatalogueSourceV1) -> TuiDestinationCatalogueV1:
    """Every destination admitted, the Operations one served by the real catalogue door."""

    def unopened(_context: TuiScreenContextV1) -> Screen[None]:  # the palette only records where it was sent
        raise AssertionError("no destination is opened here")

    factories: dict[str, TuiScreenFactoryV1] = {
        descriptor.destination: unopened for descriptor in TUI_DESTINATION_CATALOGUE
    }
    # The run form is never opened here, so the destination needs no admitted client.
    factories[OPERATIONS_DESTINATION] = OperationsDestinationV1(cast(FrontendClient, object()), source)
    return build_destination_catalogue(
        admissions={
            descriptor.destination: TuiDestinationAdmissionV1(
                destination=descriptor.destination, state=WorkbenchDestinationAdmissionState.AVAILABLE
            )
            for descriptor in TUI_DESTINATION_CATALOGUE
        },
        factories=factories,
    )


class _PaletteHost(App[None]):
    """A workbench root offering only the operation palette provider."""

    COMMANDS = {WorkbenchOperationProviderV1}

    def __init__(self) -> None:
        super().__init__()
        self._destinations = _admitted(OperationCatalogueSourceV1(production_operation_registry))
        self.targets: list[TuiNavigationTargetV1] = []

    @property
    def workbench_search_service(self) -> WorkbenchSearchService:
        return WorkbenchSearchService([])

    @property
    def workbench_search_refusal_code(self) -> str | None:
        return None

    @property
    def destination_catalogue(self) -> TuiDestinationCatalogueV1:
        return self._destinations

    def navigate_to(self, target: TuiNavigationTargetV1) -> None:
        self.targets.append(target)

    @override
    def compose(self) -> ComposeResult:
        yield Static("workbench")


async def _palette_lines(pilot, text: str) -> list[str]:
    await pilot.press("ctrl+p")
    await settle(pilot)
    palette = pilot.app.screen
    assert isinstance(palette, CommandPalette)
    palette.query_one(Input).post_message(events.Paste(text))
    listing = palette.query_one(CommandList)
    await settle_until(pilot, lambda: listing.option_count > 0, "palette lists operations", workers=False)
    await pilot.pause(0.5)
    return [
        str(getattr(listing.get_option_at_index(index).prompt, "plain", listing.get_option_at_index(index).prompt))
        for index in range(listing.option_count)
    ]


@pytest.mark.asyncio
async def test_the_palette_lists_google_operations_by_their_spanish_names() -> None:
    with override_settings(cadrumo_output_language="es"):
        async with _PaletteHost().run_test(size=(160, 50)) as pilot:
            lines = await _palette_lines(pilot, "Google")
        expected = operation_name("config.google.login")

    assert expected == "Iniciar sesión en Google"
    assert any(expected in line for line in lines)
    assert not any("config.google" in line for line in lines)
    assert not any("Sign in" in line for line in lines)


@pytest.mark.asyncio
async def test_the_palette_matches_spanish_words_without_their_accents() -> None:
    with override_settings(cadrumo_output_language="es"):
        async with _PaletteHost().run_test(size=(160, 50)) as pilot:
            lines = await _palette_lines(pilot, "iniciar sesion google")

    assert any("Iniciar sesión en Google" in line for line in lines)


@pytest.mark.parametrize("query", ["import statement", "iniciar sesion google", "e" * 200, "operacion de cuenta " * 10])
def test_a_long_query_is_scored_against_every_offered_operation(query: str) -> None:
    with override_settings(cadrumo_output_language="es"):
        matcher = AccentBlindMatcher(query)
        scores = {entry.text: matcher.match(entry.text) for entry in _catalogue().entries}

    assert len(scores) > 100
    if query == "iniciar sesion google":
        assert max(scores, key=lambda text: scores[text]).startswith("Iniciar sesión en Google")


class _OperationsHost(App[None]):
    """A root that opens the Operations view directly."""

    def on_mount(self) -> None:
        self.push_screen(
            OperationsCatalogueScreen(
                cast(FrontendClient, object()), OperationCatalogueSourceV1(production_operation_registry)
            )
        )


@pytest.mark.asyncio
async def test_the_operations_view_lists_names_and_families_in_spanish_without_identifiers() -> None:
    with override_settings(cadrumo_output_language="es"):
        async with _OperationsHost().run_test(size=(160, 50)) as pilot:
            await settle_until(
                pilot,
                lambda: (
                    isinstance(pilot.app.screen, OperationsCatalogueScreen) and pilot.app.screen._catalogue is not None
                ),
                "the catalogue is loaded",
                workers=False,
            )
            pilot.app.screen.query_one("#operations-search", Input).value = "google"
            await settle(pilot)
            listed = pilot.app.screen.query_one("#operations-list", OptionList)
            lines = [str(listed.get_option_at_index(index).prompt) for index in range(listed.option_count)]

    assert any(line.startswith("Cuenta de Google (") for line in lines)
    assert any("Iniciar sesión en Google" in line for line in lines)
    assert any("Cerrar sesión en Google" in line for line in lines)
    assert not any("config.google" in line or line.startswith("config ") for line in lines)
