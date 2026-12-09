"""The declaration every registered operation makes of whose act it is."""

from __future__ import annotations

from enum import StrEnum


class OperationPersonAct(StrEnum):
    """Whose act a registered operation is, declared by its definition and never inferred.

    A definition cannot be built without it, so an operation registered without
    saying whether it is the person's own act fails to register instead of
    becoming open to every session within its scope.
    """

    NONE = "none"
    """Not a person's act: any admitted session within its scope may run it."""
    PERSONS = "persons"
    """The signed-in person's act, on the desktop application or a local client the person works in."""
    DESKTOP_PERSONS = "desktop_persons"
    """The signed-in person's act in the verified desktop application alone.

    The key, switch, bind, port, clock and session acts, and an operation the
    person drives in the desktop window, are declared so.
    """


__all__ = ["OperationPersonAct"]
