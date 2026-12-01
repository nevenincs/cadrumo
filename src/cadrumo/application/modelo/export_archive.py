"""Build the export archive of a sealed Modelo calculation.

Core type: :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.

The export archive is a plain ZIP the operator chooses to write, made from an
already-verified or filed :class:`~CalculationRevision`. It holds two files,
both named and written for a person in the operator's language: a summary
they read first (see
:func:`~application.modelo.export_archive_summary.export_archive_summary`) and
the official filing file in AEAT's design, named by the modelo and period in
words. Neither carries an internal identifier, a checksum manifest or a
machine descriptor; what the operator does with the archive is theirs to
decide.

The archive is assembled in memory and published once, atomically, so a
failure never leaves a partial archive or a loose member file at the
destination. Nothing here mutates encrypted bucket state or persists a
catalogue record.

See Also:
    :func:`~application.modelo.export.export_modelo_revision`:
        Produces the filing file bytes the archive carries.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field

from ...core import atomic_write
from ...core.errors.hierarchy import CadrumoError, TerminalPreconditionErrorMixin
from ...core.external_constants import OutputLanguage
from ...core.filing_year import FilingYear
from ...core.i18n.render import tr
from ...core.identity.hex_ids import CalculationRevisionId, WorkUnitId
from ...core.modelo_export_artefact import ModeloExportArtefact
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.period import Period
from ...core.time.clock import now
from ...domain.calculations.registry.schema_references import RegistrySnapshotRef
from ...domain.invoices.models import Invoice
from ...domain.modelos.calculation_revision import CURRENT_SEALED_REVISION_STATES, CalculationRevision
from ...domain.modelos.filing_text import ModeloActorLabel
from ...domain.modelos.work_unit import WorkUnit
from ..calculations.revision_carry_gate import revision_carry_outcome
from .export_archive_summary import ExportArchiveTaxpayer, export_archive_summary
from .lifecycle_view_refusal_doors import unit_revisions_verdict
from .refusal_door_verdicts import caller_defect_verdict, registry_defect_verdict, stored_defect_verdict
from .work_form_export_offer import artefact_save_format, revision_file_format
from .work_form_wording import modelo_number, period_words

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.schema import RegistrySnapshot

_FILE_NAME_UNSAFE: Final[str] = '\\/:*?"<>|'
"""Characters no file name may hold on any system the archive is opened on."""


class ExportArchiveError(TerminalPreconditionErrorMixin[object], CadrumoError):
    """Base error for export-archive build failures."""


class ExportArchiveRevisionStateError(ExportArchiveError):
    """Raised when the source revision is not eligible for an export archive.

    Eligible states are ``VERIFICADO_COMPLETO`` and ``PRESENTADO`` (see
    :data:`CURRENT_SEALED_REVISION_STATES`): the archive carries a filing-grade
    figure, so a bare draft or a superseded revision is refused before any
    bytes are written.
    """


class ExportArchiveBuildResult(BaseModel):
    """Receipt produced by :func:`build_export_archive`; its fields are for callers, not the archive."""

    model_config = STRICT_FROZEN_CONFIG

    output_path: Path
    work_unit_id: WorkUnitId
    calculation_revision_id: CalculationRevisionId
    modelo: str = Field(min_length=1, max_length=16)
    filing_year: FilingYear
    period: Period
    revision_state: str = Field(min_length=1)
    built_at: datetime
    built_by: ModeloActorLabel
    #: The names of the files inside the archive, in the operator's language.
    file_names: tuple[str, ...] = Field(min_length=1)


def build_export_archive(
    *,
    revision: CalculationRevision,
    work_unit: WorkUnit,
    filing_bytes: bytes,
    output_path: Path,
    built_by: str,
    operation: PinnedAuthorityOperation,
    invoices: Mapping[str, Invoice],
    taxpayer: ExportArchiveTaxpayer | None,
    language: OutputLanguage,
    notes: str = "",
    generated_at: datetime | None = None,
) -> ExportArchiveBuildResult:
    """Write the export archive ZIP for ``revision`` to ``output_path``.

    Core type: :class:`~cadrumo.domain.modelos.calculation_revision.CalculationRevision`.

    ``revision`` must be in a filing-grade state (``VERIFICADO_COMPLETO`` or
    ``PRESENTADO``); see :data:`CURRENT_SEALED_REVISION_STATES`. ``work_unit``
    is the revision's parent; the caller confirms the binding, and a mismatch
    is refused. ``filing_bytes`` is the already-rendered filing file (the
    caller obtains it from
    :func:`~application.modelo.export.export_modelo_revision`, which owns every
    export-time safety gate), so this function does not re-validate export
    eligibility beyond the revision-state check.

    The archive holds the summary, named in ``language`` so it sorts first,
    and the filing file, named by the modelo and period in ``language`` with
    the extension its export layout gives it. ``notes``, when given, is
    written into the summary.

    Raises:
        ExportArchiveRevisionStateError: If ``revision.state`` is not in
            :data:`CURRENT_SEALED_REVISION_STATES`.
        ExportArchiveError: If ``work_unit`` does not own ``revision``, its
            registry coordinate disagrees, or the registry revision can no
            longer be confirmed or declares no export layout.
    """
    if work_unit.work_unit_id != revision.work_unit_id:
        raise ExportArchiveError(
            translated_message="application.modelo.errors.export_archive_generic",
            context={
                "work_unit_id": work_unit.work_unit_id,
                "revision_work_unit_id": revision.work_unit_id,
            },
            precondition_verdict=caller_defect_verdict("export_archive_unit_revision_pair"),
        )
    if revision.registry_snapshot_ref != RegistrySnapshotRef(
        modelo=work_unit.modelo,
        revision_id=work_unit.revision_id,
        modelo_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
    ):
        raise ExportArchiveError(
            translated_message="application.modelo.errors.export_archive_generic",
            context={"work_unit_id": work_unit.work_unit_id, "detail": "registry snapshot coordinate mismatch"},
            precondition_verdict=stored_defect_verdict("export_archive_snapshot_coordinate"),
        )
    carry_outcome = revision_carry_outcome(revision.registry_snapshot_ref, operation=operation)
    if carry_outcome.refused:
        raise ExportArchiveError(
            translated_message="application.modelo.errors.export_archive_generic",
            context={
                "work_unit_id": work_unit.work_unit_id,
                "detail": carry_outcome.detail or "registry revision cannot be re-confirmed",
            },
            precondition_verdict=registry_defect_verdict("export_archive_revision_reconfirmed"),
        )
    if revision.state not in CURRENT_SEALED_REVISION_STATES:
        raise ExportArchiveRevisionStateError(
            translated_message="application.modelo.errors.export_archive_revision_state",
            context={
                "calculation_revision_id": revision.calculation_revision_id,
                "state": revision.state.value,
                "eligible_states": ", ".join(sorted(s.value for s in CURRENT_SEALED_REVISION_STATES)),
            },
            precondition_verdict=unit_revisions_verdict("export_archive_revision_state", work_unit.work_unit_id),
        )

    built_at = generated_at or now()
    snapshot = _revision_snapshot(work_unit, operation=operation)
    filing_file_name = _filing_file_name(work_unit, snapshot, language)
    summary = export_archive_summary(
        revision=revision,
        work_unit=work_unit,
        invoices=invoices,
        taxpayer=taxpayer,
        built_at=built_at,
        notes=notes,
        filing_file_name=filing_file_name,
        language=language,
        snapshot=snapshot,
        operation=operation,
    )
    members = ((summary.file_name, summary.encoded()), (filing_file_name, filing_bytes))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members:
            archive.writestr(name, payload)
    # The members are plaintext filing evidence, so they reach disk only inside
    # the finished archive: none exists as a file of its own that a hard
    # process stop could strand beside the destination.
    atomic_write.atomic_write_bytes(output_path, buffer.getvalue())

    return ExportArchiveBuildResult(
        output_path=output_path,
        work_unit_id=work_unit.work_unit_id,
        calculation_revision_id=revision.calculation_revision_id,
        modelo=str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period,
        revision_state=revision.state.value,
        built_at=built_at,
        built_by=built_by,
        file_names=tuple(name for name, _payload in members),
    )


def _revision_snapshot(work_unit: WorkUnit, *, operation: PinnedAuthorityOperation) -> RegistrySnapshot:
    """The registry snapshot at the grade the period's year reaches, as the calculation report reads it."""
    modelo = str(work_unit.modelo)
    filing_year = work_unit.period.filing_year
    period = work_unit.period.registry_token
    return operation.snapshot(
        modelo,
        filing_year=filing_year,
        period=period,
        grade=operation.reachable_authority_grade(modelo, filing_year=filing_year, period=period),
    )


def _filing_file_name(work_unit: WorkUnit, snapshot: RegistrySnapshot, language: OutputLanguage) -> str:
    """The filing file's name: the modelo and period in words, with the extension its export layout gives it."""
    extension = artefact_save_format(ModeloExportArtefact.FICHERO_BOE, revision_file_format(snapshot))
    if extension is None:
        raise ExportArchiveError(
            translated_message="application.modelo.errors.export_archive_generic",
            context={"work_unit_id": work_unit.work_unit_id, "detail": "the revision declares no export layout"},
            precondition_verdict=registry_defect_verdict("export_archive_export_layout"),
        )
    modelo = str(work_unit.modelo)
    stem = tr(
        "application.modelo.export_archive_summary.filing_file_name",
        modelo=modelo_number(modelo, language),
        period=period_words(work_unit.period, language),
        locale=language.value,
    )
    safe = "".join("-" if character in _FILE_NAME_UNSAFE else character for character in stem)
    return f"{safe}.{extension}"


__all__ = [
    "ExportArchiveBuildResult",
    "ExportArchiveError",
    "ExportArchiveRevisionStateError",
    "build_export_archive",
]
