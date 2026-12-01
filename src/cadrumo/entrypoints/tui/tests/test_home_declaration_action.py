"""A Home next action for one declaration opens that declaration when Enter is pressed on its row."""

from __future__ import annotations

import pytest
from textual.screen import Screen
from textual.widgets import DataTable, Static

from ....application.modelo.declarations_workspace_contracts import DeclarationsWorkspaceDeclarationRefV1
from ....application.operator_actions.catalogue import lookup_action
from ....application.operator_actions.models import ActionReference
from ....application.overview.home import HomeNextAction
from ....application.overview.next_actions import declare_next_action
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ..app import CadrumoTuiApp
from ..declarations.controller import DeclarationsWorkspaceController
from ..declarations.models import DeclarationsWorkspaceWiringV1
from ..declarations.overview import DeclarationsOverviewScreen
from ..declarations.tests.portfolio_fixtures import portfolio_projection
from ..home import HomeScreen
from ..navigation import TuiScreenContextV1
from .home_fixtures import HomeFixtureScenario, build_home_projection_fixture
from .settling import settle, settle_until
from .test_app import account_factories, catalogue

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_ACTION_WORDS = "Generar el fichero"


class _OpenedDeclaration(Screen[None]):
    """The declaration's own work, opened by the overview's row step."""

    def __init__(self, declaration: DeclarationsWorkspaceDeclarationRefV1) -> None:
        super().__init__()
        self.declaration = declaration


def _home_with_one_declaration_action(work_unit_id: str | None, declaration: DeclarationsWorkspaceDeclarationRefV1):
    """Home offering the declaration list's "generate the file" step on one declaration, as the projection serves it."""
    home = build_home_projection_fixture(HomeFixtureScenario.READY)
    action = HomeNextAction(
        rank=0,
        action=declare_next_action("operator.modelo.work.status", work_unit_id=str(declaration.work_unit_id)),
        reason_code="declaration_needs_review",
        modelo=declaration.modelo,
        filing_year=declaration.filing_year,
        period=declaration.period,
        action_words=_ACTION_WORDS,
        work_unit_id=work_unit_id,
        words_language=OutputLanguage.ES,
    )
    return home.model_copy(update={"actions": (action,)})


def _declarations_factory(opened: list[DeclarationsWorkspaceDeclarationRefV1]):
    workspace, calendar = portfolio_projection()

    def factory(context: TuiScreenContextV1) -> Screen[None]:
        def open_declaration(declaration: DeclarationsWorkspaceDeclarationRefV1) -> Screen[None]:
            opened.append(declaration)
            return _OpenedDeclaration(declaration)

        controller = DeclarationsWorkspaceController(
            context,
            workspace,
            DeclarationsWorkspaceWiringV1(
                work_action=ActionReference(action_id=lookup_action("operator.modelo.work.list").action_id),
                revisions_action=ActionReference(action_id=lookup_action("operator.modelo.work.revisions").action_id),
                filing_action=ActionReference(action_id=lookup_action("operator.modelo.filing_record.list").action_id),
                calendar_projection=calendar,
                modelo_workspace_factory=open_declaration,
            ),
        )
        return DeclarationsOverviewScreen(controller)

    return workspace, factory


async def _press_enter_on_the_action(app: CadrumoTuiApp, pilot) -> None:
    await settle_until(pilot, lambda: isinstance(app.screen, HomeScreen), "Home to show")
    home = app.screen
    assert isinstance(home, HomeScreen)
    table = home.query_one("#home-actions", DataTable)
    table.focus()
    table.move_cursor(row=0)
    await settle(pilot)
    assert _ACTION_WORDS in str(table.get_row_at(0)[0])
    await pilot.press("enter")


@pytest.mark.asyncio
async def test_enter_on_a_declaration_action_opens_that_declaration() -> None:
    opened: list[DeclarationsWorkspaceDeclarationRefV1] = []
    workspace, factory = _declarations_factory(opened)
    declaration = workspace.declarations[0]
    app = CadrumoTuiApp(
        destination_catalogue=catalogue([], destination="workbench.declarations", destination_factory=factory),
        refresh_home=lambda: _home_with_one_declaration_action(str(declaration.work_unit_id), declaration),
        account_factories=account_factories(),
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await settle(pilot)
        await _press_enter_on_the_action(app, pilot)
        await settle_until(pilot, lambda: isinstance(app.screen, _OpenedDeclaration), "the declaration to open")
        shown = app.screen
        assert isinstance(shown, _OpenedDeclaration)
        assert shown.declaration.work_unit_id == declaration.work_unit_id
        app.exit(None)
    assert [item.work_unit_id for item in opened] == [declaration.work_unit_id]


@pytest.mark.asyncio
async def test_enter_on_an_action_with_nowhere_to_go_says_why() -> None:
    opened: list[DeclarationsWorkspaceDeclarationRefV1] = []
    workspace, factory = _declarations_factory(opened)
    app = CadrumoTuiApp(
        destination_catalogue=catalogue([], destination="workbench.declarations", destination_factory=factory),
        refresh_home=lambda: _home_with_one_declaration_action(None, workspace.declarations[0]),
        account_factories=account_factories(),
    )
    async with app.run_test(size=(140, 50)) as pilot:
        await settle(pilot)
        await _press_enter_on_the_action(app, pilot)
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        refusal = str(app.query_one("#root-navigation-refusal", Static).content)
        notices = [notification.message for notification in app._notifications]
        app.exit(None)
    assert refusal == tr("tui.root.navigation.unavailable")
    assert refusal in notices
    assert not opened
