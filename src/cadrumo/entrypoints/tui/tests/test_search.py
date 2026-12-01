"""Focused contracts for workbench-search and command-palette projection."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import override

import pytest
from textual.app import App, ComposeResult
from textual.command import DiscoveryHit, Hit
from textual.screen import Screen
from textual.widgets import Static

from ....application.search.workbench import (
    WorkbenchDestinationAdmission,
    WorkbenchDestinationAdmissionState,
    WorkbenchModeloAddress,
    WorkbenchSearchDocument,
    WorkbenchSearchKind,
    WorkbenchSearchLabelKey,
    WorkbenchSearchRequest,
    WorkbenchSearchService,
    WorkbenchSearchSource,
    WorkbenchSearchStatus,
)
from ....core.config import override_settings
from ....core.external_constants import SUPPORTED_OUTPUT_LANGUAGES
from ....core.i18n.render import I18N_STRICT_MISSING_KEYS, tr
from ....core.period import Period
from ....domain.modelos.codes import ModeloCode
from ..navigation import (
    TUI_DESTINATION_CATALOGUE,
    TuiActionCandidateV1,
    TuiDestinationAdmissionV1,
    TuiDestinationCatalogueV1,
    TuiNavigationTargetV1,
    TuiScreenContextV1,
    TuiScreenFactoryV1,
    build_destination_catalogue,
)
from ..search import (
    RESULT_STATUS_LOCALE_KEYS,
    WorkbenchCommandProviderV1,
    WorkbenchSearchProviderV1,
    destination_text,
    result_text,
    workbench_action_label,
)
from .settling import settle

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


class MarkerScreen(Screen[None]):
    """A screen returned by the injected destination-factory seam."""


def _factory(_context: TuiScreenContextV1) -> Screen[None]:
    """Return a screen without consulting application state."""
    return MarkerScreen()


def _catalogue(*, actions: tuple[TuiActionCandidateV1, ...] = ()) -> TuiDestinationCatalogueV1:
    """Build the complete admitted catalogue used by the real provider tests."""
    admissions: dict[str, TuiDestinationAdmissionV1 | WorkbenchDestinationAdmission] = {
        descriptor.destination: TuiDestinationAdmissionV1(
            destination=descriptor.destination,
            state=WorkbenchDestinationAdmissionState.AVAILABLE,
        )
        for descriptor in TUI_DESTINATION_CATALOGUE
    }
    factories: dict[str, TuiScreenFactoryV1] = {
        descriptor.destination: _factory for descriptor in TUI_DESTINATION_CATALOGUE
    }
    return build_destination_catalogue(admissions=admissions, factories=factories, action_candidates=actions)


def _document(
    *,
    admission: WorkbenchDestinationAdmission | None = None,
    action_candidate_id: str | None = None,
) -> WorkbenchSearchDocument:
    """Return an application search projection with a canonical natural address."""
    return WorkbenchSearchDocument(
        kind=WorkbenchSearchKind.DECLARATION,
        source=WorkbenchSearchSource.DECLARATION,
        status=WorkbenchSearchStatus.DECLARATION_READY,
        label_key=WorkbenchSearchLabelKey.DECLARATION,
        address=WorkbenchModeloAddress(
            modelo=ModeloCode("303"),
            filing_year=2025,
            period=Period.from_year_and_code(2025, "1T"),
        ),
        admission=admission
        or WorkbenchDestinationAdmission(
            destination="workbench.declarations",
            state=WorkbenchDestinationAdmissionState.AVAILABLE,
        ),
        action_candidate_id=action_candidate_id,
    )


class SearchHostApp(App[None]):
    """Minimal root seam that receives palette targets for assertion."""

    def __init__(
        self,
        *,
        service: WorkbenchSearchService,
        catalogue: TuiDestinationCatalogueV1,
        refusal_code: str | None = None,
    ) -> None:
        """Bind the real application search service and current catalogue."""
        super().__init__()
        self._service = service
        self._catalogue = catalogue
        self._refusal_code = refusal_code
        self.targets: list[TuiNavigationTargetV1] = []

    @property
    def workbench_search_service(self) -> WorkbenchSearchService:
        """Return the application-owned service without wrapping its result."""
        return self._service

    @property
    def workbench_search_refusal_code(self) -> str | None:
        """Mirror the root's sanitized refusal channel."""
        return self._refusal_code

    @property
    def destination_catalogue(self) -> TuiDestinationCatalogueV1:
        """Return the already-admitted route catalogue."""
        return self._catalogue

    def navigate_to(self, target: TuiNavigationTargetV1) -> None:
        """Record the target instead of invoking an action or mounting a screen."""
        self.targets.append(target)

    @override
    def compose(self) -> ComposeResult:
        """Mount a concrete root screen so Textual can initialize providers."""
        yield Static("workbench")


