"""What the profile holds of one filed return.

Bytes in custody and figures read are two facts. A return can be stored with
neither its submitted file nor its figures, with its documents and no figure,
or with both; each is told apart here from what the capture recorded beside
the observation and from what calculation history carries, so the listing and
the sync name it the same way.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import StrEnum

from ...core.i18n.render import tr
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ..calculations.observations_repository import ObservationEnvelopePayload, ObservationSourceKind
from .filed_data_ports import FiledRegisterDeclarationProtocol
from .filed_observation_persistence import latest_declarations_by_period
from .filed_observation_ports import FiledObservationProtocol

_SUBMITTED_FILE_CAPTURE_ERROR_METADATA_KEY = "submitted_file_capture_error"
_SUBMITTED_FILE_EXTRACTION_ERROR_METADATA_KEY = "submitted_file_extraction_error"
_SUBMITTED_FILE_ARTEFACT_KIND = "submitted_file"


class FiledHeldState(StrEnum):
    """What is held of a return the register lists."""

    NOT_HELD = "not_held"
    HELD_FIGURES_UNREAD = "held_figures_unread"
    HELD_AND_READ = "held_and_read"
    HELD_NOT_IN_USE = "held_not_in_use"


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


def filed_document_read_with_its_design(
    observation: FiledObservationProtocol, *, operation: PinnedAuthorityOperation
) -> bool:
    """Return whether an observation's figures were read with the design its document is written in now.

    A return read before its own year's design was authored was read with
    another year's, and its boxes are taken again from the bytes in custody.
    """
    return (
        observation.registry_snapshot_ref.revision_id == _document_design(observation, operation=operation).revision_id
    )


def _document_design(
    observation: FiledObservationProtocol, *, operation: PinnedAuthorityOperation
) -> RegistrySnapshotRef:
    return operation.filed_document_ref(
        observation.modelo, filing_year=observation.ejercicio, period=observation.period.registry_token
    )


def _figures_state(
    observation: FiledObservationProtocol,
    *,
    in_force: bool,
    stored: ObservationEnvelopePayload | None,
    operation: PinnedAuthorityOperation,
) -> tuple[FiledHeldState, str | None]:
    if not in_force:
        return FiledHeldState.HELD_NOT_IN_USE, None
    if stored is not None and stored.source_kind is not ObservationSourceKind.AEAT_SEDE_JUSTIFICANTE:
        return FiledHeldState.HELD_NOT_IN_USE, None
    if (
        stored is not None
        and stored.source_metadata.get("aeat_expediente_id") == observation.expediente_id
        and filed_document_read_with_its_design(observation, operation=operation)
        and stored.registry_snapshot_ref == _document_design(observation, operation=operation)
    ):
        return FiledHeldState.HELD_AND_READ, None
    return FiledHeldState.HELD_FIGURES_UNREAD, tr("application.live.filed_data.held_reasons.figures_not_in_history")


def filed_held_states(
    rows: Sequence[FiledRegisterDeclarationProtocol],
    *,
    held_observation: Callable[[tuple[str, int, Period, str]], FiledObservationProtocol | None],
    stored_figures: Callable[[str, Period], ObservationEnvelopePayload | None],
    operation: PinnedAuthorityOperation,
) -> dict[str, tuple[FiledHeldState, str | None]]:
    """Return, by expediente, what is held of each return one register listing names.

    The one answer for the listing and for the sync. A return counts as read
    only while calculation history carries its figures, read with the design of
    its own document. Of the standing returns of one period the latest is the
    one Cadrumo uses; an earlier or withdrawn one, and one whose period holds
    figures that did not come from the register, is held and not in use.

    Args:
        rows: The register rows of one modelo and year.
        held_observation: Reads what custody stores of one listed return.
        stored_figures: Reads what calculation history carries for a modelo and period.
        operation: Generation-pinned authority operation.
    """
    in_force = {
        row.expediente_id
        for row in latest_declarations_by_period(tuple(rows), authority=operation)
        if row.estado.strip().upper() == "ALTA"
    }
    states: dict[str, tuple[FiledHeldState, str | None]] = {}
    for row in rows:
        observation = held_observation((row.modelo, row.ejercicio, row.period, row.expediente_id))
        if observation is None:
            states[row.expediente_id] = FiledHeldState.NOT_HELD, None
            continue
        not_held = filed_document_not_held_reason(observation)
        if not_held is not None:
            states[row.expediente_id] = FiledHeldState.NOT_HELD, not_held
            continue
        unread = filed_figures_unread_reason(observation)
        if unread is not None:
            states[row.expediente_id] = FiledHeldState.HELD_FIGURES_UNREAD, unread
            continue
        states[row.expediente_id] = _figures_state(
            observation,
            in_force=row.expediente_id in in_force,
            stored=stored_figures(row.modelo, row.period),
            operation=operation,
        )
    return states
