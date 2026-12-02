"""The words a person reads for each registered operation, in the person's language.

An operation's registered identity is a protocol token. A frontend that lists
operations shows each one by its action name and a one-line description, and
groups them under a family name; the identity stays a hidden key. Every
locale catalogue words each registered operation under
``operation.definition.<identity>`` and each family under
``operation.family.<family>``.
"""

from __future__ import annotations

from ...core.i18n.render import tr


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


__all__ = ["operation_description", "operation_family", "operation_family_name", "operation_name"]