class NonSearchHostApp(App[None]):
    """A real palette root that intentionally omits the workbench host seam."""

    @override
    def compose(self) -> ComposeResult:
        """Mount a screen without any workbench search capability."""
        yield Static("not a workbench")


async def _hits(provider: WorkbenchSearchProviderV1 | WorkbenchCommandProviderV1, query: str) -> list[Hit]:
    """Collect a provider's conventional query hits."""
    hits: list[Hit] = []
    async for hit in provider.search(query):
        if isinstance(hit, Hit):
            hits.append(hit)
    return hits


async def _discover(provider: WorkbenchCommandProviderV1) -> list[DiscoveryHit]:
    """Collect a command provider's empty-query discovery hits."""
    hits: list[DiscoveryHit] = []
    async for hit in provider.discover():
        if isinstance(hit, DiscoveryHit):
            hits.append(hit)
    return hits


@pytest.mark.asyncio
async def test_search_provider_preserves_application_stable_identity_and_admitted_action() -> None:
    """A search choice routes the authoritative result identity, never a row index."""
    action = TuiActionCandidateV1(
        action_candidate_id="operator.modelo.work.revisions", destination="workbench.declarations"
    )
    service = WorkbenchSearchService([_document(action_candidate_id=action.action_candidate_id)])
    stable_id = service.search(WorkbenchSearchRequest(query="declaration")).results[0].stable_id
    app = SearchHostApp(service=service, catalogue=_catalogue(actions=(action,)))

    async with app.run_test() as pilot:
        provider = WorkbenchSearchProviderV1(app.screen)
        hits = await _hits(provider, "declaration")
        assert len(hits) == 1
        hit = hits[0]
        assert hit.help == destination_text("workbench.declarations")
        assert stable_id not in hit.help
        hit.command()
        await settle(pilot)

    assert len(app.targets) == 1
    target = app.targets[0]
    assert target.destination == "workbench.declarations"
    assert target.focus.semantic_key == "search.declaration"
    assert target.focus.restore_token == stable_id
    assert target.action_candidate_id == action.action_candidate_id


@pytest.mark.asyncio
async def test_search_provider_skips_nonadmitted_and_unresolved_result_routes() -> None:
    """The palette does not turn stale search data into a reachable route."""
    action = TuiActionCandidateV1(
        action_candidate_id="operator.modelo.work.revisions", destination="workbench.declarations"
    )
    service = WorkbenchSearchService(
        [
            _document(action_candidate_id="operator.declaration.missing"),
        ]
    )
    app = SearchHostApp(service=service, catalogue=_catalogue(actions=(action,)))

    async with app.run_test():
        provider = WorkbenchSearchProviderV1(app.screen)
        assert await _hits(provider, "declaration") == []


@pytest.mark.asyncio
async def test_palette_providers_fail_closed_outside_a_workbench_search_host() -> None:
    """An accidental non-workbench mount yields no routes and no host error."""
    app = NonSearchHostApp()

    async with app.run_test():
        assert await _hits(WorkbenchSearchProviderV1(app.screen), "declaration") == []
        assert await _hits(WorkbenchCommandProviderV1(app.screen), "declaration") == []
        assert await _discover(WorkbenchCommandProviderV1(app.screen)) == []


@pytest.mark.asyncio
async def test_command_provider_discovers_admitted_destinations_and_action_identity() -> None:
    """Discovery exposes only catalogue-admitted routes and action IDs."""
    action = TuiActionCandidateV1(
        action_candidate_id="operator.modelo.work.revisions", destination="workbench.declarations"
    )
    app = SearchHostApp(service=WorkbenchSearchService([_document()]), catalogue=_catalogue(actions=(action,)))

    async with app.run_test() as pilot:
        provider = WorkbenchCommandProviderV1(app.screen)
        discovery = await _discover(provider)
        action_hit = next(hit for hit in discovery if hit.text == workbench_action_label(action.action_candidate_id))
        assert any(hit.text == destination_text("workbench.home") for hit in discovery)
        assert action_hit.help == destination_text("workbench.declarations")
        assert all(
            hit.help is not None and "workbench." not in hit.help and "operator." not in hit.help for hit in discovery
        )
        action_hit.command()
        await settle(pilot)

    assert app.targets == [
        TuiNavigationTargetV1(
            destination="workbench.declarations",
            focus={"destination": "workbench.declarations", "semantic_key": "action.operator.modelo.work.revisions"},
            action_candidate_id=action.action_candidate_id,
        )
    ]


