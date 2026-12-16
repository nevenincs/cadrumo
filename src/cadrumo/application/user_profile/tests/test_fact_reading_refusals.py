"""Profile value refusals name the field in served words and never quote the refused value.

Two doors: an edit refused before anything is written, and a read that meets
a value already stored which the taxpayer reading cannot take. The read's
refusal also serves the step that opens the field, so a frontend points the
person at it instead of offering a bare retry.
"""

from __future__ import annotations

import pytest

from ....core.external_constants import OutputLanguage
from ....core.i18n.render import tr
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.user_profile.labels import profile_field_label_key
from ...operations.error_detail import build_operation_error_detail
from ...operations.next_step import OperationOpenProfileFieldStepV1
from ...wizard.catalogue import build_setup_flow
from ...wizard.patch_edit import validate_profile_field_answer
from ..fact_reading import ProfileFactUnreadableFieldError, ProfileFieldValueRefusalKind, ProfileFieldValueRefusedError
from ..projections import projection_for_taxpayer

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

# Synthetic identifiers: 12345678 mod 23 selects Z, so A is a wrong check letter.
_WRONG_CHECK_LETTER_NIF = "12345678A"
_VALID_NIF = "12345678Z"


def _label(path: str) -> str:
    section_key, _, field_key = path.partition(".")
    return tr(profile_field_label_key(section_key, field_key))


def test_a_stored_wrong_nif_refuses_the_read_naming_the_field_and_offering_it(
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(ProfileFactUnreadableFieldError) as raised:
        projection_for_taxpayer(
            {"identity.tax_id": _WRONG_CHECK_LETTER_NIF}, tax_id_default=_VALID_NIF, authority=operation
        )

    detail = build_operation_error_detail(raised.value)

    assert detail is not None
    assert detail.error_code == "REFUSED_PROFILE_FACT_UNREADABLE_FIELD"
    assert {entry.key for entry in detail.context} == {"field", "path", "reading"}
    assert detail.refusal_words is not None
    assert _WRONG_CHECK_LETTER_NIF not in detail.model_dump_json()
    step = detail.next_step
    assert isinstance(step, OperationOpenProfileFieldStepV1)
    assert step.path == "identity.tax_id"
    assert detail.refusal_words_language is not None
    language = detail.refusal_words_language
    label = tr(profile_field_label_key("identity", "tax_id"), locale=language.value)
    assert label in step.words
    assert label in detail.refusal_words


def test_a_stored_label_in_a_closed_vocabulary_refuses_the_read_naming_that_field(
    operation: PinnedAuthorityOperation,
) -> None:
    with pytest.raises(ProfileFactUnreadableFieldError) as raised:
        projection_for_taxpayer(
            {"identity.tax_id": _VALID_NIF, "taxpayer_type.irpf_income_categories": "Actividad económica"},
            tax_id_default=_VALID_NIF,
            authority=operation,
        )

    detail = build_operation_error_detail(raised.value)

    assert detail is not None
    assert isinstance(detail.next_step, OperationOpenProfileFieldStepV1)
    assert detail.next_step.path == "taxpayer_type.irpf_income_categories"
    assert "Actividad económica" not in detail.model_dump_json()


@pytest.mark.parametrize(
    ("path", "value", "kind"),
    [
        ("identity.tax_id", _WRONG_CHECK_LETTER_NIF, ProfileFieldValueRefusalKind.TAX_ID),
        ("taxpayer_type.irpf_income_categories", "salario", ProfileFieldValueRefusalKind.CHOICE),
        ("taxpayer_type.declaration_roles", "comunidad", ProfileFieldValueRefusalKind.CHOICE),
    ],
)
def test_an_edit_its_question_refuses_is_refused_with_a_typed_reason(
    operation: PinnedAuthorityOperation, path: str, value: str, kind: ProfileFieldValueRefusalKind
) -> None:
    with pytest.raises(ProfileFieldValueRefusedError) as raised:
        validate_profile_field_answer(build_setup_flow(operation), path=path, value=value, authority=operation)

    assert raised.value.kind is kind
    assert raised.value.path == path
    detail = build_operation_error_detail(raised.value)
    assert detail is not None
    assert detail.error_code == "REFUSED_PROFILE_FIELD_VALUE"
    assert {entry.key for entry in detail.context} == {"field", "path", "refusal", "choices"}
    assert detail.refusal_words is not None
    assert _label(path) in detail.refusal_words
    assert value not in detail.model_dump_json()


def test_the_choice_refusal_lists_the_answers_in_words(operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(ProfileFieldValueRefusedError) as raised:
        validate_profile_field_answer(
            build_setup_flow(operation),
            path="taxpayer_type.irpf_income_categories",
            value="Actividad económica",
            authority=operation,
        )

    detail = build_operation_error_detail(raised.value)

    assert detail is not None
    assert detail.refusal_words is not None
    assert tr("wizard.setup.taxpayer-type.irpf-income-categories.choices.actividad-economica.label") in (
        detail.refusal_words
    )
    assert "actividad_economica" not in detail.refusal_words


def test_admitted_answers_return_their_canonical_form(operation: PinnedAuthorityOperation) -> None:
    flow = build_setup_flow(operation)

    assert (
        validate_profile_field_answer(flow, path="identity.tax_id", value=_VALID_NIF, authority=operation) == _VALID_NIF
    )
    assert (
        validate_profile_field_answer(
            flow, path="taxpayer_type.irpf_income_categories", value="trabajo, actividad_economica", authority=operation
        )
        == "actividad_economica,trabajo"
    )
    assert validate_profile_field_answer(flow, path="identity.tax_id", value="  ", authority=operation) == "  "
    assert (
        validate_profile_field_answer(flow, path="contact.contact_person_phone", value="x", authority=operation) == "x"
    )


def test_the_step_is_worded_in_the_language_it_is_asked_for(operation: PinnedAuthorityOperation) -> None:
    with pytest.raises(ProfileFactUnreadableFieldError) as raised:
        projection_for_taxpayer(
            {"identity.tax_id": _WRONG_CHECK_LETTER_NIF}, tax_id_default=_VALID_NIF, authority=operation
        )

    step = raised.value.operation_next_step(OutputLanguage.ES)

    assert isinstance(step, OperationOpenProfileFieldStepV1)
    assert step.words == tr(
        "application.user_profile.next_step.correct_profile_field",
        field=tr(profile_field_label_key("identity", "tax_id"), locale="es"),
        locale="es",
    )
