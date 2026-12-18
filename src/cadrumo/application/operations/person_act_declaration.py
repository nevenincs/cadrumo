"""The declaration every registered operation makes of whose act it is."""

from __future__ import annotations

from enum import StrEnum


class OperationPersonAct(StrEnum):
    """Whose act a registered operation is, declared by its definition and never inferred.

    A person's act is one only the signed-in person may do, refused to an
    agent with ``person_act_required``. The declaration is kept to credentials
    and secrets, access management, and the live AEAT Sede browser, which hand
    over what proves the person's identity or act in their name at the tax
    authority, and to the few desktop acts that read a file the person picks
    there, write the profile's archive or finish creating the profile. Every
    other operation is ``NONE`` and open to the agent.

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
