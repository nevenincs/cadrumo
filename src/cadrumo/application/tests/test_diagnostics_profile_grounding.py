"""Diagnostics names missing profile fields in the person's words.

The profile readiness diagnostic reports fields the active profile has not
answered. Its summary names them with the profile schema's own labels, the
words the profile editor shows, and never with a storage path.
"""

from __future__ import annotations

import re

import pytest

from cadrumo.core.config import override_settings
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.hashing import content_hash_hex
from cadrumo.domain.calculations.registry.authority import bundled_indexed_authority
from cadrumo.domain.calculations.registry.authority_artifact import AuthorityGenerationPin, ProfileDecodeContext

from ...domain.calculations.registry.tests.published_authority import published_profile_schema
from ..diagnostics import build_profile_check, profile_field_words
from ..user_profile.preflight import build_profile_preflight_requirement
from ..wizard.status import WizardStatusReport

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

#: Schema-declared paths the wizard report can carry in its missing tuples.
_START_DATE_PATH = "censo.activity_start_date"
_TAX_ID_PATH = "identity.tax_id"

#: A dotted storage path such as ``censo.activity_start_date``.
_DOTTED_KEY = re.compile(r"\b[a-z][a-z0-9_]*\.[a-z][a-z0-9_.]*\b")


def _context() -> ProfileDecodeContext:
    return ProfileDecodeContext(
        schema=published_profile_schema(),
        generation=AuthorityGenerationPin(
            content_hash_hex({"generation": "diagnostics-profile-grounding-fixture"}),
            content_hash_hex({"reader": "diagnostics-profile-grounding-fixture"}),
        ),
    )


def _not_ready(*, missing_required: tuple[str, ...], missing_enrolment: tuple[str, ...] = ()) -> WizardStatusReport:
    return WizardStatusReport(
        active_profile="operator",
        profile_ready=False,
        identity_ready=False,
        enrolment_ready=False,
        missing_required=missing_required,
        missing_enrolment=missing_enrolment,
        profile_present_keys=3,
        profile_total_keys=5,
        auth_provider="certificate",
        login_ready=True,
        next_action=None,
    )


def _editor_label(path: str) -> str:
    return build_profile_preflight_requirement(path, schema=published_profile_schema()).label


@pytest.mark.parametrize("path", [_START_DATE_PATH, _TAX_ID_PATH])
def test_the_known_path_has_a_label_that_differs_from_the_path(path: str) -> None:
    """Anchor the fixture: the assertions below are vacuous if they are equal."""
    assert _editor_label(path) != path


def test_a_known_profile_path_is_named_by_the_editors_label_alone() -> None:
    assert profile_field_words(_START_DATE_PATH, profile_decode_context=_context()) == _editor_label(_START_DATE_PATH)


def test_an_unresolvable_key_is_returned_unchanged_rather_than_guessed() -> None:
    """A key naming no schema field must not acquire an invented label."""
    unknown = "no_such_section.no_such_field"

    assert profile_field_words(unknown, profile_decode_context=_context()) == unknown


@pytest.mark.parametrize("language", list(OutputLanguage))
def test_a_missing_enrolment_field_is_named_by_its_label_and_never_its_path(language: OutputLanguage) -> None:
    with override_settings(cadrumo_output_language=language.value):
        with bundled_indexed_authority().operation() as operation:
            check = build_profile_check(
                _not_ready(missing_required=(), missing_enrolment=(_START_DATE_PATH,)),
                profile_decode_context=_context(),
                operation=operation,
            )
        label = _editor_label(_START_DATE_PATH)

    assert check.status == "warn"
    assert label in check.summary
    assert _DOTTED_KEY.search(check.summary) is None, check.summary
    assert [finding.summary for finding in check.findings] == [label]


def test_several_missing_fields_are_counted_in_the_plural_and_each_named() -> None:
    with override_settings(cadrumo_output_language="es"):
        with bundled_indexed_authority().operation() as operation:
            check = build_profile_check(
                _not_ready(missing_required=(_TAX_ID_PATH,), missing_enrolment=(_START_DATE_PATH,)),
                profile_decode_context=_context(),
                operation=operation,
            )
        labels = (_editor_label(_TAX_ID_PATH), _editor_label(_START_DATE_PATH))

    assert check.summary.startswith("Al perfil le faltan 2 campos obligatorios: "), check.summary
    assert all(label in check.summary for label in labels)
    assert _DOTTED_KEY.search(check.summary) is None, check.summary


def test_a_field_named_as_required_is_not_named_again_as_an_enrolment_field() -> None:
    with bundled_indexed_authority().operation() as operation:
        check = build_profile_check(
            _not_ready(missing_required=(_START_DATE_PATH,), missing_enrolment=(_START_DATE_PATH,)),
            profile_decode_context=_context(),
            operation=operation,
        )

    assert len(check.findings) == 1