@pytest.mark.asyncio
async def test_the_palette_names_a_ledger_tool_by_its_own_name_and_finds_the_classifier_diagnostics() -> None:
    """A tool the Ledger admits is listed under the tool's name, never as an unrecognised action."""
    diagnostics = TuiActionCandidateV1(
        action_candidate_id="ledger.tool.categorisation.diagnostics",
        destination="workbench.ledger",
        label_key="tui.ledger.categorisation.tool.diagnostics",
    )
    party_name = TuiActionCandidateV1(
        action_candidate_id="operator.ledger.counterparty.filing_name",
        destination="workbench.ledger",
        label_key="tui.ledger.categorisation.tool.counterparties",
    )
    with override_settings(cadrumo_output_language="es"):
        app = SearchHostApp(
            service=WorkbenchSearchService([_document()]), catalogue=_catalogue(actions=(diagnostics, party_name))
        )
        async with app.run_test() as pilot:
            provider = WorkbenchCommandProviderV1(app.screen)
            listed = [hit.text for hit in await _discover(provider)]
            name = tr("tui.ledger.categorisation.tool.diagnostics")
            found = await _hits(provider, name.split()[0])
            hit = next(hit for hit in found if hit.text == name)
            hit.command()
            await settle(pilot)
            unknown = tr("tui.search.action.unknown")

    assert unknown not in listed
    assert tr("tui.ledger.categorisation.tool.counterparties", locale="es") in listed
    assert app.targets[-1].action_candidate_id == diagnostics.action_candidate_id
    assert app.targets[-1].destination == "workbench.ledger"


@pytest.mark.parametrize("locale", SUPPORTED_OUTPUT_LANGUAGES)
def test_search_copy_is_available_and_human_facing_in_every_locale(locale: str) -> None:
    """Every palette key resolves while safe IDs stay out of visible copy."""
    response = WorkbenchSearchService([_document()]).search(WorkbenchSearchRequest(query="declaration"))
    result = response.results[0]
    strict_token = I18N_STRICT_MISSING_KEYS.set(True)
    try:
        rendered = result_text(result, locale=locale)
        destination = destination_text("workbench.declarations", locale=locale)
        action = workbench_action_label("operator.modelo.work.revisions", locale=locale)
    finally:
        I18N_STRICT_MISSING_KEYS.reset(strict_token)

    protected_tokens = (
        result.label_key.value,
        result.source.value,
        result.status.value,
        "workbench.declarations",
        "operator.modelo.work.revisions",
    )
    assert all(token not in rendered for token in protected_tokens)
    assert "tui.search." not in rendered
    assert "workbench." not in destination
    assert "operator." not in action


@pytest.mark.parametrize("locale", SUPPORTED_OUTPUT_LANGUAGES)
def test_a_declaration_result_names_its_period_in_words_never_the_registry_code(locale: str) -> None:
    result = WorkbenchSearchService([_document()]).search(WorkbenchSearchRequest(query="declaration")).results[0]
    address = result.address
    assert address is not None

    rendered = result_text(result, locale=locale)

    assert address.period.registry_token not in rendered.split()
    assert tr("application.modelo.finding_fact.period.quarter_1", locale=locale) in rendered


