"""The journey follows the declaration's lifecycle, and an assumed value holds it until the filer confirms it.

Placed on the synthetic form: a declaration recorded as filed is done whatever
its form still marks and says when it was recorded; a verified one offers the
file for the AEAT first and recording the filing after; an assumed value keeps
filling in open and withholds recording, even on a verified declaration; and a
step that is done shows as done even after the current one. The stepper marks
the current step as "you are here", a finished one as done and a blocked check
as blocking, and leaves a step not started unmarked.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from textual.widgets import Static

from ......application.modelo.work_form_declaration_facts import (
    ModeloFormCalculationNote,
    ModeloFormExport,
    ModeloFormExportMatch,
    ModeloFormFiling,
)
from ......application.modelo.work_form_findings import ModeloFormAttention, ModeloFormIssue
from ......application.modelo.work_form_journey import ModeloFormStep, ModeloFormStepStatus
from ......application.modelo.work_form_models import ModeloWorkForm
from ......application.modelo.work_form_next_step import ModeloFormNextAction, missing_count
from ......application.modelo.work_form_wording import day_text
from ......core.config import override_settings
from ......core.external_constants import OutputLanguage
from ......core.i18n.render import tr
from ......domain.modelos.verification_report import (
    ModeloVerificationFinding,
    ModeloVerificationFindingKind,
    ModeloVerificationFindingSeverity,
    VerificationCompletenessStatus,
)
from ....components.host import ScreenHostApp
from ....tests.settling import settle
from ..header import attention_chips
from ..issues import WorkbenchIssuesScreen
from ..progress import WorkbenchProgress, next_action_text, stepper_marks, stepper_text
from ..screen import ModeloWorkbenchScreen
from ..vocabulary import DONE_MARK, HERE_MARK
from .declaration_states import with_findings
from .workbench_fixture import FakeActions, FakeReader, served_progress, synthetic_form

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]


def _statuses(progress: WorkbenchProgress) -> dict[ModeloFormStep, ModeloFormStepStatus]:
    return {state.step: state.status for state in progress.steps}


def _assumed(form: ModeloWorkForm, count: int) -> ModeloWorkForm:
    return form.model_copy(update={"counts": form.counts.model_copy(update={"default_to_confirm": count})})


def test_a_filed_declaration_is_done_whatever_its_form_still_marks_and_says_when() -> None:
    recorded = datetime(2026, 4, 15, 10, 0, tzinfo=UTC)
    form = synthetic_form(needs_input=True).model_copy(update={"filing": ModeloFormFiling(recorded_at=recorded)})

    progress = served_progress(form, staged=0, verified=True, filed=True)
    with override_settings(cadrumo_output_language="en"):
        line = next_action_text(progress, OutputLanguage.EN)

    assert set(_statuses(progress).values()) == {ModeloFormStepStatus.DONE}
    assert progress.next_action is ModeloFormNextAction.RECORDED
    assert line == "Recorded as filed on Apr 15, 2026"


def test_a_verified_declaration_offers_the_file_first_and_recording_after_one_at_a_time() -> None:
    form = synthetic_form(needs_input=True)
    revision = form.calculation_revision_id
    assert revision is not None
    filed_file = ModeloFormExport(
        exported_at=datetime(2026, 4, 2, 9, 0, tzinfo=UTC),
        calculation_revision_id=revision,
        current=True,
        match=ModeloFormExportMatch.CURRENT,
    )
    progress = served_progress(form, staged=0, verified=True, filed=False)
    exported = served_progress(
        form.model_copy(update={"last_export": filed_file}), staged=0, verified=True, filed=False
    )
    with override_settings(cadrumo_output_language="en"):
        line = next_action_text(progress, OutputLanguage.EN)
        record = next_action_text(exported, OutputLanguage.EN)
        day = day_text(filed_file.exported_at, OutputLanguage.EN)
        expected_record = tr("workspace.modelo.next.record_after_file", date=day)

    statuses = _statuses(progress)
    assert statuses[ModeloFormStep.FILL] is ModeloFormStepStatus.DONE
    assert statuses[ModeloFormStep.REVIEW] is ModeloFormStepStatus.DONE
    assert statuses[ModeloFormStep.FILE] is ModeloFormStepStatus.CURRENT
    assert progress.next_action is ModeloFormNextAction.EXPORT
    assert line == "Create the file to file with AEAT"
    assert exported.next_action is ModeloFormNextAction.RECORD_AFTER_FILE
    assert record == expected_record
    assert day in record


def test_an_assumed_value_keeps_filling_in_open_and_withholds_recording() -> None:
    form = _assumed(synthetic_form(needs_input=False), 3)

    unverified = served_progress(form, staged=0, verified=False, filed=False)
    verified = served_progress(form, staged=0, verified=True, filed=False)

    for progress in (unverified, verified):
        assert progress.next_action is ModeloFormNextAction.CONFIRM
        assert progress.count == 3
        assert _statuses(progress)[ModeloFormStep.FILL] is ModeloFormStepStatus.CURRENT
        assert _statuses(progress)[ModeloFormStep.FILE] is not ModeloFormStepStatus.DONE
    assert _statuses(verified)[ModeloFormStep.REVIEW] is ModeloFormStepStatus.DONE


def test_without_assumed_values_filling_in_is_done_and_the_declaration_is_checked_next() -> None:
    progress = served_progress(_assumed(synthetic_form(needs_input=False), 0), staged=0, verified=False, filed=False)

    assert _statuses(progress)[ModeloFormStep.FILL] is ModeloFormStepStatus.DONE
    assert progress.next_action is ModeloFormNextAction.VERIFY


def test_a_done_step_shows_as_done_even_after_the_current_one() -> None:
    progress = served_progress(synthetic_form(calculated=True, needs_input=True), staged=0, verified=False, filed=False)

    statuses = _statuses(progress)
    assert statuses[ModeloFormStep.FILL] is ModeloFormStepStatus.CURRENT
    assert statuses[ModeloFormStep.CALCULATE] is ModeloFormStepStatus.DONE
    assert progress.next_action is ModeloFormNextAction.FILL


def test_staged_changes_come_first_and_undo_every_step_they_touch() -> None:
    progress = served_progress(synthetic_form(needs_input=False), staged=2, verified=True, filed=True)

    assert progress.next_action is ModeloFormNextAction.APPLY
    assert progress.count == 2
    assert ModeloFormStepStatus.DONE not in _statuses(progress).values()


def test_the_stepper_marks_where_the_filer_is_and_leaves_a_step_not_started_unmarked() -> None:
    progress = served_progress(synthetic_form(calculated=True, needs_input=True), staged=0, verified=False, filed=False)
    with override_settings(cadrumo_output_language="en"):
        line = stepper_text(progress)

    assert line.plain == "▸ Fill in ── ✓ Calculate ── Check ── Record filing"
    assert stepper_marks(progress) == (HERE_MARK, DONE_MARK)
    dimmed = [span for span in line.spans if "dim" in str(span.style)]
    assert [line.plain[span.start : span.end] for span in dimmed] == ["Check", "Record filing"]


def _noted(form: ModeloWorkForm, *reasons: str) -> ModeloWorkForm:
    """The form whose latest calculation left blocking notes of ``reasons``."""
    notes = tuple(ModeloFormCalculationNote(reason=reason, attention=ModeloFormAttention.BLOCKS) for reason in reasons)
    return form.model_copy(update={"calculation_notes": notes})


def test_a_note_only_the_check_decides_sends_the_unchecked_declaration_to_the_check() -> None:
    form = _noted(synthetic_form(calculated=True, needs_input=False), "withholding_detail_absent")

    progress = served_progress(form, staged=0, verified=False, filed=False)
    with override_settings(cadrumo_output_language="en"):
        line = next_action_text(progress, OutputLanguage.EN)

    assert progress.next_action is ModeloFormNextAction.VERIFY
    assert line == "Check the declaration"
    assert _statuses(progress)[ModeloFormStep.REVIEW] is ModeloFormStepStatus.CURRENT


def test_a_note_the_check_does_not_decide_still_sends_the_filer_to_resolve_it() -> None:
    alone = _noted(synthetic_form(calculated=True, needs_input=False), "unrouted_observation")
    beside = _noted(
        synthetic_form(calculated=True, needs_input=False), "withholding_detail_absent", "unrouted_observation"
    )

    assert served_progress(alone, staged=0, verified=False, filed=False).next_action is ModeloFormNextAction.RESOLVE
    mixed = served_progress(beside, staged=0, verified=False, filed=False)
    assert mixed.next_action is ModeloFormNextAction.RESOLVE
    assert mixed.count == 2, "the count is the chip's: everything that blocks filing"
    assert _statuses(mixed)[ModeloFormStep.REVIEW] is ModeloFormStepStatus.BLOCKED


def test_once_checked_a_note_the_check_decides_no_longer_sends_the_filer_back_to_it() -> None:
    checked = _noted(synthetic_form(calculated=True, needs_input=False), "withholding_detail_absent").model_copy(
        update={"verification": VerificationCompletenessStatus.BLOCKED}
    )

    assert served_progress(checked, staged=0, verified=False, filed=False).next_action is ModeloFormNextAction.RESOLVE


def _missing_only_a_finding_names(form: ModeloWorkForm) -> ModeloWorkForm:
    """The form checked incomplete for a value no box shows, as a record value of a table is."""
    finding = ModeloVerificationFinding(
        kind=ModeloVerificationFindingKind.MISSING_REQUIRED_CASILLA,
        severity=ModeloVerificationFindingSeverity.BLOCKING,
        casilla_id="op.codigo-pais",
        message_locale_key="application.modelo.findings.missing_required_casilla",
        message_facts={"casilla_id": "op.codigo-pais"},
        legal_refs=("rd-439-2007:art-110",),
    )
    return form.model_copy(
        update={
            "issues": (ModeloFormIssue(finding=finding),),
            "verification": VerificationCompletenessStatus.INCOMPLETE,
        }
    )


def test_when_only_values_are_missing_the_next_step_is_filling_them_in_as_the_header_counts() -> None:
    form = _missing_only_a_finding_names(synthetic_form(calculated=True, needs_input=False))

    progress = served_progress(form, staged=0, verified=False, filed=False)
    with override_settings(cadrumo_output_language="en"):
        line = next_action_text(progress, OutputLanguage.EN)
        chips = {chip.level.value: chip.count for chip in attention_chips(form, recorded=False)}

    assert chips == {"missing": 1}
    assert progress.next_action is ModeloFormNextAction.FILL
    assert progress.count == missing_count(form) == 1
    assert progress.findings_lead, "a value only a finding names is reached from the findings list"
    assert line == "Complete the marked boxes (to do: 1)"


def test_a_blocker_beside_the_missing_value_still_sends_the_filer_to_resolve_it() -> None:
    """Teeth for the rule above: the missing-input step is offered only when nothing blocks."""
    form = _missing_only_a_finding_names(synthetic_form(calculated=True, needs_input=False))
    blocking = with_findings(form, blocking=(None,)).issues
    blocked = form.model_copy(
        update={"issues": (*form.issues, *blocking), "verification": VerificationCompletenessStatus.BLOCKED}
    )

    progress = served_progress(blocked, staged=0, verified=False, filed=False)

    assert progress.next_action is ModeloFormNextAction.RESOLVE
    assert not progress.findings_lead


@pytest.mark.asyncio
async def test_f8_on_values_only_findings_name_opens_the_findings_list_the_next_line_names() -> None:
    form = _missing_only_a_finding_names(synthetic_form(calculated=True, needs_input=False))
    with override_settings(cadrumo_output_language="en"):
        screen = ModeloWorkbenchScreen(FakeReader(form=form), actions=FakeActions())
        app = ScreenHostApp(screen)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot)
            next_line = str(screen.query_one("#wb-next", Static).render())
            await pilot.press("f8")
            await settle(pilot)
            opened = app.screen

    assert next_line.endswith("[i]")
    assert isinstance(opened, WorkbenchIssuesScreen)
