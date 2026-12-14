"""Behavior handlers for modelo readiness commands."""

from __future__ import annotations

import typer

from ...application.modelo.export_contracts import ModeloExportReadinessRefusal, modelo_export_readiness_refusal
from ...application.modelo.query_read_contracts import ModeloReadinessOperationRequest
from ...application.operations.public_period import PublicPeriod
from ...application.state_projection_models import ProjectionModeloReadiness
from ...core.external_constants import OutputLanguage
from ...core.i18n.render import output_language, tr
from ...core.identity.digest import ContentDigest
from ...core.json_contract import Notice, NoticeSeverity, ResolvedPreconditionAction
from ...core.period import Period
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.ids import RevisionId
from .action_rendering import resolved_precondition_action_json_cell
from .common import active_bucket_id_or_refuse, emit_envelope, resolve_cli_precondition_action
from .decimal_parsing import optional_decimal_text
from .modelo_behavior_support import resolve_year_period
from .modelo_query_results import (
    LedgerIssuePayload,
    ModeloReadinessMissingBindingPayload,
    ModeloReadinessMissingRequirementPayload,
    ModeloReadinessResult,
)
from .operation_modelo_query_read import read_modelo_readiness, to_modelo_readiness_report
from .state_projection_support import authority_operation


def modelo_readiness(
    ctx: typer.Context,
    modelo: str,
    filing_year: int,
    revision_id: str | None = None,
    period: str | None = None,
) -> None:
    """Report active-profile readiness for one modelo target.

    ``--revision-id`` is an explicit override for exact replay. When it is
    omitted the revision is resolved law-determined from the natural key, which
    is the only direction ``aeat-registry-authority-flow`` permits: a supplied
    id may be asserted equal to the resolution, never injected as the selector.

    Exits with code ``2`` when the target is not ready, so an operator driving
    the CLI from a script discovers the gap through the shell status and not
    only by reading the payload.
    """
    operation = authority_operation(ctx)
    resolved_period = _resolve_readiness_period(
        modelo=modelo, filing_year=filing_year, period=period, operation=operation
    )
    from uuid import UUID

    language = OutputLanguage(output_language())
    projection = read_modelo_readiness(
        ctx,
        ModeloReadinessOperationRequest(
            profile_id=UUID(active_bucket_id_or_refuse()),
            modelo=modelo,
            filing_year=filing_year,
            period=PublicPeriod.from_period(resolved_period) if resolved_period is not None else None,
            revision_id=revision_id,
            language=language,
        ),
        expected_authority_generation=operation.generation.logical_generation,
    )
    report = to_modelo_readiness_report(projection)
    export_refusal = modelo_export_readiness_refusal(
        modelo=report.modelo,
        filing_year=report.filing_year,
        period=report.period,
        registry_ready=report.registry_ready,
        operation=operation,
        language=language,
    )
    revision_id = report.revision_id
    readiness_result = modelo_readiness_commands_readiness_result(
        report,
        authority_generation=projection.authority_generation,
        modelo=modelo,
        revision_id=revision_id,
        filing_year=filing_year,
    )
    profile_action = _profile_refusal_action(report)
    emit_envelope(
        ctx,
        command="modelo.readiness",
        result=readiness_result,
        lines=[
            f"authority_generation\t{projection.authority_generation}",
            *_readiness_lines(
                report,
                modelo=modelo,
                revision_id=revision_id,
                filing_year=filing_year,
                period=period,
                profile_action=profile_action,
                export_refusal=export_refusal,
            ),
        ],
        notices=_readiness_notices(report, profile_action=profile_action, export_refusal=export_refusal),
    )
    if not report.ready:
        raise typer.Exit(code=2)


def _resolve_readiness_period(
    *, modelo: str, filing_year: int, period: str | None, operation: PinnedAuthorityOperation
) -> Period | None:
    if period is None:
        return None
    return resolve_year_period(filing_year, period, modelo=modelo, operation=operation)


def modelo_readiness_commands_readiness_result(
    report: ProjectionModeloReadiness,
    *,
    authority_generation: ContentDigest,
    modelo: str,
    revision_id: RevisionId,
    filing_year: int,
) -> ModeloReadinessResult:
    """Build the modelo readiness result for the report, authority generation and revision."""
    return ModeloReadinessResult(
        authority_generation=authority_generation,
        profile_id=str(report.profile_id),
        modelo=modelo,
        revision_id=revision_id,
        filing_year=filing_year,
        period=report.period,
        ready=report.ready,
        profile_ready=report.profile_ready,
        profile_refusal=report.profile_refusal,
        registry_ready=report.registry_ready,
        registry_refusal=report.registry_refusal,
        binding_ready=report.binding_ready,
        missing=[
            ModeloReadinessMissingRequirementPayload(
                section_key=req.section_key,
                field_key=req.field_key,
                selector=req.selector,
                label=req.label,
                legal_refs=list(req.legal_refs),
                modelos=list(req.modelos),
            )
            for req in report.missing
        ],
        missing_bindings=[
            ModeloReadinessMissingBindingPayload(
                binding_id=req.binding_id,
                source=req.source,
                input_channel=req.input_channel,
            )
            for req in report.missing_bindings
        ],
        ledger_preflight_required=report.ledger_preflight_required,
        ledger_ready=report.ledger_ready,
        ledger_period=report.ledger_period,
        ledger_checked_transaction_count=report.ledger_checked_transaction_count,
        ledger_issues=[
            LedgerIssuePayload(
                transaction_id=issue.transaction_id,
                reason=issue.reason.value,
                detail=issue.detail,
                missing_facts=list(issue.missing_facts),
                derived_modification_base=optional_decimal_text(issue.derived_modification_base),
                derived_modification_cuota=optional_decimal_text(issue.derived_modification_cuota),
                derived_modification_recargo=optional_decimal_text(issue.derived_modification_recargo),
            )
            for issue in report.ledger_issues
        ],
    )


