"""What the profile holds of one filed return.

Bytes in custody and figures read are two facts. A return can be stored with
neither its submitted file nor its figures, with its documents and no figure,
or with both; each is told apart here from what the capture recorded beside
the observation, so every reader of the stored state names it the same way.
"""

from __future__ import annotations

from enum import StrEnum

from .filed_observation_ports import FiledObservationProtocol

_SUBMITTED_FILE_CAPTURE_ERROR_METADATA_KEY = "submitted_file_capture_error"
_SUBMITTED_FILE_EXTRACTION_ERROR_METADATA_KEY = "submitted_file_extraction_error"
_SUBMITTED_FILE_ARTEFACT_KIND = "submitted_file"


class FiledHeldState(StrEnum):
    """What is held of a return the register lists."""

    NOT_HELD = "not_held"
    HELD_FIGURES_UNREAD = "held_figures_unread"
    HELD_AND_READ = "held_and_read"


def filed_document_not_held_reason(observation: FiledObservationProtocol) -> str | None:
    """Return why a stored return's submitted file is not in custody, or ``None`` when nothing says so.

    A return whose file the AEAT did not give is stored with that failure
    recorded and without the file. It is asked for again until the file is held.
    """
    if any(artefact.kind == _SUBMITTED_FILE_ARTEFACT_KIND for artefact in observation.artefacts):
        return None
    return observation.metadata.get(_SUBMITTED_FILE_CAPTURE_ERROR_METADATA_KEY, "").strip() or None


def filed_figures_unread_reason(observation: FiledObservationProtocol) -> str | None:
    """Return why an observation's figures were not read, or ``None`` when they were.

    An observation can hold its documents and still carry no figure, with the
    reader's refusal recorded beside them.
    """
    if observation.casillas:
        return None
    return observation.metadata.get(_SUBMITTED_FILE_EXTRACTION_ERROR_METADATA_KEY, "").strip() or None


def filed_held_state(observation: FiledObservationProtocol | None) -> tuple[FiledHeldState, str | None]:
    """Return what is held of a return, with the recorded reason when something is missing."""
    if observation is None:
        return FiledHeldState.NOT_HELD, None
    not_held = filed_document_not_held_reason(observation)
    if not_held is not None:
        return FiledHeldState.NOT_HELD, not_held
    unread = filed_figures_unread_reason(observation)
    if unread is not None:
        return FiledHeldState.HELD_FIGURES_UNREAD, unread
    return FiledHeldState.HELD_AND_READ, None


__all__ = [
    "FiledHeldState",
    "filed_document_not_held_reason",
    "filed_figures_unread_reason",
    "filed_held_state",
]
