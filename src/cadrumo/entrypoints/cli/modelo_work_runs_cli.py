"""Behavior for modelo workflow-run discovery and resume.

This CLI module renders authenticated terminal snapshots. The runtime owns
history capture, target resolution and resumability validation in its bound
profile worker. The CLI does not reopen the encrypted workflow repository.

Resume output combines the resumable
:class:`WorkflowResumeContext` with the selector
metadata carried by
:class:`WorkflowResumeTargetResolution`. No command in
this module contacts AEAT or mutates workflow, bucket, or modelo state.

See Also:
    :mod:`workflow`:
        Workflow application services own run persistence and resume validation.
    :mod:`modelo`:
        Public modelo facade used indirectly by workflow resume resolution for
        visible filing targets, exact work-unit targets, and revision selectors.
"""

from __future__ import annotations

from typing import NamedTuple

import typer

from cadrumo_client.commands.output import activate_subcommand_output_language
from cadrumo_client.commands.registered_operation_errors import submitted_operation_error
from cadrumo_client.contracts.contracts import RefusalCode

from ...application.workflow.errors import WorkflowError
from ...application.workflow.resume import (
    WorkflowResumeContext,
    WorkflowResumeTargetResolution,
)
from ...application.workflow.run_models import (
    SiteHealthAlert,
    WorkflowObligationFacts,
    WorkflowStage,
    WorkflowStepDetails,
)
from ...application.workflow.run_projection import WorkflowRunSnapshot
from ...application.workflow.run_read_operation import WorkflowRunListProjection
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import tr
from ...core.json_contract import ResolvedPreconditionAction
from .action_rendering import resolved_precondition_action_json_cell
from .common import emit_envelope, resolve_cli_precondition_action
from .modelo_aux_payloads import (
    WorkflowRunPayload,
    WorkflowRunSummaryPayload,
    WorkRunDetailsResult,
    WorkRunResult,
    WorkRunsResult,
)
from .modelo_behavior_support import resolve_optional_cli_period
from .modelo_cli_support import (
    bad_parameter_from_error,
    parse_revision_selector,
    validate_calculation_revision_id,
    validate_work_unit_id,
)
from .modelo_query_results import WorkResumeResult
from .operation_workflow_resume import read_workflow_resume_context
from .operation_workflow_runs import WorkflowRunsReadCompletion, read_workflow_run, read_workflow_runs
from .state_projection_support import authority_operation


def render_workflow_step_summary(summary_locale_key: str, details: WorkflowStepDetails | None) -> str:
    """Render an abstract workflow summary from its closed locale-neutral facts."""
    interpolation = {} if details is None else details.model_dump(mode="json", exclude_none=True)
    return tr(summary_locale_key, **interpolation)


class _WorkflowRunProjection(NamedTuple):
    """Localized step facts projected once for a workflow-run payload."""

    modelo: str | None
    period: str | None
    summary_stage: WorkflowStage | None
    summary_locale_key: str
    summary_details: WorkflowStepDetails | None
    site_health_alert: SiteHealthAlert | None
    action: ResolvedPreconditionAction | None


def workflow_run_projection(run: WorkflowRunSnapshot) -> _WorkflowRunProjection:
    """Resolve optional terminal-step and obligation facts for one run."""
    obligation = run.obligation
    terminal_verdict = run.to_terminal_verdict()
    return _WorkflowRunProjection(
        modelo=obligation.modelo if obligation is not None else None,
        period=str(obligation.period.to_period()) if obligation is not None else None,
        summary_stage=run.summary_stage,
        summary_locale_key=run.summary_locale_key,
        summary_details=run.to_terminal_details(),
        site_health_alert=run.to_terminal_site_health(),
        action=resolve_cli_precondition_action(terminal_verdict) if terminal_verdict is not None else None,
    )


def workflow_run_payload(run: WorkflowRunSnapshot) -> WorkflowRunPayload:
    """Project one persisted workflow run into localized CLI-only presentation fields."""
    projection = workflow_run_projection(run)
    return WorkflowRunPayload(
        run_id=run.run_id,
        modelo=projection.modelo,
        period=projection.period,
        final_stage=run.final_stage.value,
        aborted_reason=run.aborted_reason.value if run.aborted_reason is not None else None,
        started_at=run.started_at.isoformat(),
        obligation=run.obligation.to_obligation() if run.obligation is not None else None,
        summary_stage=projection.summary_stage,
        summary_locale_key=projection.summary_locale_key,
        summary_details=projection.summary_details,
        site_health_alert=projection.site_health_alert,
        summary=render_workflow_step_summary(projection.summary_locale_key, projection.summary_details),
        action=projection.action,
    )


def _workflow_run_summary_payload(run: WorkflowRunSnapshot) -> WorkflowRunSummaryPayload:
    """Project one persisted run into the compact listing contract."""
    payload = workflow_run_payload(run)
    return WorkflowRunSummaryPayload(
        run_id=payload.run_id,
        modelo=payload.modelo,
        period=payload.period,
        final_stage=payload.final_stage,
        aborted_reason=payload.aborted_reason,
        started_at=payload.started_at,
        summary=payload.summary,
        action=payload.action,
    )