def _readiness_lines(
    report: ProjectionModeloReadiness,
    *,
    modelo: str,
    revision_id: RevisionId,
    filing_year: int,
    period: str | None,
    profile_action: ResolvedPreconditionAction | None,
    export_refusal: ModeloExportReadinessRefusal | None,
) -> list[str]:
    lines = [
        f"profile_id\t{report.profile_id}",
        f"modelo\t{modelo}",
        f"revision_id\t{revision_id}",
        f"filing_year\t{filing_year}",
        f"period\t{period or ''}",
        "readiness_scope\tprofile_and_source_preflight_not_manual_casilla_completeness",
        f"ready\t{report.ready}",
        f"profile_ready\t{report.profile_ready}",
        f"profile_refusal\t{report.profile_refusal}",
        *(
            ()
            if profile_action is None
            else (f"profile_refusal_action\t{resolved_precondition_action_json_cell(profile_action)}",)
        ),
        f"registry_ready\t{report.registry_ready}",
        f"registry_refusal\t{report.registry_refusal}",
        f"binding_ready\t{report.binding_ready}",
        f"source_binding_ready\t{report.binding_ready}",
        f"missing\t{len(report.missing)}",
        f"missing_bindings\t{len(report.missing_bindings)}",
    ]
    lines.extend(_readiness_ledger_export_lines(report, export_refusal))
    lines.extend(_readiness_detail_lines(report))
    if _ledger_ready_but_bindings_missing(report):
        lines.append(f"readiness_note\t{tr('cli.app.modelo.readiness.sources_still_missing')}")
    return lines


def _readiness_ledger_export_lines(
    report: ProjectionModeloReadiness,
    export_refusal: ModeloExportReadinessRefusal | None,
) -> list[str]:
    return [
        f"ledger_preflight_required\t{report.ledger_preflight_required}",
        f"ledger_ready\t{report.ledger_ready if report.ledger_ready is not None else ''}",
        "ledger_ready_scope\ttransaction_preflight_only",
        f"ledger_period\t{report.ledger_period or ''}",
        f"ledger_checked\t{report.ledger_checked_transaction_count}",
        f"ledger_issues\t{len(report.ledger_issues)}",
        f"export_ready\t{export_refusal is None}",
        f"export_refusal\t{export_refusal.reason if export_refusal is not None else ''}",
    ]


def _readiness_detail_lines(report: ProjectionModeloReadiness) -> list[str]:
    lines: list[str] = []
    for requirement in report.missing:
        legal_refs = ", ".join(requirement.legal_refs) or "-"
        modelos = ", ".join(requirement.modelos) or "-"
        lines.append(
            f"{requirement.section_key}.{requirement.field_key}\t{requirement.selector}\t"
            f"{requirement.label}\t{legal_refs}\t{modelos}",
        )
    lines.extend(
        f"missing_binding\t{binding.binding_id}\t{binding.source}\t{binding.input_channel}"
        for binding in report.missing_bindings
    )
    lines.extend(
        f"ledger_issue\t{issue.transaction_id}\t{issue.reason.value}\t{issue.detail}" for issue in report.ledger_issues
    )
    return lines


def _profile_refusal_action(report: ProjectionModeloReadiness) -> ResolvedPreconditionAction | None:
    """Resolve the profile refusal's typed recovery verdict against the live catalogue."""
    verdict = report.profile_precondition_verdict
    return None if verdict is None else resolve_cli_precondition_action(verdict)


def _readiness_notices(
    report: ProjectionModeloReadiness,
    *,
    profile_action: ResolvedPreconditionAction | None,
    export_refusal: ModeloExportReadinessRefusal | None,
) -> tuple[Notice, ...]:
    notices: list[Notice] = []
    if profile_action is not None:
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="modelo.readiness.profile_refusal",
                message=report.profile_refusal,
                action=profile_action,
                context={"modelo": report.modelo},
            ),
        )
    if not report.per_operation_requirements_assessed:
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="modelo.readiness.per_operation_axis_not_assessed",
                message=(
                    f"No schema-required profile field is currently declared for Modelo {report.modelo}, so "
                    "profile_ready reflects only the export-identity and conditional checks, not a per-modelo "
                    "assessment. Do not read profile_ready as a complete check for this modelo."
                ),
                context={"modelo": report.modelo, "profile_ready": str(report.profile_ready)},
            ),
        )
    if _ledger_ready_but_bindings_missing(report):
        notices.append(
            Notice(
                severity=NoticeSeverity.INFO,
                code="modelo.readiness.ledger_preflight_scope",
                message=tr("cli.app.modelo.readiness.sources_still_missing"),
                context={
                    "ledger_ready": "true",
                    "binding_ready": "false",
                    "missing_bindings": str(len(report.missing_bindings)),
                },
            ),
        )
    if export_refusal is not None:
        failure = export_refusal.precondition_failure
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="modelo.readiness.export_unsupported",
                message=(
                    export_refusal.reason
                    if failure is None
                    else f"Modelo {report.modelo} cannot produce a local fichero-BOE export: {export_refusal.reason}."
                ),
                action=None if failure is None else resolve_cli_precondition_action(failure.verdict),
                context=export_refusal.context,
            ),
        )
    return tuple(notices)


def _ledger_ready_but_bindings_missing(report: ProjectionModeloReadiness) -> bool:
    return report.ledger_ready is True and not report.binding_ready and bool(report.missing_bindings)


__all__ = ["modelo_readiness"]
