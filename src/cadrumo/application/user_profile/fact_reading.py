"""Refusals for profile facts the typed reading cannot take, at the write and at the read.

A value the readers refuse must never be stored: the write door refuses it
with the reason, naming the field by its label. A profile that already holds
one stops each read that projects it with a typed refusal naming the field,
and offers opening that field, instead of failing with a validator's prose.
Neither refusal quotes the refused value, which can be a private tax
identifier.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...domain.user_profile.errors import ProfileFactUnreadableError, UserProfileError
from ...domain.user_profile.labels import profile_field_label_key
from ..operations.next_step import (
    OperationNextStepErrorMixin,
    OperationNextStepWording,
    OperationOpenProfileFieldStepV1,
    is_profile_field_path,
)

_CORRECT_PROFILE_FIELD_LOCALE_KEY: Final[str] = "application.user_profile.next_step.correct_profile_field"


class ProfileFieldValueRefusalKind(StrEnum):
    """Why a profile edit was refused a value; each kind has its own sentence."""

    #: The field holds a Spanish NIF, NIE or CIF and the value fails its shape or check character.
    TAX_ID = "tax_id"
    #: The field offers a closed set of answers and the value is not one of them.
    CHOICE = "choice"
    #: The value is not one the field's question admits.
    VALUE = "value"
    #: The field belongs to a row only its section's own operation writes, whatever the value.
    GOVERNED_ROW = "governed_row"


_REFUSAL_LOCALE_KEYS: Final[dict[ProfileFieldValueRefusalKind, str]] = {
    ProfileFieldValueRefusalKind.TAX_ID: "application.user_profile.errors.field_value_tax_id_invalid",
    ProfileFieldValueRefusalKind.CHOICE: "application.user_profile.errors.field_value_outside_choices",
    ProfileFieldValueRefusalKind.VALUE: "application.user_profile.errors.field_value_invalid",
    ProfileFieldValueRefusalKind.GOVERNED_ROW: "application.user_profile.errors.field_value_governed_row",
}


class ProfileFieldValueRefusedError(UserProfileError):
    """A profile edit offered a value its field does not admit; nothing was written.

    The sentence names the field by its label and, for a closed set, the
    answers it offers, or for a governed row the section whose own door
    writes it; it never quotes the refused value.
    """

    def __init__(
        self,
        *,
        path: str,
        field_label: str,
        kind: ProfileFieldValueRefusalKind,
        choices: str = "",
        door: str = "",
    ) -> None:
        """Name the field at ``path`` and why its value was refused."""
        super().__init__(
            f"profile field {path} refused a value: {kind.value}",
            context={
                "field": field_label,
                "path": path,
                "refusal": kind.value,
                "choices": choices,
                **({"door": door} if door else {}),
            },
            translated_message=_REFUSAL_LOCALE_KEYS[kind],
        )
        # Held privately: public attributes join the served error context.
        self._path = path
        self._kind = kind

    @property
    def path(self) -> str:
        """The schema path of the refused field."""
        return self._path

    @property
    def kind(self) -> ProfileFieldValueRefusalKind:
        """Why the value was refused."""
        return self._kind


class ProfileFactUnreadableFieldError(OperationNextStepErrorMixin, ProfileFactUnreadableError):
    """A stored profile fact a read could not take, with the step that opens that field."""


def correct_profile_field_step(path: str) -> OperationNextStepWording:
    """Offer opening the profile field at ``path`` to correct it, its label worded in the step's language."""
    section_key, _, field_key = path.partition(".")

    def worded(language: OutputLanguage) -> OperationOpenProfileFieldStepV1:
        label = tr(profile_field_label_key(section_key, field_key), locale=language.value)
        return OperationOpenProfileFieldStepV1(
            path=path,
            words=tr(_CORRECT_PROFILE_FIELD_LOCALE_KEY, field=label, locale=language.value),
        )

    return worded


def unreadable_profile_fact_refusal(error: ProfileFactUnreadableError) -> ProfileFactUnreadableError:
    """Return ``error`` carrying the step that opens the field it names, when a profile surface can open it."""
    path = error.refusals[0].path
    if isinstance(error, ProfileFactUnreadableFieldError) or not is_profile_field_path(path):
        return error
    return ProfileFactUnreadableFieldError(
        error.refusals,
        field_label=error.field_label,
        next_step=correct_profile_field_step(path),
    )


__all__ = [
    "ProfileFactUnreadableFieldError",
    "ProfileFieldValueRefusalKind",
    "ProfileFieldValueRefusedError",
    "correct_profile_field_step",
    "unreadable_profile_fact_refusal",
]
