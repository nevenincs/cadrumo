"""Presentation of registered modelo projection and comparison results."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError

from ...application.modelo.projection_compare import ModeloCompareNeedTwoYearsError
from ...application.modelo.projection_operation import (
    CompareDeltaRowProjection,
    ModeloCompareOperationProjection,
    ModeloCompareOperationRequest,
    ModeloProjectOperationProjection,
    ModeloProjectOperationRequest,
    ProjectionOverride,
    ProjectRegistryEditionProjection,
)
from ...core.i18n.render import tr
from ...core.output_rendering import jsonable_output_payload
from .common import active_bucket_id_or_refuse, emit_envelope
from .modelo_cli_support import (
    bad_parameter_from_localized_context,
    parse_binding_override,
    parse_casilla_override,
)
from .modelo_query_results import (
    CasillaObservationPayload,
    CompareSectionPayload,
    DeltaRowPayload,
    M100ProjectionPayload,
    M130AccumulatedPayload,
    ModeloCompareResult,
    ModeloProjectResult,
    ProjectRegistryEditionPayload,
    UnresolvedBindingPayload,
    UnresolvedCasillaPayload,
    unresolved_findings_lines,
)
from .operation_modelo_projection import run_modelo_compare, run_modelo_project

_PROJECT_RECOVERY_LOCALE_KEYS = {
    "ERROR_MODELO_PROJECT_NO_M130_UNITS": "cli.app.modelo.project.no_m130_units",
    "ERROR_MODELO_PROJECT_NO_M130_REVISIONS": "cli.app.modelo.project.no_m130_revisions",
}
_COMPARE_RECOVERY_LOCALE_KEYS = {
    "ERROR_MODELO_COMPARE_NO_WORK_UNITS": "cli.app.modelo.compare.recover_no_work_units",
    "ERROR_MODELO_COMPARE_NO_REVISIONS": "cli.app.modelo.compare.recover_no_revisions",
    "ERROR_MODELO_COMPARE_NO_USABLE_REVISIONS": "cli.app.modelo.compare.recover_no_usable_revisions",
}


def _recovery_code(exc: CliRefusedBoundaryError) -> str | None:
    """Use only the registered settled failure code, never private worker text."""
    context = exc.context or {}
    code = context.get("reason")
    return code if context.get("terminal_condition") == "failed" and isinstance(code, str) else None


def _delta_row_payload(row: CompareDeltaRowProjection) -> DeltaRowPayload:
    """Convert one :class:`ModeloCompareDeltaRow` into :class:`DeltaRowPayload`.

    The adapter preserves :class:`CasillaId` identity and registry provenance so
    the :class:`ModeloCompareResult` envelope mirrors :func:`compare_modelo_years`.
    """
    return DeltaRowPayload(
        casilla_id=row.casilla_id,
        label=row.label,
        section=row.section,
        year_a_value=decimal_wire(Decimal(row.year_a_value)),
        year_b_value=decimal_wire(Decimal(row.year_b_value)),
        delta=decimal_wire(Decimal(row.delta)),
        pct_change=decimal_wire(Decimal(row.pct_change)) if row.pct_change is not None else None,
        formula_id=row.formula_id,
        legal_refs=tuple(row.legal_refs),
        source_refs=tuple(row.source_refs),
    )


def decimal_wire(value: Decimal) -> str:
    """Render a Decimal through the CLI's canonical JSON normalization authority."""
    rendered = jsonable_output_payload(value)
    if not isinstance(rendered, str):
        raise TypeError(f"CLI Decimal normalization returned {type(rendered).__name__}, not str")
    return rendered


def _edition_payload(edition: ProjectRegistryEditionProjection) -> ProjectRegistryEditionPayload:
    """Carry one registry edition of the projection onto the CLI contract."""
    return ProjectRegistryEditionPayload(
        revision_id=edition.revision_id,
        authored_filing_year=edition.authored_filing_year,
        direction=edition.direction,
    )


