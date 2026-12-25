"""The question that states how many descendants a profile has, answerable by id.

Descendants are recorded a row at a time by their own operation, and the
interactive walk leaves them to it. Having none has no row to record, so it is
stated here: an answer of ``0`` stores the count at zero, which every reader of
the household takes as the filer saying they have nobody. A count above zero
says nothing about who the descendants are, so it is accepted only when it
restates the rows already stored.
"""

from __future__ import annotations

from collections.abc import Mapping

from ...core.i18n.render import tr as render_text
from ...core.i18n.translatable import Translatable as tr
from ...domain.user_profile.labels import profile_field_label_key
from ..user_profile.fact_reading import ProfileFieldValueRefusalKind, ProfileFieldValueRefusedError
from ..user_profile.governed_profile_rows import DESCENDANT_COUNT_PATH, DESCENDANT_OBJECT_PATH
from .descendant_group import DESCENDANTS_COUNT_PAGE_ID
from .models import WizardCondition, WizardQuestion, WizardWidget


def build_descendant_count_question(natural_person: WizardCondition) -> WizardQuestion:
    """Build the question under the flow's own natural-person gate."""
    return WizardQuestion(
        id=DESCENDANTS_COUNT_PAGE_ID,
        profile_key=DESCENDANT_COUNT_PATH,
        widget=WizardWidget.INTEGER,
        prompt=tr("wizard.setup.descendientes.count.prompt"),
        help=tr("wizard.setup.descendientes.count.answer_help"),
        required=False,
        visible_when=natural_person,
        answer_type=int,
    )


def admit_descendant_count_answer(supplied: Mapping[str, str], current_values: Mapping[str, str]) -> None:
    """Refuse a supplied count that only the descendants' own operation could make true.

    Without stored rows the answer may be ``0`` or a blank that withdraws it;
    with them it may only restate how many there are.

    Raises:
        ProfileFieldValueRefusedError: The answer would change who the
            descendants are; the refusal names the section that does.
    """
    answer = supplied.get(DESCENDANTS_COUNT_PAGE_ID)
    if answer is None:
        return
    prefix = f"{DESCENDANT_OBJECT_PATH}."
    stored_rows = {
        path.removeprefix(prefix).partition(".")[0]
        for path, value in current_values.items()
        if path.startswith(prefix) and value.strip()
    }
    stated = answer.strip()
    if (not stated and not stored_rows) or (stated.isdecimal() and int(stated) == len(stored_rows)):
        return
    raise ProfileFieldValueRefusedError(
        path=DESCENDANT_COUNT_PATH,
        field_label=render_text(_label_key(DESCENDANT_COUNT_PATH)),
        kind=ProfileFieldValueRefusalKind.GOVERNED_ROW,
        door=render_text(_label_key(DESCENDANT_OBJECT_PATH)),
    )


def _label_key(path: str) -> str:
    section_key, _, field_key = path.partition(".")
    return profile_field_label_key(section_key, field_key)


__all__ = ["admit_descendant_count_answer", "build_descendant_count_question"]
