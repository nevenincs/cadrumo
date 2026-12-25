"""The words a person reads for each registered operation, in the person's language.

An operation's registered identity is a protocol token. A frontend that lists
operations shows each one by its action name and a one-line description, and
groups them under a family name; the identity stays a hidden key. Every
locale catalogue words each registered operation under
``operation.definition.<identity>`` and each family under
``operation.family.<family>``.
"""

from __future__ import annotations

from ...core.external_constants import OutputLanguage
from ...core.i18n.render import lookup_translation, tr


def operation_family(definition_id: str) -> str:
    """Return the leading segment an operation's identity is grouped under."""
    return definition_id.split(".", 1)[0]


def operation_name(definition_id: str) -> str:
    """Return the operation's action name in the current language."""
    return tr(f"operation.definition.{definition_id}.name")


def operation_description(definition_id: str) -> str:
    """Return the operation's one-line description in the current language."""
    return tr(f"operation.definition.{definition_id}.description")


def operation_family_name(family: str) -> str:
    """Return the name of an operation family in the current language."""
    return tr(f"operation.family.{family}")


def served_operation_name(definition_id: str, *, language: str) -> str | None:
    """Return the operation's action name in ``language``, or ``None`` when no catalogue words it."""
    return lookup_translation(f"operation.definition.{definition_id}.name", locale=language)


def served_operation_words(definition_id: str, *, language: OutputLanguage) -> tuple[str, str] | None:
    """Return the operation's name and description in ``language``, or ``None`` when either is unworded.

    A served read names a run of an operation that may no longer be registered;
    such a run has no words, and a frontend says so rather than show its identity.
    """
    name = served_operation_name(definition_id, language=language.value)
    description = lookup_translation(f"operation.definition.{definition_id}.description", locale=language.value)
    return None if name is None or description is None else (name, description)


__all__ = [
    "operation_description",
    "operation_family",
    "operation_family_name",
    "operation_name",
    "served_operation_name",
    "served_operation_words",
]