def _project_result_payload(service_result: ModeloProjectOperationProjection) -> ModeloProjectResult:
    """Map the settled annual projection onto the CLI result contract, keeping each box's provenance."""
    return ModeloProjectResult(
        year=service_result.year,
        mapping_edition=_edition_payload(service_result.mapping_edition),
        annual_edition=_edition_payload(service_result.annual_edition),
        ccaa=service_result.ccaa,
        quarters_filed=service_result.quarters_filed,
        quarters_available=list(service_result.quarters_available),
        is_extrapolated=service_result.is_extrapolated,
        m130_accumulated=M130AccumulatedPayload(
            ingresos=decimal_wire(Decimal(service_result.m130_accumulated.ingresos)),
            gastos=decimal_wire(Decimal(service_result.m130_accumulated.gastos)),
            rendimiento_neto=decimal_wire(Decimal(service_result.m130_accumulated.rendimiento_neto)),
            pagos_fraccionados=decimal_wire(Decimal(service_result.m130_accumulated.pagos_fraccionados)),
        ),
        casilla_observations=[
            CasillaObservationPayload(
                casilla_id=entry.casilla_id,
                value=decimal_wire(Decimal(entry.value)),
                formula_id=entry.formula_id,
                legal_refs=tuple(entry.legal_refs),
                source_refs=tuple(entry.source_refs),
            )
            for entry in service_result.casilla_observations
        ],
        m100_projection=M100ProjectionPayload(
            base_liquidable_general=decimal_wire(Decimal(service_result.m100_projection.base_liquidable_general)),
            pagos_fraccionados=decimal_wire(Decimal(service_result.m100_projection.pagos_fraccionados)),
            cuota_integra_estatal=decimal_wire(Decimal(service_result.m100_projection.cuota_integra_estatal)),
            cuota_integra_autonomica=decimal_wire(Decimal(service_result.m100_projection.cuota_integra_autonomica)),
            cuota_liquida_estatal=decimal_wire(Decimal(service_result.m100_projection.cuota_liquida_estatal)),
            cuota_liquida_autonomica=decimal_wire(Decimal(service_result.m100_projection.cuota_liquida_autonomica)),
            cuota_resultante=decimal_wire(Decimal(service_result.m100_projection.cuota_resultante)),
        ),
        unresolved_bindings=[
            UnresolvedBindingPayload.from_projection(row) for row in service_result.unresolved_bindings
        ],
        unresolved_casillas=[
            UnresolvedCasillaPayload.from_projection(row) for row in service_result.unresolved_casillas
        ],
        words_language=service_result.words_language,
    )


__all__ = ["modelo_compare", "modelo_project"]


def _project_lines(service_result: ModeloProjectOperationProjection) -> list[str]:
    """Render the tab-separated text lines of an annual projection."""
    extrapolation_note = (
        f" (extrapolated from {service_result.quarters_filed}Q)" if service_result.is_extrapolated else ""
    )
    return [
        "operation\tmodelo.project",
        f"year\t{service_result.year}",
        f"mapping_edition\t{service_result.mapping_edition.revision_id}\t{service_result.mapping_edition.direction}",
        f"annual_edition\t{service_result.annual_edition.revision_id}\t{service_result.annual_edition.direction}",
        f"ccaa\t{service_result.ccaa}",
        f"quarters_filed\t{service_result.quarters_filed}/4{extrapolation_note}",
        f"m130_ingresos\t{service_result.m130_accumulated.ingresos}",
        f"m130_gastos\t{service_result.m130_accumulated.gastos}",
        f"m130_rendimiento_neto\t{service_result.m130_accumulated.rendimiento_neto}",
        f"m130_pagos_fraccionados\t{service_result.m130_accumulated.pagos_fraccionados}",
        "---",
        f"m100_base_liquidable_general\t{service_result.m100_projection.base_liquidable_general}",
        f"m100_cuota_integra_estatal\t{service_result.m100_projection.cuota_integra_estatal}",
        f"m100_cuota_integra_autonomica\t{service_result.m100_projection.cuota_integra_autonomica}",
        f"m100_cuota_liquida_estatal\t{service_result.m100_projection.cuota_liquida_estatal}",
        f"m100_cuota_liquida_autonomica\t{service_result.m100_projection.cuota_liquida_autonomica}",
        f"m100_cuota_resultante\t{service_result.m100_projection.cuota_resultante}",
        *unresolved_findings_lines(service_result.unresolved_bindings, service_result.unresolved_casillas),
    ]


def modelo_project(
    ctx: typer.Context, year: int, ccaa: str, casilla: list[str] | None = None, binding: list[str] | None = None
) -> None:
    """Emit :class:`ModeloProjectResult` from active-profile M130 filings.

    The application service returns typed projection observations; this CLI
    command maps each one to :class:`CasillaObservationPayload` so
    ``formula_id``, ``legal_refs``, and ``source_refs`` remain attached
    before :func:`emit_envelope` renders JSON or table output.
    """
    profile_id = UUID(active_bucket_id_or_refuse())
    casilla_pairs, binding_pairs = _projection_override_pairs(casilla, binding)
    try:
        service_result = run_modelo_project(
            ctx,
            ModeloProjectOperationRequest(
                profile_id=profile_id,
                year=year,
                ccaa=ccaa,
                casilla_overrides=tuple(
                    ProjectionOverride(key=key, value=value) for key, value in casilla_pairs.items()
                ),
                binding_overrides=tuple(
                    ProjectionOverride(key=key, value=value) for key, value in binding_pairs.items()
                ),
            ),
        )
    except CliRefusedBoundaryError as exc:
        key = _PROJECT_RECOVERY_LOCALE_KEYS.get(_recovery_code(exc) or "")
        if key is None:
            raise
        context = dict(exc.context or {})
        context["year"] = year
        raise CliRefusedBoundaryError(tr(key, year=year), context=context) from exc
    project_result = _project_result_payload(service_result)
    lines = _project_lines(service_result)
    emit_envelope(ctx, command="modelo.project", result=project_result, lines=lines)


