"""Declared desktop shell keys for the words of a Modelo's lifecycle."""

from typing import Final

#: The words of the confirmation the window asks before it records a verified
#: declaration as filed. The words are the application's own, shared with the
#: terminal workbench, so the window names them under their application keys.
DESKTOP_MODELO_LIFECYCLE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "application.modelo.lifecycle.file_confirm_accept",
        "application.modelo.lifecycle.file_confirm_cancel",
        "application.modelo.lifecycle.file_confirm_message",
        "application.modelo.lifecycle.file_confirm_title",
    }
)
