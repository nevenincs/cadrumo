"""The workbench says whether a file for the AEAT exists and still matches, and records the filing only after one that does.

Driven through the real workbench over the synthetic declaration, verified and
with nothing withholding it, in each of the three states the read model can
state. With no file, the next step is creating it, which F8 does. With a file
made from the current calculation, the header says when it was created and
the next step is recording the filing, which F8 asks to confirm and then
submits. With a file made from an earlier calculation, the header warns that
it is out of date, the next step is creating it again, and F8 refuses to
record the filing, naming the file's day.

Through the installed composition, over real encrypted storage, a file
exported with the real export service reaches the screen's header, and stays
there once the calculation it was made from is recorded as filed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from textual.color import Color
from textual.widgets import Static

from ......adapters.persistence.profile.tests.modelo_export_ports_support import modelo_export_ports_for_test
from ......adapters.persistence.profile.tests.modelo_export_support import (
    isolated_backend,
    seed_profile,
    seed_revision,
)
from ......application.modelo.export import export_modelo_revision
from ......application.modelo.export_contracts import ModeloExportCommand
from ......application.modelo.filing_revision_persistence import filed_calculation_revision
from ......application.modelo.operation_shared import resolve_active_workflow_profile
from ......application.modelo.work_form_declaration_facts import ModeloFormExport, ModeloFormExportMatch
from ......application.modelo.work_form_models import ModeloWorkForm
from ......application.modelo.work_form_wording import day_text
from ......core.casilla_id import validated_casilla_id
from ......core.config import override_settings
from ......core.external_constants import OutputLanguage
from ......core.i18n.render import tr
from ......domain.calculations.registry.authority import bundled_indexed_authority
from ......domain.calculations.registry.ids import BindingId
from ......domain.calculations.registry.tests.authored_editions import newest_filing_grade_exercise
from ......domain.modelos.calculation_repository import upsert_calculation_revision
from ......domain.modelos.calculation_revision import CalculationRevisionState
from ......domain.modelos.repository import upsert_work_unit
from ......domain.modelos.work_unit import WorkUnitCatalogue
from ....components.dialogs import ConfirmScreen
from ....components.host import ScreenHostApp
from ....tests.modelo_workbench_session import application_workbench
from ....tests.settling import settle
from ..export import WorkbenchExportScreen
from ..screen import ModeloWorkbenchScreen
from .workbench_fixture import FakeActions, FakeReader, synthetic_form

__all__ = ["isolated_backend"]

_EXPORTED_AT = datetime(2026, 4, 2, 9, 30, tzinfo=UTC)
_EN = OutputLanguage.EN


def _exported(*, current: bool) -> ModeloWorkForm:
    form = synthetic_form(needs_input=False)
    revision = form.calculation_revision_id
    assert revision is not None
    export = ModeloFormExport(
        exported_at=_EXPORTED_AT,
        calculation_revision_id=revision if current else "c" * 64,
        current=current,
        match=ModeloFormExportMatch.CURRENT if current else ModeloFormExportMatch.EARLIER,
    )
    return form.model_copy(update={"last_export": export})


def _text(screen: ModeloWorkbenchScreen, selector: str) -> str:
    return str(screen.query_one(selector, Static).render())


@pytest.mark.unit
@pytest.mark.hex_entrypoint
@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["no-file", "current-file", "older-file"])
async def test_each_file_state_reads_in_the_header_and_leads_f8_to_its_one_step(state: str) -> None:
    form = synthetic_form(needs_input=False) if state == "no-file" else _exported(current=state == "current-file")
    actions = FakeActions()
    with override_settings(cadrumo_output_language="en"):
        day = day_text(_EXPORTED_AT, _EN)
        screen = ModeloWorkbenchScreen(FakeReader(form=form, verified=True), actions=actions)
        app = ScreenHostApp(screen)
        async with app.run_test(size=(160, 40)) as pilot:
            await settle(pilot)
            file_widget = screen.query_one("#wb-file", Static)
            shown = file_widget.display
            file_text = _text(screen, "#wb-file")
            warned = file_widget.has_class("-out-of-date")
            file_colour = file_widget.styles.color
            warning = Color.parse(app.theme_variables["warning"])
            next_line = _text(screen, "#wb-next")
            await pilot.press("f8")
            await settle(pilot)
            after_f8 = app.screen
            if isinstance(after_f8, ConfirmScreen):
                await pilot.click("#btn-confirm-accept")
                await settle(pilot)
            notice = _text(screen, "#wb-notice")
            app.exit(None)

        def next_words(key: str, action: str, **values: object) -> str:
            return tr("tui.modelo.next_line", action=tr(f"workspace.modelo.next.{action}", **values), key=key)

        if state == "no-file":
            assert not shown
            assert next_line == next_words("e", "export")
            assert isinstance(after_f8, WorkbenchExportScreen), "F8 creates the file"
            assert actions.requested == []
        elif state == "current-file":
            assert shown and not warned
            assert file_text == tr("workspace.modelo.header.file_created", date=day)
            assert next_line == next_words("F8", "record_after_file", date=day)
            assert isinstance(after_f8, ConfirmScreen), "F8 asks before recording the filing"
            assert actions.requested == ["file"]
        else:
            assert shown and warned
            assert file_colour == warning, "a file that no longer matches reads as a warning"
            assert file_text == f"{tr('workspace.modelo.header.file_out_of_date', date=day)} [e]"
            assert next_line == next_words("e", "export_again", date=day)
            assert after_f8 is screen, "F8 neither records the filing nor asks to"
            assert notice == tr("workspace.modelo.record.refused_file_out_of_date", date=day)
            assert actions.requested == []
            assert actions.exports == []


_PERIOD_CODE = "4T"
# The newest exercise whose fourth quarter files: the export opens the revision at filing grade.
_FILING_YEAR = newest_filing_grade_exercise("130", _PERIOD_CODE)
_ACTIVITY_START = date(_FILING_YEAR, 10, 1)
_SURFACE = "workbench export state test"
_RESULT_BOX = validated_casilla_id("19", surface=_SURFACE)
_INPUTS = {
    validated_casilla_id("01", surface=_SURFACE): "250.00",
    validated_casilla_id("gastos-deducibles-previos", surface=_SURFACE): "0.00",
}
_ZERO_PRIOR_BINDINGS: dict[BindingId, str] = {
    "modelo-130-estimacion-directa-modalidad": "directa_normal",
    "modelo-130-pagos-fraccionados-anteriores": "0",
    "modelo-130-resultados-negativos-anteriores": "0",
    "irpf.previous_year_economic_activity_net_income": "0",
}


@pytest.mark.integration
@pytest.mark.hex_entrypoint
@pytest.mark.parametrize("recorded", [False, True], ids=["exported", "recorded-after-export"])
def test_a_file_exported_for_real_reaches_the_header_through_the_installed_workbench(
    isolated_backend: None, tmp_path: Path, recorded: bool
) -> None:
    with bundled_indexed_authority().operation() as operation, override_settings(cadrumo_output_language="en"):
        # The file is made from the stored profile, which the workbench reads it back against.
        bucket_id = seed_profile(
            tax_id="12345678Z", profile_overrides={"censo.activity_start_date": _ACTIVITY_START.isoformat()}
        )
        ports = modelo_export_ports_for_test(bucket_id=bucket_id)
        work_unit_id, revision_id = seed_revision(
            bucket_id=bucket_id,
            state=CalculationRevisionState.VERIFICADO_COMPLETO,
            modelo="130",
            filing_year=_FILING_YEAR,
            period=_PERIOD_CODE,
            input_values_by_casilla_id=dict(_INPUTS),
            binding_overrides=dict(_ZERO_PRIOR_BINDINGS),
            casilla_values={_RESULT_BOX: Decimal("-50.00")},
            operation=operation,
        )

        def advance(catalogue: WorkUnitCatalogue) -> WorkUnitCatalogue:
            """Make the seeded calculation the declaration's current one, as committing a calculation does."""
            seeded = catalogue.get(work_unit_id)
            assert seeded is not None
            return upsert_work_unit(
                catalogue, seeded.model_copy(update={"current_calculation_revision_id": revision_id})
            )

        ports.work_unit.mutate(advance)
        exported_at = datetime.now(UTC)
        export_modelo_revision(
            ModeloExportCommand(
                calculation_revision_id=revision_id,
                output_path=tmp_path / f"modelo-130-{_FILING_YEAR}-{_PERIOD_CODE}.txt",
                actor="operator",
            ),
            workflow_profile=resolve_active_workflow_profile(operation),
            export_ports=ports,
            clock=exported_at,
            operation=operation,
        )
        if recorded:
            catalogue = ports.calculation.load(operation=operation)
            exported_revision = catalogue.get(revision_id)
            assert exported_revision is not None
            ports.calculation.save(
                upsert_calculation_revision(
                    catalogue,
                    filed_calculation_revision(target=exported_revision, actor="operator", now=datetime.now(UTC)),
                    authority=operation,
                ),
                operation=operation,
            )
        unit = ports.work_unit.load().get(work_unit_id)
        assert unit is not None
        installed = application_workbench(unit, operation=operation)
        loaded = installed.load(_EN)
        read = loaded.form.last_export
        expected = tr("workspace.modelo.header.file_created", date=day_text(exported_at, _EN))

        async def header() -> str:
            screen = ModeloWorkbenchScreen(installed)
            app = ScreenHostApp(screen)
            async with app.run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                shown = _text(screen, "#wb-file")
                app.exit(None)
            return shown

        shown = asyncio.run(header())

    assert loaded.filed is recorded
    assert read is not None and read.current and read.calculation_revision_id == revision_id
    assert shown == expected


