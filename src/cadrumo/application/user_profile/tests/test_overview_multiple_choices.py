"""A field the wizard asks with checkboxes is served as its closed answers, several at once.

The schema types these fields as plain text holding comma-joined tokens, so
the page offered a text box: a person typed the words of an answer, which the
reading then refused, and a saved answer showed as its raw token. The overview
now serves the wizard's answers with their words and says the field holds
several, so a surface offers each by name and stores the tokens.
"""

from __future__ import annotations

import pytest

from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ...wizard.catalogue import build_setup_flow
from ...wizard.models import WizardWidget
from ..overview import ProfileFieldView, build_profile_overview

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE_ID = "11111111-1111-4111-8111-111111111115"


def _fields(operation: PinnedAuthorityOperation, *facts: UserProfileFact) -> dict[str, ProfileFieldView]:
    record = create_user_profile_record(
        context=operation.profile_create_context(),
        profile_id=_PROFILE_ID,
        setup_state=ProfileSetupState.INCOMPLETE,
        facts=(UserProfileFact(path="taxpayer_type.entity_type", value="natural_person"), *facts),
    )
    overview = build_profile_overview(
        record, schema=operation.profile_schema(), flow=build_setup_flow(operation), authority=operation
    )
    return {field.path: field for section in overview.sections for field in section.fields}


def test_every_checkbox_question_serves_its_field_as_several_named_answers(
    operation: PinnedAuthorityOperation,
) -> None:
    flow = build_setup_flow(operation)
    checkbox_questions = [
        question
        for section in flow.sections
        for question in section.questions
        if question.widget is WizardWidget.CHECKBOX and question.profile_key is not None and question.choices
    ]
    assert checkbox_questions, "the wizard must ask a checkbox question, or this proves nothing"
    fields = _fields(operation)

    for question in checkbox_questions:
        assert question.profile_key is not None
        field = fields[question.profile_key]
        assert field.multiple, question.profile_key
        assert [(choice.value, choice.label) for choice in field.choices] == [
            (choice.value, tr(choice.label)) for choice in question.choices
        ]


def test_a_field_answered_by_picking_one_is_not_served_as_several(operation: PinnedAuthorityOperation) -> None:
    fields = _fields(operation)

    assert fields["taxpayer_type.entity_type"].choices
    assert not fields["taxpayer_type.entity_type"].multiple
    assert not fields["identity.tax_id"].choices
    assert not fields["identity.tax_id"].multiple


def test_a_stored_answer_keeps_its_tokens_beside_the_served_words(operation: PinnedAuthorityOperation) -> None:
    fields = _fields(
        operation, UserProfileFact(path="taxpayer_type.irpf_income_categories", value="actividad_economica,trabajo")
    )

    field = fields["taxpayer_type.irpf_income_categories"]
    assert field.value == "actividad_economica,trabajo"
    assert {"actividad_economica", "trabajo"} <= {choice.value for choice in field.choices}
