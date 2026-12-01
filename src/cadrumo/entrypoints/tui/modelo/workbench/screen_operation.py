"""Registered-operation lifecycle for the Modelo workbench screen."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from .....application.export.calculation_review_xlsx_operation import CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID
from .....application.modelo.action_errors import ModeloEditBaselineStaleError
from .....application.modelo.operation_shared import (
    MODELO_EXPORT_OPERATION_DEFINITION_ID,
    MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID,
)
from .....application.modelo.work_form_export_offer import (
    ModeloFormUnavailable,
    artefact_availability,
    record_availability,
)
from .....application.modelo.work_form_header import ModeloFormExportHoldReason, export_hold, result_view
from .....application.modelo.work_form_next_step import ModeloFormNextAction
from .....application.modelo.work_form_service import ModeloWorkFormLoadV1, modelo_work_form_changes
from .....core.errors.error_codes import resolve_error_message
from .....core.errors.hierarchy import CadrumoError
from .....core.i18n.render import tr
from .....core.logging import get_logger
from .....core.modelo_export_artefact import ModeloExportArtefact
from .....core.operations import OperationEffect, OperationTerminalCondition
from ...components.dialogs import ConfirmScreen
from ...operations.controller_port import OperationControllerPort
from ...refusal.panel import RefusalSlot
from ..export_result import ModeloExportResultScreen
from .casilla_list_models import AddressKey
from .export import WorkbenchExportScreen
from .ports import ModeloWorkbenchActionsV1, WorkbenchExportRequest
from .result import WorkbenchResultScreen, result_lines
from .screen_constants import (
    NEXT_KEYS,
    SELF_REPORTING_OPERATIONS,
    VALUE_CHANGING_OPERATIONS,
)

if TYPE_CHECKING:
    from .....application.operations.frontend_projection import OperationPublicProjectionV1
    from ...operations.modal import OperationModalSettledOutcomeV1
    from ...refusal.served import ServedRefusalV1
    from .screen import ModeloWorkbenchScreen


class WorkbenchOperationMixin:
    """Own the operation behavior for the modelo workbench."""

    def _before_export_notice(self: ModeloWorkbenchScreen) -> None:
        """Say the step that must come before an export, with the key that takes it.

        Only a calculated declaration waiting for its check is told to check
        it; any other state -- no calculation yet, a refused one, values still
        to fill -- is told its own next step, so the hint never names a step
        its key does not take.
        """
        load = self._load
        if load is None:
            self._edit_unavailable()
            return
        progress = self._progress(load)
        if (
            load.form.calculation_revision_id is not None
            and progress.next_action is ModeloFormNextAction.VERIFY
            and not progress.findings_lead
        ):
            self._notice(f"{tr('workspace.modelo.export.verify_first')} [{NEXT_KEYS[ModeloFormNextAction.VERIFY]}]")
            return
        self._render_progress()
        self._notice(self._next_words)

    def _file_out_of_date(self: ModeloWorkbenchScreen) -> bool:
        """Refuse to record the filing while the latest file was made from an earlier calculation, and say so.

        That file no longer matches the declaration, so it must be created
        again; there is no way past this but a new file, or a correction when
        the older file was already filed.
        """
        load = self._load
        if load is None:
            return False
        record = record_availability(load.form, self._language, verified=load.verified, filed=self.recorded)
        if record.reason is not ModeloFormUnavailable.FILE_OUT_OF_DATE:
            return False
        self._notice(record.words or "")
        return True

    def _filing_withheld(self: ModeloWorkbenchScreen) -> bool:
        """Refuse the file for the AEAT and recording the filing while anything withholds them, and say why.

        Something that blocks filing, found by the check or by the
        calculation, comes first: the notice says so and the issue list opens
        on it. Otherwise an assumed value is the reason: the notice says so and
        the confirm step opens on the next assumed values.
        """
        load = self._load
        if load is None:
            return False
        if self._active_apply_prerequisite() is not None:
            self.action_issues()
            self._state_apply_prerequisite()
            return True
        if self._session.dirty:
            action = tr("workspace.modelo.next.apply", count=len(self._session.changes))
            self._notice(f"{action} [{NEXT_KEYS[ModeloFormNextAction.APPLY]}]")
            return True
        hold = export_hold(load.form, self._language, verified=load.verified, recorded=self.recorded)
        if hold is None or hold.reason is ModeloFormExportHoldReason.VERIFY:
            return False
        if hold.reason is ModeloFormExportHoldReason.BLOCKS:
            self.action_issues()
        elif self._may_confirm():
            self._confirm_next()
        self._notice(f"{hold.words} [{NEXT_KEYS[hold.action]}]")
        return True

    def action_export(self: ModeloWorkbenchScreen) -> None:
        """Offer saved review reports separately from filing-ready artefacts."""
        actions = self._actions
        load = self._load
        if actions is None or load is None:
            self._edit_unavailable()
            return
        if self._session.dirty:
            self._filing_withheld()
            return
        offer = actions.export_offer()
        artefacts = tuple(
            artefact
            for artefact in offer.artefacts
            if artefact_availability(artefact, load.form, self._language, verified=load.verified).available
        )
        if not artefacts:
            if self._filing_withheld():
                return
            self._before_export_notice()
            return
        if load.form.calculation_revision_id is None:
            self._before_export_notice()
            return
        offer = replace(
            offer,
            artefacts=artefacts,
            asks_elections=offer.asks_elections and ModeloExportArtefact.FICHERO_BOE in artefacts,
        )

        def asked(request: WorkbenchExportRequest | None) -> None:
            if request is None:
                return
            if self._session.dirty:
                self._filing_withheld()
                return
            if request.artefact is ModeloExportArtefact.FICHERO_BOE and self._filing_withheld():
                return
            if request.artefact is not ModeloExportArtefact.CALCULATION_REVIEW_XLSX and (
                self._load is None or not self._load.verified
            ):
                self._before_export_notice()
                return
            self._run_operation(partial(actions.export, request))

        self.app.push_screen(WorkbenchExportScreen(offer), asked)

    def _confirm_file(self: ModeloWorkbenchScreen, submit: Callable[[], Awaitable[OperationControllerPort]]) -> None:
        if self._filing_withheld() or self._file_out_of_date():
            return

        def closed(confirmed: bool | None) -> None:
            if confirmed is not None and confirmed:
                if not self._filing_withheld() and not self._file_out_of_date():
                    self._run_operation(submit)
            else:
                self._notice(tr("application.modelo.lifecycle.file_cancelled"))

        self.app.push_screen(
            ConfirmScreen(
                title=lambda: tr("application.modelo.lifecycle.file_confirm_title"),
                message=lambda: tr("application.modelo.lifecycle.file_confirm_message"),
                confirm_label=lambda: tr("application.modelo.lifecycle.file_confirm_accept"),
                cancel_label=lambda: tr("application.modelo.lifecycle.file_confirm_cancel"),
            ),
            closed,
        )

    def _run_operation(
        self: ModeloWorkbenchScreen,
        submit: Callable[[], Awaitable[OperationControllerPort]],
        *,
        applies_changes: bool = False,
    ) -> None:
        if self._operation_in_flight:
            return
        self._operation_in_flight = True
        self.run_worker(
            partial(self._open_operation, submit, applies_changes), group="workbench-operation", exclusive=True
        )

    async def _open_operation(
        self: ModeloWorkbenchScreen, submit: Callable[[], Awaitable[OperationControllerPort]], applies_changes: bool
    ) -> None:
        from ...operations.modal import OperationModal

        try:
            controller = await submit()
        except ModeloEditBaselineStaleError:
            self._operation_in_flight = False
            if applies_changes and await self._rebase() and self._session.dirty:
                await self._open_review(rebased=True)
            return
        except CadrumoError as refusal:
            self._operation_in_flight = False
            self._notice(resolve_error_message(refusal))
            return
        except Exception as failure:
            self._operation_in_flight = False
            get_logger(__name__).error(
                "modelo workbench operation failed before it opened: %s", type(failure).__qualname__, exc_info=True
            )
            self._notice(tr("operation.modal.terminal.failed"))
            return
        self.app.push_screen(OperationModal(controller), partial(self._operation_settled, applies_changes))

    def _operation_settled(self: ModeloWorkbenchScreen, applies_changes: bool, outcome: object) -> None:
        from ...operations.modal import OperationModalSettledOutcomeV1

        self._operation_in_flight = False
        if not isinstance(outcome, OperationModalSettledOutcomeV1):
            return
        condition = outcome.view_model.projection.terminal_condition
        if condition is not OperationTerminalCondition.SUCCEEDED:
            self._settle_refused_operation(applies_changes, outcome, condition)
            return
        self._settle_succeeded_operation(applies_changes, outcome)

    def _settle_refused_operation(
        self: ModeloWorkbenchScreen,
        applies_changes: bool,
        outcome: OperationModalSettledOutcomeV1,
        condition: OperationTerminalCondition | None,
    ) -> None:
        self._apply_prerequisite = None
        self._show_operation_refusal(outcome.refusal)
        if outcome.view_model.projection.effect is OperationEffect.UNKNOWN:
            # An effect that may have committed is not reported as not done, and the declaration is not read
            # again over it: the staged changes stay as they were until the filer reads it.
            self._notice(tr("workspace.modelo.operation.unknown"))
            return
        notice = tr("workspace.modelo.operation.not_done")
        if applies_changes:
            refused = condition is OperationTerminalCondition.REFUSED
            self.run_worker(partial(self._read_refused_apply, notice, refused), group="workbench-read", exclusive=True)
        else:
            self._notice(notice)

    def _show_operation_refusal(self: ModeloWorkbenchScreen, refusal: ServedRefusalV1 | None) -> None:
        """Show the refusal the last operation served beneath the notice, or take the last one away."""
        slot = next(iter(self.query("#wb-operation-refusal").results(RefusalSlot)), None)
        if slot is not None:
            slot.show(refusal)
        elif refusal is not None:
            self.query_one("#wb-status").mount(RefusalSlot(refusal, id="wb-operation-refusal"), after="#wb-notice")
        self._show_wallet_door(refusal)

    def _settle_succeeded_operation(
        self: ModeloWorkbenchScreen, applies_changes: bool, outcome: OperationModalSettledOutcomeV1
    ) -> None:
        self._apply_prerequisite = None
        self._show_operation_refusal(None)
        yours = frozenset(change.key for change in self._session.changes) if applies_changes else frozenset()
        if applies_changes:
            self._session.discard()
        projection = outcome.view_model.projection
        definition = str(projection.definition_id)
        reports_itself = not applies_changes and definition in SELF_REPORTING_OPERATIONS
        if not reports_itself:
            self._notice(tr("workspace.modelo.operation.done"))
        actions = self._actions
        if actions is not None:
            self.run_worker(partial(asyncio.to_thread, actions.refresh_product), group="workbench-refresh")
        before = self._load
        self._finish_successful_operation(actions, projection, before, yours, definition if reports_itself else None)

    def _finish_successful_operation(
        self: ModeloWorkbenchScreen,
        actions: ModeloWorkbenchActionsV1 | None,
        projection: OperationPublicProjectionV1,
        before: ModeloWorkFormLoadV1 | None,
        yours: frozenset[AddressKey],
        reporting: str | None,
    ) -> None:
        if (
            projection.definition_id
            in {MODELO_EXPORT_OPERATION_DEFINITION_ID, CALCULATION_REVIEW_XLSX_OPERATION_DEFINITION_ID}
            and actions is not None
        ):
            self.run_worker(partial(self._state_export_result, actions, projection), group="workbench-export")
        changes_values = projection.definition_id in VALUE_CHANGING_OPERATIONS
        original = before if changes_values else None
        self.run_worker(
            partial(self._read_after, original, yours, reporting),
            group="workbench-read",
            exclusive=True,
        )

    async def _read_refused_apply(self: ModeloWorkbenchScreen, notice: str, refused: bool) -> None:
        """Say why the Apply was not done, naming its prerequisite when it named one, then refresh.

        A refused Apply's named source is read once from where it ran, off the
        event loop; a refresh never replaces that named refusal with a bare
        retry message.
        """
        actions = self._actions
        self._apply_prerequisite = None
        if refused and actions is not None:
            try:
                self._apply_prerequisite = await actions.take_apply_prerequisite()
            except Exception as failure:
                get_logger(__name__).error(
                    "modelo workbench could not read the refused change's prerequisite: %s",
                    type(failure).__qualname__,
                    exc_info=True,
                )
        if not self._state_apply_prerequisite():
            self._notice(notice)
        await self._rebase()
        self._state_apply_prerequisite()

    async def _read_after(
        self: ModeloWorkbenchScreen,
        before: ModeloWorkFormLoadV1 | None,
        yours: frozenset[AddressKey],
        reporting: str | None = None,
    ) -> None:
        """Read the declaration again, say what a calculation or a check concluded, and show what changed."""
        if not await self._read():
            return
        after = self._load
        if reporting is not None and after is not None:
            self._notice(self._outcome_text(reporting, after))
        if before is None or after is None or after is before:
            return
        changes = modelo_work_form_changes(before.form, after.form)
        if not changes:
            self._notice(tr("workspace.modelo.result_diff.nothing_changed"))
            return
        lines = result_lines(
            changes,
            before=before.form,
            after=after.form,
            yours=yours,
            language=self._language,
        )

        def closed(key: AddressKey | None) -> None:
            if key is not None:
                self._go_to(key)

        self.app.push_screen(WorkbenchResultScreen(lines), closed)

    def _outcome_text(self: ModeloWorkbenchScreen, definition: str, load: ModeloWorkFormLoadV1) -> str:
        """What a finished calculation or check concluded, in the filer's words."""
        if definition == str(MODELO_WORK_VERIFY_OPERATION_DEFINITION_ID):
            verdict = load.journey.verdict
            if verdict.checked_words is None:
                return tr("workspace.modelo.operation.done")
            if not verdict.checked_resolves:
                return verdict.checked_words
            return f"{verdict.checked_words} [{NEXT_KEYS[ModeloFormNextAction.RESOLVE]}]"
        view = result_view(load.form, self._language, recorded=self.recorded)
        if view is None or view.words is None or view.amount_text is None:
            return tr("workspace.modelo.operation.done")
        return tr("workspace.modelo.operation.calculated", direction=view.words, value=view.amount_text)

    async def _state_export_result(
        self: ModeloWorkbenchScreen, actions: ModeloWorkbenchActionsV1, projection: OperationPublicProjectionV1
    ) -> None:
        self.app.push_screen(ModeloExportResultScreen(await actions.export_result(projection)))
