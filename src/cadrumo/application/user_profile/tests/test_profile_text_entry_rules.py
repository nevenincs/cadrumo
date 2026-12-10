"""Free text admits only a line break and a tab among control characters, and its entry bound, at every write."""

from __future__ import annotations

import pytest

from ....core.external_constants import PROVENANCE_SOURCE_MANUAL_CLI
from ....core.text_bounds import PROFILE_TEXT_MAX_LENGTH
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.published_authority import published_profile_schema
from ....domain.user_profile.errors import ProfileSchemaValidationError
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, create_user_profile_record
from ..validation import (
    TEXT_CONTROL_CHARACTER_ISSUE_CODE,
    TEXT_LENGTH_ISSUE_CODE,
    ProfileValidationService,
    refuse_overlong_profile_text,
    reject_invalid_profile_facts,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

_BUCKET = "51300000-0000-4000-8000-000000000515"
_DESCRIPTION = "activities.description"
_OTHER = "provenance.source"


def _write(value: str, *, changed: str = _DESCRIPTION) -> None:
    reject_invalid_profile_facts(
        _BUCKET,
        (
            UserProfileFact(path=_DESCRIPTION, value=value),
            UserProfileFact(path=_OTHER, value=PROVENANCE_SOURCE_MANUAL_CLI),
        ),
        require_complete=False,
        schema=published_profile_schema(),
        changed_paths=frozenset({changed}),
    )


@pytest.mark.parametrize("character", ["\x00", "\r", "\x1b", "\x7f", "\x85"])
def test_a_control_character_is_refused_naming_the_field_and_never_the_value(character: str) -> None:
    with pytest.raises(ProfileSchemaValidationError) as refused:
        _write(f"Consultoría{character}secreta")

    assert refused.value.translated_message == "application.user_profile.errors.profile_text_control_character"
    context = refused.value.context
    assert context is not None
    assert context["path"] == _DESCRIPTION
    assert set(context) == {"field", "path"}
    assert "secreta" not in str(refused.value)
    assert "secreta" not in repr(context)


def test_a_line_break_and_a_tab_are_text() -> None:
    _write("Consultoría\n\tinformática")


def test_a_stored_control_character_does_not_refuse_a_write_to_another_field() -> None:
    _write("legacy\x00value", changed=_OTHER)


def test_the_issue_report_names_a_stored_control_character_at_its_path() -> None:
    report = ProfileValidationService(schema=published_profile_schema()).validate_facts(
        _BUCKET, (UserProfileFact(path=_DESCRIPTION, value="legacy\x00value"),)
    )
    assert [(issue.code, issue.path) for issue in report.issues if issue.path == _DESCRIPTION] == [
        (TEXT_CONTROL_CHARACTER_ISSUE_CODE, _DESCRIPTION)
    ]


def test_a_text_past_the_entry_bound_is_refused_at_the_write_that_touches_it() -> None:
    _write("a" * PROFILE_TEXT_MAX_LENGTH)
    with pytest.raises(ProfileSchemaValidationError) as refused:
        _write("a" * (PROFILE_TEXT_MAX_LENGTH + 1))

    assert refused.value.translated_message == "application.user_profile.errors.profile_text_too_long"
    assert refused.value.context is not None
    assert refused.value.context["limit"] == PROFILE_TEXT_MAX_LENGTH


def test_a_stored_text_past_the_entry_bound_is_held_and_refuses_no_filing(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    """The entry bound judges a write; only a filing record's capacity refuses a stored text."""
    record = create_user_profile_record(
        context=authority_operation.profile_create_context(),
        profile_id=_BUCKET,
        facts=(UserProfileFact(path=_DESCRIPTION, value="a" * (PROFILE_TEXT_MAX_LENGTH + 1)),),
        setup_state=ProfileSetupState.INCOMPLETE,
    )
    report = ProfileValidationService(schema=published_profile_schema()).validate_record(record)
    assert TEXT_LENGTH_ISSUE_CODE in {issue.code for issue in report.issues}
    refuse_overlong_profile_text(record, schema=published_profile_schema())
    _write("a" * (PROFILE_TEXT_MAX_LENGTH + 1), changed=_OTHER)