def test_search_copy_changes_with_locale_without_changing_stable_result_identity() -> None:
    """Language changes affect presentation only, never application identity."""
    result = WorkbenchSearchService([_document()]).search(WorkbenchSearchRequest(query="declaration")).results[0]
    rendered = tuple(result_text(result, locale=locale) for locale in SUPPORTED_OUTPUT_LANGUAGES)

    assert len(set(rendered)) == len(SUPPORTED_OUTPUT_LANGUAGES)
    assert (
        result.stable_id
        == WorkbenchSearchService([_document()])
        .search(WorkbenchSearchRequest(query="declaration"))
        .results[0]
        .stable_id
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", SUPPORTED_OUTPUT_LANGUAGES)
async def test_palette_help_is_localized_and_never_exposes_internal_identity(locale: str) -> None:
    """Both providers keep stable identities in callbacks, never visible help."""
    action = TuiActionCandidateV1(
        action_candidate_id="operator.modelo.work.revisions", destination="workbench.declarations"
    )
    service = WorkbenchSearchService([_document(action_candidate_id=action.action_candidate_id)])
    stable_id = service.search(WorkbenchSearchRequest(query="declaration")).results[0].stable_id
    with override_settings(cadrumo_output_language=locale):
        app = SearchHostApp(service=service, catalogue=_catalogue(actions=(action,)))
        async with app.run_test():
            result_hits = await _hits(WorkbenchSearchProviderV1(app.screen), "declaration")
            command_hits = await _discover(WorkbenchCommandProviderV1(app.screen))

    expected_destination = destination_text("workbench.declarations", locale=locale)
    assert result_hits[0].help == expected_destination
    assert any(hit.help == expected_destination for hit in command_hits)
    visible_help = "\n".join(hit.help or "" for hit in (*result_hits, *command_hits))
    assert stable_id not in visible_help
    assert "workbench." not in visible_help
    assert "operator." not in visible_help


@pytest.mark.parametrize(
    "status",
    (
        WorkbenchSearchStatus.LEDGER_EVIDENCE_MISSING,
        WorkbenchSearchStatus.MODELO_UNAVAILABLE,
        WorkbenchSearchStatus.HISTORY_NOT_OBSERVED,
    ),
)
def test_missing_and_unavailable_statuses_have_localized_palette_copy(status: WorkbenchSearchStatus) -> None:
    """The palette's closed status vocabulary includes honest missing states."""
    key = RESULT_STATUS_LOCALE_KEYS[status]
    values = tuple(tr(key, locale=locale) for locale in SUPPORTED_OUTPUT_LANGUAGES)

    assert all(value != key for value in values)
    assert all(status.value not in value for value in values)


def test_search_provider_has_no_network_or_application_search_reimplementation() -> None:
    """The TUI projects injected authorities and does not become a second search owner."""
    source = ast.parse((Path(__file__).parent.parent / "search.py").read_text(encoding="utf-8"))
    imported = {
        module for node in ast.walk(source) if isinstance(node, ast.ImportFrom) for module in ((node.module or ""),)
    }
    imported.update(alias.name for node in ast.walk(source) if isinstance(node, ast.Import) for alias in node.names)
    forbidden = {"httpx", "requests", "socket", "urllib", "pathlib", "sqlite3"}
    assert all(not any(part in forbidden for part in module.split(".")) for module in imported)
    assert "WorkbenchSearchService" not in imported


@pytest.mark.asyncio
async def test_a_refused_search_reports_why_instead_of_raising() -> None:
    """The palette must survive the state the root already named.

    None is the DESIGNED refusal value for the search service -- it is the
    first-run state for a profile whose sources are not all readable yet -- and
    the provider used to dereference it and raise RuntimeError into the palette.
    The refusal code exists for this and had no consumer anywhere in production.
    """
    app = SearchHostApp(
        service=WorkbenchSearchService(()),
        catalogue=_catalogue(),
        refusal_code="workbench.search.unavailable",
    )
    async with app.run_test() as pilot:
        await settle(pilot)
        hits = [hit async for hit in WorkbenchSearchProviderV1(app.screen).search("mod")]
        app.exit(None)

    assert len(hits) == 1
    rendered = str(hits[0].text)
    assert "unavailable" in rendered.lower() or "disponible" in rendered.lower()
    assert hits[0].command() is None


@pytest.mark.asyncio
async def test_an_unrecognised_refusal_code_is_never_shown_raw() -> None:
    """A reason code is an internal token, not operator copy."""
    app = SearchHostApp(
        service=WorkbenchSearchService(()),
        catalogue=_catalogue(),
        refusal_code="workbench.search.some_future_code",
    )
    async with app.run_test() as pilot:
        await settle(pilot)
        hits = [hit async for hit in WorkbenchSearchProviderV1(app.screen).search("mod")]
        app.exit(None)

    assert len(hits) == 1
    assert "workbench.search.some_future_code" not in (str(hits[0].text) + str(hits[0].help))