def _compare_result_payload(service_result: ModeloCompareOperationProjection) -> ModeloCompareResult:
    """Project typed backend rows and sections into the CLI result contract."""
    typed_delta_rows = [_delta_row_payload(row) for row in service_result.delta_rows]
    typed_sections = [
        CompareSectionPayload(section=section.section, rows=[_delta_row_payload(row) for row in section.rows])
        for section in service_result.sections
    ]
    return ModeloCompareResult(
        modelo=service_result.modelo,
        year_a=service_result.year_a,
        year_b=service_result.year_b,
        year_a_revision_id=service_result.year_a_revision_id,
        year_b_revision_id=service_result.year_b_revision_id,
        year_a_is_draft=service_result.year_a_is_draft,
        year_b_is_draft=service_result.year_b_is_draft,
        sections=typed_sections,
        delta_rows=typed_delta_rows,
    )


def _compare_lines(service_result: ModeloCompareOperationProjection) -> list[str]:
    """Render the comparison table while retaining the existing zero-row omission."""
    draft_note_a = " (BORRADOR)" if service_result.year_a_is_draft else ""
    draft_note_b = " (BORRADOR)" if service_result.year_b_is_draft else ""
    lines = [
        "operation\tmodelo.compare",
        f"modelo\t{service_result.modelo}",
        f"year_a\t{service_result.year_a}{draft_note_a}",
        f"year_b\t{service_result.year_b}{draft_note_b}",
        "---",
        "casilla_id\tlabel\tsection\tyear_a\tyear_b\tdelta\tpct_change",
    ]
    for row in service_result.delta_rows:
        if (
            Decimal(row.delta) == Decimal("0")
            and Decimal(row.year_a_value) == Decimal("0")
            and Decimal(row.year_b_value) == Decimal("0")
        ):
            continue
        pct = row.pct_change if row.pct_change is not None else "n/a"
        lines.append(
            f"{row.casilla_id}\t{row.label}\t{row.section}\t{row.year_a_value}\t{row.year_b_value}\t{row.delta}\t{pct}"
        )
    return lines


def modelo_compare(ctx: typer.Context, modelo: str, year: list[int] | None = None) -> None:
    """Emit :class:`ModeloCompareResult` with grounded delta rows.

    Each service row arrives as :class:`ModeloCompareDeltaRow`; the CLI
    schema preserves ``formula_id``, ``legal_refs``, and ``source_refs`` for
    every compared :class:`CasillaId`.
    """
    years = tuple(year or ())
    if len(years) != 2:
        raise bad_parameter_from_localized_context(
            ModeloCompareNeedTwoYearsError(translated_message="cli.app.modelo.compare.need_two_years")
        )
    try:
        service_result = run_modelo_compare(
            ctx,
            ModeloCompareOperationRequest(
                profile_id=UUID(active_bucket_id_or_refuse()),
                modelo=modelo,
                years=years,
            ),
        )
    except CliRefusedBoundaryError as exc:
        key = _COMPARE_RECOVERY_LOCALE_KEYS.get(_recovery_code(exc) or "")
        if key is None:
            raise
        context = dict(exc.context or {})
        context["modelo"] = modelo
        context["year_a"], context["year_b"] = sorted(years)
        raise CliRefusedBoundaryError(
            tr(key, modelo=modelo, year_a=context["year_a"], year_b=context["year_b"]), context=context
        ) from exc
    compare_result = _compare_result_payload(service_result)
    lines = _compare_lines(service_result)
    emit_envelope(ctx, command="modelo.compare", result=compare_result, lines=lines)


def _projection_override_pairs(
    casilla: list[str] | None, binding: list[str] | None
) -> tuple[dict[str, str], dict[str, str]]:
    """Parse casilla overrides before binding overrides with their established parsers."""
    casilla_pairs = dict(parse_casilla_override(spec) for spec in casilla or ())
    binding_pairs = dict(parse_binding_override(spec) for spec in binding or ())
    return casilla_pairs, binding_pairs