@pytest.mark.unit
@pytest.mark.hex_entrypoint
@pytest.mark.asyncio
@pytest.mark.parametrize("width", [60, 80, 100])
async def test_a_next_step_longer_than_its_room_breaks_between_words_and_is_never_cut(width: int) -> None:
    with override_settings(cadrumo_output_language="es"):
        day = day_text(_EXPORTED_AT, OutputLanguage.ES)
        whole = tr(
            "tui.modelo.next_line",
            action=tr("workspace.modelo.next.record_after_file", date=day),
            key="F8",
        )
        screen = ModeloWorkbenchScreen(FakeReader(form=_exported(current=True), verified=True), actions=FakeActions())
        app = ScreenHostApp(screen)
        async with app.run_test(size=(width, 40)) as pilot:
            await settle(pilot)
            next_step = screen.query_one("#wb-next", Static)
            lines = _text(screen, "#wb-next").splitlines()
            region = next_step.region
            app.exit(None)

    assert len(whole) > width, "the served words are longer than the room, as on the reported screen"
    assert "…" not in "".join(lines)
    assert " ".join(lines) == whole, "every word and the key are said, in order"
    assert lines[-1].endswith("[F8]")
    assert len(lines) > 1 and region.height == len(lines)
    assert all(len(line) <= region.width for line in lines)
