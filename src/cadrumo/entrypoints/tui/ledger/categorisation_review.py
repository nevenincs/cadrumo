"""Review a suggested classification of the selected entry through the operation modal.

The suggestion is a proposal. The review operation pauses with it, the shared
operation modal shows it in the operator's words, and only Apply writes it;
Reject records the rejection and leaves the entry as it was. The screen reads
the settled outcome afterwards and says what, if anything, changed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from typing import Final, Literal, cast, override

from pydantic import BaseModel, ValidationError
from textual.widget import Widget
from textual.widgets import Input, Select, Static

from ....application.ledger.llm_review_contracts import (
    LedgerLlmReviewProjection,
    LedgerLlmReviewRequest,
    LedgerLlmSuggestionProjection,
)
from ....application.ledger.llm_review_results import LedgerLlmOperationResult
from ....application.ledger.llm_review_workflow import LlmReviewInvocationOrigin
from ....application.operations.frontend_projection import OperationPublicProjectionV1
from ....core.errors.hierarchy import CadrumoError
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import output_language, tr
from ....core.operations import OperationEffect, OperationTerminalCondition
from ..account import AccountSessionExpiredError
from ..operations.modal import OperationModal, OperationModalDetachedOutcomeV1, OperationModalSettledOutcomeV1
from ..operations.outcome import OperationOutcomeUnknownError
from .categorisation_common import (
    CategorisationScreen,
    Wording,
    action,
    action_row,
    field,
    heading,
    line,
)
from .categorisation_doors import LedgerSuggestionReviewDoorV1
from .controller import LedgerWorkspaceController
from .entries_common import classification_label
from .text_values import blank_to_none
from .workspace_presentation import door_refusal_text

type ClassificationReviewMode = Literal["classification", "saturated", "auto_split"]

REVIEW_MODES: Final[dict[str, tuple[ClassificationReviewMode, LlmReviewInvocationOrigin]]] = {
    "classification": ("classification", LlmReviewInvocationOrigin.CLASSIFY_LLM_APPLY),
    "saturated": ("saturated", LlmReviewInvocationOrigin.CLASSIFY_LLM_SATURATE_APPLY),
    "auto_split": ("auto_split", LlmReviewInvocationOrigin.CLASSIFY_AUTO_SPLIT),
}
"""The classification review modes this tool offers, each with the origin the operation requires."""

_EVIDENCE_NO: Final = "no"
_EVIDENCE_YES: Final = "yes"


def _suggested_values(suggestion: LedgerLlmSuggestionProjection) -> Iterator[str]:
    if suggestion.classification is not None:
        yield tr(
            "tui.ledger.categorisation.review.suggested_classification",
            value=classification_label(suggestion.classification),
        )
    if suggestion.category is not None:
        yield tr("tui.ledger.categorisation.review.suggested_category", value=suggestion.category)
    if suggestion.confidence is not None:
        yield tr("tui.ledger.categorisation.review.suggested_confidence", value=suggestion.confidence)
    if suggestion.business_pct is not None:
        yield tr("tui.ledger.categorisation.review.suggested_business_pct", value=suggestion.business_pct)
    if suggestion.iva_category is not None:
        yield tr("tui.ledger.categorisation.review.suggested_iva_category", value=suggestion.iva_category)
    if suggestion.iva_rate is not None:
        yield tr("tui.ledger.categorisation.review.suggested_iva_rate", value=suggestion.iva_rate)
    if suggestion.taxable_base is not None:
        yield tr("tui.ledger.categorisation.review.suggested_taxable_base", value=suggestion.taxable_base)
    if suggestion.iva_amount is not None:
        yield tr("tui.ledger.categorisation.review.suggested_iva_amount", value=suggestion.iva_amount)
    if suggestion.parent_amount is not None:
        yield tr("tui.ledger.categorisation.review.suggested_parent_amount", value=suggestion.parent_amount)


def _suggestion_lines(suggestion: LedgerLlmSuggestionProjection) -> list[str]:
    lines = [tr("tui.ledger.categorisation.review.suggestion_heading"), *_suggested_values(suggestion)]
    for index, child in enumerate(suggestion.children, start=1):
        lines.append(
            tr(
                "tui.ledger.categorisation.review.suggested_child",
                index=index,
                amount=child.amount,
                description=child.description,
                category=child.category or "-",
            )
        )
    if suggestion.reason:
        lines.append(tr("tui.ledger.categorisation.review.suggested_reason", value=suggestion.reason))
    if suggestion.derivation_note:
        lines.append(tr("tui.ledger.categorisation.review.suggested_note", value=suggestion.derivation_note))
    if suggestion.evidence_advisory:
        lines.append(tr("tui.ledger.categorisation.review.suggested_note", value=suggestion.evidence_advisory))
    lines.append(tr("tui.ledger.categorisation.review.decide"))
    return lines


def suggestion_text(projection: BaseModel) -> str:
    """Word a review projection as a proposal the operator applies or rejects."""
    try:
        review = LedgerLlmReviewProjection.model_validate_json(projection.model_dump_json())
    except ValidationError:
        return projection.model_dump_json()
    return "\n".join(_suggestion_lines(review.suggestion))


def review_outcome_text(result: LedgerLlmOperationResult) -> str:
    """Say what a settled review changed."""
    if result.outcome == "classified" and result.classification is not None:
        transaction = result.classification.transaction
        classification = "-" if transaction is None else classification_label(transaction.business_classification)
        return tr("tui.ledger.categorisation.review.classified", classification=classification)
    if result.outcome == "split":
        return tr("tui.ledger.categorisation.review.split", count=len(result.child_transaction_ids))
    if result.outcome == "rejected":
        return tr("tui.ledger.categorisation.review.rejected")
    return tr("tui.ledger.categorisation.review.previewed")


class ReviewingCategorisationScreen(CategorisationScreen):
    """A tool that hands one review operation to the operation modal and reports its outcome."""

    def __init__(self, controller: LedgerWorkspaceController, *, id: str) -> None:
        """Bind the workspace whose entry the reviews act on."""
        super().__init__(controller, id=id)
        self.review_awaits_reread = False
        """Whether a review ended with an unknown outcome, so nothing is written until the workspace is read again."""
        self._review_hold = 0
        """Numbers each unknown review outcome; a re-read answers only the latest one."""
        self._review_reread_pending = False
        """Whether a workspace re-read for the latest unknown review is out."""
        self._unknown_review_text: str | None = None
        """The unknown review's message, its operation named, kept on screen while the hold lasts."""

    @override
    def refuse(self, text: str) -> None:
        """Say why the last request was not done, keeping an unknown review's message in view while it holds."""
        held = self._unknown_review_text if self.review_awaits_reread else None
        if held is None or text == held:
            super().refuse(text)
        else:
            super().refuse("\n".join((held, text)) if text else held)

    @override
    def refuse_write(self) -> bool:
        return super().refuse_write() or self.refuse_while_awaiting_reread()

    @override
    def stage(
        self,
        summary: Wording,
        write: Callable[[], Awaitable[bool]],
        *,
        destructive: bool = False,
        refreshes_workspace: bool = False,
    ) -> None:
        """Hold one change for review, unless an unknown review must first be read back."""
        if self.refuse_while_awaiting_reread():
            return
        super().stage(summary, write, destructive=destructive, refreshes_workspace=refreshes_workspace)

    def refuse_while_awaiting_reread(self) -> bool:
        """Refuse any review or write while an unknown review is not yet read back, and report whether it refused.

        The last review may have been applied: another review could apply a
        second suggestion over it, and a manual split could split an entry
        that is already split. When the last re-read failed, this request
        starts another one rather than leaving the operator with no way on.
        """
        if not self.review_awaits_reread:
            return False
        if self._review_reread_pending:
            self.status("tui.ledger.flow.outcome_unknown")
            return True
        self._reread_for_unknown_review()
        if self._review_reread_pending:
            self.status("tui.ledger.flow.refreshing")
        return True

    def ask_for_review(self, door: LedgerSuggestionReviewDoorV1, request: LedgerLlmReviewRequest) -> None:
        """Submit one review off the event loop and let the modal take the decision."""
        if self.refuse_while_busy() or self.refuse_while_awaiting_reread():
            return
        self.busy = True
        self.run_worker(self._open_review(door, request), exclusive=True, group="categorisation")

    async def _open_review(self, door: LedgerSuggestionReviewDoorV1, request: LedgerLlmReviewRequest) -> None:
        self.refuse("")
        self.show_outcome(None)
        self.status("tui.ledger.categorisation.review.asking")
        try:
            controller = await door.submit(request)
        except AccountSessionExpiredError as error:
            self.busy = False
            self.clear_private_view()
            self.refuse(door_refusal_text(error))
            self.query_one("#ledger-flow-status", Static).update(
                self.failed_write_status(error, "tui.ledger.categorisation.failed")
            )
            return
        except CadrumoError as error:
            self.busy = False
            refusal = door_refusal_text(error)
            self.refuse(refusal)
            # A review the runtime accepted but was not seen to start may be running: it is unknown, not refused.
            self.query_one("#ledger-flow-status", Static).update(
                self.failed_write_status(error, "tui.ledger.categorisation.failed")
            )
            if isinstance(error, OperationOutcomeUnknownError):
                self._withhold_reviews_until_reread(refusal)
            return
        self.status("tui.ledger.categorisation.review.waiting")
        self.app.push_screen(
            OperationModal(controller, review_text=suggestion_text),
            partial(self._review_settled, door, request, controller.operation_id),
        )

    def _review_settled(
        self,
        door: LedgerSuggestionReviewDoorV1,
        request: LedgerLlmReviewRequest,
        operation_id: str,
        outcome: object,
    ) -> None:
        if isinstance(outcome, OperationModalDetachedOutcomeV1):
            self.busy = False
            self.status(None)
            self.show_outcome(lambda: tr("tui.ledger.categorisation.review.detached"))
            return
        if not isinstance(outcome, OperationModalSettledOutcomeV1):
            # The modal closed without seeing the review settle: observation was refused or access was lost,
            # perhaps after Apply. The submitted review may have written, so its outcome is unknown.
            self._review_outcome_unknown(operation_id, None, None)
            return
        view = outcome.view_model
        if view.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED:
            self.run_worker(self._read_review(door, request, view.projection), exclusive=True, group="categorisation")
            return
        refusal = outcome.refusal
        if view.projection.effect is not OperationEffect.NONE:
            # The review settled without succeeding yet changed something, so its outcome is unknown, not refused:
            # its served sentence is said, and no way out is offered over a change that may have been made.
            explanation = None if refusal is None else refusal.sentence
            self._review_outcome_unknown(view.projection.operation_id, view.projection.effect, explanation)
            return
        self.busy = False
        self.status("tui.ledger.categorisation.failed")
        if refusal is None:
            self.refuse(tr("tui.ledger.categorisation.not_done"))
            return
        self.refuse("")
        self.show_refusal(refusal)

    def _review_outcome_unknown(
        self, operation_id: str, effect: OperationEffect | None, explanation: str | None
    ) -> None:
        """Say that a review's outcome is unknown, and offer no review until the workspace is read again."""
        self.busy = False
        self.write_outcome_unknown = True
        self.show_outcome(None)
        unknown = door_refusal_text(OperationOutcomeUnknownError(operation_id=operation_id, effect=effect))
        refusal = unknown if explanation is None else "\n".join((explanation, unknown))
        self.refuse(refusal)
        self.status("tui.ledger.flow.outcome_unknown")
        self._withhold_reviews_until_reread(refusal)

    def _withhold_reviews_until_reread(self, unknown: str) -> None:
        """Write nothing, and keep ``unknown`` in view, until a workspace read started after the outcome returns."""
        self.review_awaits_reread = True
        self._unknown_review_text = unknown
        self._review_hold += 1
        if self.staged is not None:
            # Reviewed over the workspace before the unknown review; it may no longer describe the entry.
            self.unstage()
        self._reread_for_unknown_review()

    def _reread_for_unknown_review(self) -> None:
        hold = self._review_hold
        self._review_reread_pending = True
        self.reread_then(partial(self._reread_after_unknown_review, hold))

    def _reread_after_unknown_review(self, hold: int, returned: bool) -> None:
        """Offer reviews and writes again only over a workspace read after the review whose outcome is unknown."""
        if hold != self._review_hold:
            # A later unknown review waits for its own re-read.
            return
        self._review_reread_pending = False
        if not returned:
            # Nothing was read after the review; the next request reads again. A workspace with no re-read
            # at all failed no read, so it only says the outcome is unknown.
            self.status(
                "tui.ledger.flow.refresh_failed_unknown"
                if self.controller.can_refresh()
                else "tui.ledger.flow.outcome_unknown"
            )
            return
        self.review_awaits_reread = False
        self._unknown_review_text = None
        # The re-read's own line would call the change saved; it is still unknown.
        self.status("tui.ledger.flow.outcome_unknown")

    async def _read_review(
        self,
        door: LedgerSuggestionReviewDoorV1,
        request: LedgerLlmReviewRequest,
        projection: OperationPublicProjectionV1,
    ) -> None:
        try:
            result = await door.read_result(request, projection)
        except AccountSessionExpiredError as error:
            self.clear_private_view()
            self.refuse(door_refusal_text(error))
            self.query_one("#ledger-flow-status", Static).update(
                self.failed_write_status(error, "tui.ledger.categorisation.failed")
            )
            return
        except CadrumoError as error:
            refusal = door_refusal_text(error)
            self.refuse(refusal)
            self.query_one("#ledger-flow-status", Static).update(
                self.failed_write_status(error, "tui.ledger.categorisation.failed")
            )
            if isinstance(error, OperationOutcomeUnknownError):
                self._withhold_reviews_until_reread(refusal)
            return
        finally:
            self.busy = False
        self.show_outcome(lambda: review_outcome_text(result))
        if result.outcome in {"classified", "split"}:
            self.status("tui.ledger.categorisation.saved")
            self.refresh_then(self.after_refresh)
        else:
            self.status("tui.ledger.categorisation.not_done")


