"""Behavior handler for the ``aeat app modelo export-archive build`` verb.

Writes the export archive of a resolved calculation: a plain ZIP holding a
summary in the operator's language and the official filing file. The verb is
local-only and never contacts AEAT. It reuses
:func:`~application.modelo.export.export_modelo_revision` for the filing file,
so it inherits every export-time safety gate (evidence completeness,
cross-period clean state, IVA wallet reconciliation) and appends the usual
``MODELO_EXPORTED`` bucket event.

See Also:
    :func:`~application.modelo.export_archive.build_export_archive`
        Application builder for the export archive.
    :mod:`~entrypoints.cli.modelo_export_archive_results`
        Typed JSON payload schema emitted by this verb.
"""

from __future__ import annotations

import typer

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

from ...application.modelo.export_archive_operation import (
    ModeloExportArchiveBuildPublicResultV1,
    ModeloExportArchiveBuildRequest,
)
from ...application.modelo.operator_inputs import ModeloExportArchiveBuildOperatorInput
from ...core.i18n.render import tr
from .common import emit_envelope
from .modelo_cli_support import (
    parse_revision_selector,
    resolve_actor_option,
)
from .modelo_export_archive_rendering import (
    export_archive_build_result_lines,
    export_archive_build_result_payload,
)
from .operation_modelo_export_archive import run_modelo_export_archive_build
from .operation_modelo_verification import select_modelo_work_revision_for_cli


def export_archive_build(
    ctx: typer.Context,
    **input_values: object,
) -> None:
    """Write the export archive for the resolved revision."""
    operator_input = ModeloExportArchiveBuildOperatorInput.model_validate(input_values)
    if (
        operator_input.output is None
        or not str(operator_input.output).strip()
        or str(operator_input.output).strip() == "."
    ):
        raise typer.BadParameter(tr("cli.app.modelo.export_archive.errors.output_required"))
    client, selected_revision = select_modelo_work_revision_for_cli(
        ctx,
        calculation_revision_id=operator_input.revision,
        work_unit_id=operator_input.work_unit_id,
        modelo=operator_input.modelo,
        year=operator_input.year,
        period=operator_input.period,
        revision=operator_input.registry_revision,
        bucket_id=operator_input.bucket_id,
        selector=parse_revision_selector(operator_input.select),
        default_for="export",
    )
    completed = run_modelo_export_archive_build(
        client,
        ModeloExportArchiveBuildRequest(
            profile_id=client.profile_id,
            calculation_revision_id=selected_revision.calculation_revision_id,
            output_path=str(operator_input.output.resolve()),
            actor=resolve_actor_option(operator_input.actor),
            refund_election=operator_input.refund_election,
            payment_election=operator_input.payment_election,
            prior_domiciliation_election=operator_input.prior_domiciliation_election,
            notes=operator_input.notes,
        ),
        work_unit_id=selected_revision.unit.work_unit_id,
    )
    result = completed.projection
    if not isinstance(result, ModeloExportArchiveBuildPublicResultV1):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    build_result = result.to_result()
    emit_envelope(
        ctx,
        command="modelo.export_archive.build",
        result=export_archive_build_result_payload(build_result),
        lines=export_archive_build_result_lines(build_result, export_bucket_event_id=result.export_bucket_event_id),
    )


export_archive_build.__dict__["__input_model__"] = ModeloExportArchiveBuildOperatorInput
