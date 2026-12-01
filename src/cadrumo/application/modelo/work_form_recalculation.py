"""Whether a declaration offers working it out again, beside whatever its next step is.

The next step names one action. A declaration already calculated whose next
step is resolving, filling or checking still has to be worked out again
whenever something its figures rest on changed: a ledger movement corrected,
a profile answer given, or the rules updated. Not every such change can be
seen from the form, so the offer stands on every declaration whose state
admits a calculation, and only the reason it states depends on what is seen.

It runs the same calculation as the next step's Calculate and Recalculate.
A declaration recorded as filed offers none: changing it starts a correction.
Nor does one whose registry rules stop short of calculation grade, one whose
ledger holds the calculation (that hold is its own way forward), or one whose
next step already is calculating.
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, Field

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.models import STRICT_FROZEN_CONFIG
from .work_form_facts import ModeloFormFacts
from .work_form_header import form_recorded
from .work_form_next_step import ModeloFormNextAction, ModeloFormNextStep

_CALCULATING_ACTIONS: Final[frozenset[ModeloFormNextAction]] = frozenset(
    {ModeloFormNextAction.CALCULATE, ModeloFormNextAction.RECALCULATE}
)
_CALCULATE_WORDS_LOCALE_KEY: Final[str] = "workspace.modelo.recalculation.calculate"
_RECALCULATE_WORDS_LOCALE_KEY: Final[str] = "workspace.modelo.recalculation.recalculate"


class ModeloFormRecalculation(BaseModel):
    """Working the declaration out now, offered beside its next step."""

    model_config = STRICT_FROZEN_CONFIG

    #: Calculate when the declaration has no calculation yet, else Recalculate.
    action: Literal[ModeloFormNextAction.CALCULATE, ModeloFormNextAction.RECALCULATE]
    #: What working it out does, in the form's language.
    words: str = Field(min_length=1)


def recalculation_offer(
    form: ModeloFormFacts,
    language: OutputLanguage,
    *,
    filed: bool,
    next_step: ModeloFormNextStep | None,
    ledger_held: bool,
) -> ModeloFormRecalculation | None:
    """The calculation offered beside ``next_step``; ``None`` where the state admits none or the step is it.

    ``next_step`` is ``None`` when the registry rules cannot calculate the
    declaration at all, so nothing is offered then either.
    """
    if next_step is None or next_step.action in _CALCULATING_ACTIONS or ledger_held:
        return None
    if form_recorded(form, filed=filed):
        return None
    if form.calculation_revision_id is None:
        action, key = ModeloFormNextAction.CALCULATE, _CALCULATE_WORDS_LOCALE_KEY
    else:
        action, key = ModeloFormNextAction.RECALCULATE, _RECALCULATE_WORDS_LOCALE_KEY
    return ModeloFormRecalculation(action=action, words=tr(key, locale=language.value))


__all__ = ["ModeloFormRecalculation", "recalculation_offer"]