class LedgerSuggestionReviewScreen(ReviewingCategorisationScreen):
    """Ask for a suggested classification of the selected entry and decide on it in the modal."""

    ENTRY_SCOPED = True

    @override
    def banner(self) -> Static:
        return line("tui.ledger.categorisation.review.title", classes="cadrumo-banner")

    @override
    def prompt(self) -> Static:
        return line("tui.ledger.categorisation.review.prompt")

    def __init__(self, controller: LedgerWorkspaceController, *, door: LedgerSuggestionReviewDoorV1) -> None:
        """Keep the profile-bound classification review door."""
        super().__init__(controller, id="ledger-categorisation-review-screen")
        self.door = door

    @override
    def compose_body(self) -> Iterator[Widget]:
        yield heading("tui.ledger.categorisation.review.options_heading")
        yield Select[str](
            (
                (tr("tui.ledger.categorisation.review.mode.classification"), "classification"),
                (tr("tui.ledger.categorisation.review.mode.saturated"), "saturated"),
                (tr("tui.ledger.categorisation.review.mode.auto_split"), "auto_split"),
            ),
            value="classification",
            allow_blank=False,
            id="categorisation-review-mode",
        )
        yield Select[str](
            (
                (tr("tui.ledger.categorisation.review.evidence_no"), _EVIDENCE_NO),
                (tr("tui.ledger.categorisation.review.evidence_yes"), _EVIDENCE_YES),
            ),
            value=_EVIDENCE_NO,
            allow_blank=False,
            id="categorisation-review-evidence",
        )
        yield field("tui.ledger.categorisation.review.business_pct", id="categorisation-review-business-pct")
        yield field("tui.ledger.categorisation.review.reason", id="categorisation-review-reason")
        yield action_row(action("tui.ledger.categorisation.review.ask", id="categorisation-review-ask", primary=True))

    def build_request(self) -> LedgerLlmReviewRequest:
        """The review request the typed options describe, validated before anything is sent."""
        mode, origin = REVIEW_MODES[
            str(cast("Select[str]", self.query_one("#categorisation-review-mode", Select)).value)
        ]
        evidence = str(cast("Select[str]", self.query_one("#categorisation-review-evidence", Select)).value)
        return LedgerLlmReviewRequest(
            profile_id=self.door.profile_id,
            transaction_id=self.target,
            mode=mode,
            origin=origin,
            business_pct=blank_to_none(self.query_one("#categorisation-review-business-pct", Input).value),
            read_evidence=evidence == _EVIDENCE_YES,
            reason=self.query_one("#categorisation-review-reason", Input).value.strip(),
            output_language=OutputLanguage(output_language()),
        )

    @override
    def on_tool_button(self, button_id: str) -> None:
        if button_id != "categorisation-review-ask":
            return
        try:
            request = self.build_request()
        except (CadrumoError, ValueError) as error:
            self.refuse_error(error)
            return
        self.ask_for_review(self.door, request)


__all__ = [
    "REVIEW_MODES",
    "LedgerSuggestionReviewScreen",
    "ReviewingCategorisationScreen",
    "review_outcome_text",
    "suggestion_text",
]