def workflow_run_tab_line(run: WorkflowRunSummaryPayload) -> str:
    """Render one workflow-run payload as its tab-delimited CLI row."""
    return "\t".join(
        (
            run.run_id,
            run.modelo or "-",
            run.period or "-",
            run.final_stage,
            run.aborted_reason or "-",
            run.started_at,
            run.summary,
            resolved_precondition_action_json_cell(run.action),
        )
    )


def emit_work_resume(
    ctx: typer.Context, *, result: WorkflowResumeContext, resolution: WorkflowResumeTargetResolution
) -> None:
    """Emit the resume context and resolved selector metadata.

    Args:
        ctx: Typer context carrying output-mode configuration.
        result: :class:`WorkflowResumeContext`
            produced by the workflow application service.
        resolution: :class:`WorkflowResumeTargetResolution`
            produced by the resume-target resolver.
    """
    resume_result = WorkResumeResult(
        prior_workflow_run_id=result.resumed_from_run_id,
        resolved_source=resolution.source,
        work_unit_id=resolution.work_unit_id,
        short_work_unit_id=resolution.short_work_unit_id,
        calculation_revision_id=resolution.calculation_revision_id,
        short_calculation_revision_id=resolution.short_calculation_revision_id,
        modelo=result.modelo,
        period=result.period,
        aborted_reason=result.aborted_reason.value,
        obligation=result.obligation.model_dump(mode="json"),
    )
    lines = [
        "operation\tmodelo.work.resume",
        f"prior_workflow_run_id\t{result.resumed_from_run_id}",
        f"resolved_source\t{resolution.source}",
        f"modelo\t{result.modelo}",
        f"period\t{result.period!s}",
        f"filing_year\t{resolution.filing_year or ''}",
        f"registry_period\t{result.period.registry_token}",
        f"short_work_unit_id\t{resolution.short_work_unit_id or ''}",
        f"work_unit_id\t{resolution.work_unit_id or ''}",
        f"short_calculation_revision_id\t{resolution.short_calculation_revision_id or ''}",
        f"calculation_revision_id\t{resolution.calculation_revision_id or ''}",
        f"aborted_reason\t{result.aborted_reason.value}",
        f"opens_on\t{result.obligation.opens_on.isoformat()}",
        f"closes_on\t{result.obligation.closes_on.isoformat()}",
        f"obligation_status\t{result.obligation.status.value}",
    ]
    emit_envelope(ctx, command="modelo.work.resume", result=resume_result, lines=lines)


__all__ = ["work_resume", "work_run", "work_run_details", "work_runs"]


def work_run_details(
    ctx: typer.Context,
    run_id: str,
    output_language: OutputLanguage | None = None,
) -> None:
    """Show the typed terminal-step facts for one persisted workflow run."""
    activate_subcommand_output_language(ctx, output_language)
    try:
        completion = read_workflow_run(ctx, run_id=run_id)
    except WorkflowError as exc:
        raise bad_parameter_from_error(exc) from exc
    try:
        run = completion.run
        projection = workflow_run_projection(run)
        detail_facts = (
            projection.summary_details.model_dump(mode="json", exclude={"kind"}, exclude_none=True)
            if projection.summary_details is not None
            else None
        )
        result = WorkRunDetailsResult(
            run_id=run.run_id,
            summary_stage=projection.summary_stage,
            summary_locale_key=projection.summary_locale_key,
            summary_detail_kind=projection.summary_details.kind if projection.summary_details is not None else None,
            summary_detail_facts=detail_facts,
        )
        lines = [
            "operation\tmodelo.work.run_details",
            f"run_id\t{run.run_id}",
            f"summary_stage\t{projection.summary_stage.value if projection.summary_stage is not None else ''}",
            f"summary_locale_key\t{projection.summary_locale_key}",
        ]
        emit_envelope(ctx, command="modelo.work.run_details", result=result, lines=lines)
    except typer.Exit:
        raise
    except Exception:
        receipt = completion.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None


def _workflow_run_obligation_fields(
    obligation: WorkflowObligationFacts | None,
) -> tuple[str | None, str | None, str | None]:
    return (
        (obligation.opens_on.isoformat(), obligation.closes_on.isoformat(), obligation.status.value)
        if obligation is not None
        else (None, None, None)
    )


def _workflow_run_health_fields(
    health: SiteHealthAlert | None,
) -> tuple[str | None, str | None, str | None, int | None, int | None, int | None]:
    return (
        (
            health.stage.value,
            health.status.state.value,
            health.status.observed_at.isoformat(),
            health.status.http_status,
            health.status.retry_after_seconds,
            health.status.detected_marker_count,
        )
        if health is not None
        else (None, None, None, None, None, None)
    )


