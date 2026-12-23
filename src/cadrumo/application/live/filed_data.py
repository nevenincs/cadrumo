"""Filed-declaration register listing helpers for live AEAT workflows.

This module is the read-only selector boundary between the authenticated
Sede declaration register and the heavier capture pipeline. It works only
with application-owned register-row facts:
listing reports expose which AEAT artefact links are available, and selector
helpers narrow one in-memory register result by period, expediente id, and
caller limit before any artefact is downloaded.

The helpers do not authenticate, open browser sessions, persist observations,
or stamp filing records. Those effects belong to
:mod:`cadrumo.application.live.filed_data_capture` and
:mod:`cadrumo.application.live.filed_observation_persistence` after the
live-read gate and registry checks have run.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from ...core.identity.aeat_expediente import AeatExpedienteId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from .errors import LiveApplicationInputError
from .filed_data_ports import FiledRegisterDeclarationProtocol
from .filed_held_state import FiledHeldState, filed_held_state
from .filed_observation_ports import FiledObservationProtocol
from .remote_state_models import FiledDataCaptureFailureRow
from .remote_state_outcomes import bounded_context_text


class FiledDataListingRow(BaseModel):
    """One filed declaration row listed from AEAT without downloading artefacts."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    year: int
    period: Period
    expediente_id: AeatExpedienteId
    status: str
    presented_at: datetime
    has_submitted_file: bool
    has_declaration_copy: bool
    has_justificante: bool
    #: What the profile holds of this return: nothing, its documents without figures, or both.
    held_state: FiledHeldState
    #: The recorded reason when the file is not held or the figures were not read.
    held_reason: str | None = None


class FiledDataListingReport(BaseModel):
    """Read-only filed-declaration listing report."""

    model_config = STRICT_FROZEN_CONFIG

    modelo: str
    year_from: int
    year_to: int
    row_count: int
    rows: tuple[FiledDataListingRow, ...]
    #: Years the register gave no listing for, each named as what happened to it.
    failures: tuple[FiledDataCaptureFailureRow, ...] = ()


class BulkFiledDataListingReport(BaseModel):
    """Read-only filed-declaration listing report across multiple modelos."""

    model_config = STRICT_FROZEN_CONFIG

    modelos: tuple[str, ...]
    year_from: int
    year_to: int
    row_count: int
    failed_count: int
    rows: tuple[FiledDataListingRow, ...]
    failures: tuple[FiledDataCaptureFailureRow, ...]


def select_declarations_for_capture(
    declarations: tuple[FiledRegisterDeclarationProtocol, ...],
    *,
    period: Period | None = None,
    expediente_id: str | None = None,
    limit: int | None = None,
) -> tuple[FiledRegisterDeclarationProtocol, ...]:
    """Select application-owned register-row facts.

    Selection is an in-memory filter over one already-read register result. It
    does not fetch AEAT artefacts or persist local evidence; the capture service
    performs those steps after the live-read gate.
    """
    selected = declarations
    if period is not None:
        selected = tuple(row for row in selected if row.period == period)
    if expediente_id is not None:
        selected = tuple(row for row in selected if row.expediente_id == expediente_id)
    if expediente_id is not None and not selected:
        raise LiveApplicationInputError(
            translated_message="live.errors.expediente_not_found",
            context={"expediente_id": expediente_id},
        )
    if limit is not None:
        selected = selected[:limit]
    return selected


def filed_data_listing_row(
    declaration: FiledRegisterDeclarationProtocol, *, held: FiledObservationProtocol | None
) -> FiledDataListingRow:
    """Return link-availability metadata for one AEAT declaration register item.

    Args:
        declaration: The register row.
        held: What the profile stores of that return, or ``None`` when it stores nothing.

    Returns:
        A :class:`FiledDataListingRow` with archive, declaration-copy, and
        justificante link-availability flags for the declaration, and what
        the profile holds of it.
    """
    held_state, held_reason = filed_held_state(held)
    return FiledDataListingRow(
        modelo=declaration.modelo,
        year=declaration.ejercicio,
        period=declaration.period,
        expediente_id=declaration.expediente_id,
        status=declaration.estado,
        presented_at=declaration.presented_at,
        has_submitted_file=bool(declaration.archive_link_text),
        has_declaration_copy=bool(
            declaration.declaration_copy_link_text,
        ),
        has_justificante=bool(declaration.justificante_link_text),
        held_state=held_state,
        held_reason=None if held_reason is None else bounded_context_text(held_reason),
    )


__all__ = [
    "BulkFiledDataListingReport",
    "FiledDataListingReport",
    "FiledDataListingRow",
    "filed_data_listing_row",
    "select_declarations_for_capture",
]
