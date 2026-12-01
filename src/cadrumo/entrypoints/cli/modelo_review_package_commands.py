"""Behavior handlers for the ``aeat app modelo review-package`` verb group.

Assembles a review package (``build``) and verifies one (``verify``). Both
verbs are local-only: they never contact AEAT. ``build`` internally reuses
:func:`~application.modelo.export.export_modelo_revision` to obtain the
fichero-BOE draft bytes it bundles, so it inherits every export-time safety
gate (evidence completeness, cross-period clean state, IVA wallet
reconciliation) and also appends the usual ``MODELO_EXPORTED`` bucket event.

See Also:
    :func:`~application.modelo.review_package.build_review_package`
        Application builder for review packages.
    :mod:`~entrypoints.cli.modelo_review_package_results`
        Typed JSON payload schemas emitted by this CLI group.
"""

from __future__ import annotations

from pathlib import Path

import typer

from cadrumo_client.contracts.contracts import RefusalCode, RefusalError

from ...application.modelo.operator_inputs import ModeloReviewPackageBuildOperatorInput
from ...application.modelo.review_package import (
    ReviewPackageIntegrityError,
    verify_review_package,
)
from ...application.modelo.review_package_operation import (
    ModeloReviewPackageBuildPublicResultV1,
    ModeloReviewPackageBuildRequest,
)
from ...core.i18n.render import tr
from .common import emit_envelope
from .modelo_cli_support import (
    parse_revision_selector,
    resolve_actor_option,
)
from .modelo_review_package_rendering import (
    review_package_build_result_lines,
    review_package_build_result_payload,
    review_package_verify_result,
)
from .operation_modelo_review_package import run_modelo_review_package_build
from .operation_modelo_verification import select_modelo_work_revision_for_cli
from .state_projection_support import authority_operation


def review_package_build(
    ctx: typer.Context,
    **input_values: object,
) -> None:
    """Assemble a shareable review package for the resolved revision."""
    operator_input = ModeloReviewPackageBuildOperatorInput.model_validate(input_values)
    if (
        operator_input.output is None
        or not str(operator_input.output).strip()
        or str(operator_input.output).strip() == "."
    ):
        raise typer.BadParameter(
            tr(
                "cli.app.modelo.review_package.errors.output_required",
            )
        )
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
    completed = run_modelo_review_package_build(
        client,
        ModeloReviewPackageBuildRequest(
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
    if not isinstance(result, ModeloReviewPackageBuildPublicResultV1):
        raise RefusalError(RefusalCode.INVALID_FRAME)
    build_result = result.to_result()
    emit_envelope(
        ctx,
        command="modelo.review_package.build",
        result=review_package_build_result_payload(build_result),
        lines=review_package_build_result_lines(build_result, export_bucket_event_id=result.export_bucket_event_id),
    )


review_package_build.__dict__["__input_model__"] = ModeloReviewPackageBuildOperatorInput


def review_package_verify(ctx: typer.Context, package: Path) -> None:
    """Verify a review package's checksum manifest and render its descriptor."""
    from .modelo_cli_support import bad_parameter_from_error

    try:
        verification = verify_review_package(package, operation=authority_operation(ctx))
    except FileNotFoundError as exc:
        raise typer.BadParameter(
            tr(
                "cli.app.modelo.review_package.errors.package_not_found",
                package_path=str(package),
            )
        ) from exc
    except ReviewPackageIntegrityError as exc:
        raise bad_parameter_from_error(exc) from exc
    result, lines = review_package_verify_result(package, verification)
    emit_envelope(ctx, command="modelo.review_package.verify", result=result, lines=lines)