def work_run(
    ctx: typer.Context,
    run_id: str,
    output_language: OutputLanguage | None = None,
) -> None:
    """Show the authorized terminal snapshot of one persisted workflow run."""
    activate_subcommand_output_language(ctx, output_language)
    try:
        completion = read_workflow_run(ctx, run_id=run_id)
    except WorkflowError as exc:
        raise bad_parameter_from_error(exc) from exc
    try:
        payload = workflow_run_payload(completion.run)
        (
            obligation_opens_on,
            obligation_closes_on,
            obligation_status,
        ) = _workflow_run_obligation_fields(payload.obligation)
        (
            site_health_stage,
            site_health_state,
            site_health_observed_at,
            site_health_http_status,
            site_health_retry_after_seconds,
            site_health_detected_marker_count,
        ) = _workflow_run_health_fields(payload.site_health_alert)
        result = WorkRunResult(
            run_id=payload.run_id,
            modelo=payload.modelo,
            period=payload.period,
            final_stage=payload.final_stage,
            aborted_reason=payload.aborted_reason,
            started_at=payload.started_at,
            obligation_opens_on=obligation_opens_on,
            obligation_closes_on=obligation_closes_on,
            obligation_status=obligation_status,
            summary_stage=payload.summary_stage,
            summary_locale_key=payload.summary_locale_key,
            site_health_stage=site_health_stage,
            site_health_state=site_health_state,
            site_health_observed_at=site_health_observed_at,
            site_health_http_status=site_health_http_status,
            site_health_retry_after_seconds=site_health_retry_after_seconds,
            site_health_detected_marker_count=site_health_detected_marker_count,
            summary=payload.summary,
            action=payload.action,
        )
        lines = [
            "operation\tmodelo.work.run",
            "run_id\tmodelo\tperiod\tfinal_stage\taborted_reason\tstarted_at\tsummary\taction",
            workflow_run_tab_line(payload),
        ]
        emit_envelope(ctx, command="modelo.work.run", result=result, lines=lines)
    except typer.Exit:
        raise
    except Exception:
        receipt = completion.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None


def work_runs(
    ctx: typer.Context,
    limit: int | None = None,
    cursor: str | None = None,
    all_rows: bool = False,
    output_language: OutputLanguage | None = None,
) -> None:
    """List authenticated workflow terminal snapshots, newest recorded first, one page at a time."""
    from .page_options import page_more_line, read_cli_page

    activate_subcommand_output_language(ctx, output_language)
    completions: list[WorkflowRunsReadCompletion] = []

    def fetch(page_limit: int | None, page_cursor: str | None) -> WorkflowRunListProjection:
        completed = read_workflow_runs(ctx, limit=page_limit, cursor=page_cursor)
        completions.append(completed)
        return completed.projection

    runs, next_cursor = read_cli_page(fetch, limit=limit, cursor=cursor, all_rows=all_rows)
    completion = completions[-1]
    try:
        run_payloads = [_workflow_run_summary_payload(run) for run in runs]
        total = completion.projection.total
        result = WorkRunsResult(items=run_payloads, next_cursor=next_cursor, total=total)
        lines = [
            "operation\tmodelo.work.runs",
            f"total\t{total}",
            "run_id\tmodelo\tperiod\tfinal_stage\taborted_reason\tstarted_at\tsummary\taction",
        ]
        lines.extend(workflow_run_tab_line(run) for run in run_payloads)
        more = page_more_line(next_cursor)
        if more is not None:
            lines.append(more)
        emit_envelope(ctx, command="modelo.work.runs", result=result, lines=lines)
    except typer.Exit:
        raise
    except Exception:
        receipt = completion.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None


def work_resume(
    ctx: typer.Context,
    target: str | None = None,
    modelo: str | None = None,
    year: int | None = None,
    period: str | None = None,
    revision: str | None = None,
    select: str | None = None,
    work_unit_id: str | None = None,
    calculation_revision_id: str | None = None,
    bucket_id: str | None = None,
    output_language: OutputLanguage | None = None,
) -> None:
    """Surface workflow-resume preconditions and resumable context.

    The profile worker resolves natural and exact targets and validates the
    same captured record before releasing the authorized resume context.
    """
    activate_subcommand_output_language(ctx, output_language)
    try:
        typed_period = (
            None
            if period is None
            else resolve_optional_cli_period(
                year=year, period=period, modelo=modelo, operation=authority_operation(ctx)
            )
        )
        completion = read_workflow_resume_context(
            ctx,
            target=target,
            work_unit_id=validate_work_unit_id(work_unit_id) if work_unit_id is not None else None,
            calculation_revision_id=validate_calculation_revision_id(calculation_revision_id)
            if calculation_revision_id is not None
            else None,
            modelo=modelo,
            period=typed_period,
            revision_id=revision,
            bucket_id=bucket_id,
            selector=parse_revision_selector(select) if select is not None else None,
        )
    except WorkflowError as exc:
        raise bad_parameter_from_error(exc) from exc
    try:
        emit_work_resume(ctx, result=completion.context, resolution=completion.resolution)
    except typer.Exit:
        raise
    except Exception:
        receipt = completion.completion
        raise submitted_operation_error(
            receipt.operation_id,
            RefusalCode.UNAVAILABLE.value,
            terminal_condition=receipt.terminal_condition,
            effect=receipt.effect,
            refusal_code=receipt.refusal_code,
        ) from None
