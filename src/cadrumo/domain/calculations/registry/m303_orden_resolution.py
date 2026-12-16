"""Snapshot resolution for the Modelo 303 annual Orden authority."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ....core.modelo import Modelo
from ...iva.regimen_simplificado_rows import M303RegimenSimplificadoScopeDecision
from ...period import period_end_date
from .errors import RegistryValidationError
from .form_codes import form_for_role
from .governed_fact_scope import GovernedFactSource
from .ids import SourceRefId
from .m303_orden_projection_models import (
    ActividadOrdenAnualRef,
    M303AnnualOrdenAuthority,
    M303AnnualOrdenProjection,
    M303AnnualOrdenSnapshot,
    M303RegimenSimplificadoSnapshot,
)
from .schema_base import RegistrySourceKind
from .schema_references import SourceReference

if TYPE_CHECKING:
    from .schema import RegistrySnapshot


def resolve_m303_regimen_simplificado_snapshot(
    *,
    registry_snapshot: RegistrySnapshot,
    scope_decision: M303RegimenSimplificadoScopeDecision,
    authority: GovernedFactSource,
) -> M303RegimenSimplificadoSnapshot:
    """Resolve the sole annual-Orden and record-design snapshot for an explicit scope input.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    if registry_snapshot.modelo.id != form_for_role("iva.periodic", authority=authority):
        raise RegistryValidationError("M303 regimen simplificado resolver requires a Modelo 303 registry snapshot")
    record_design = _unique_active_record_design(
        sources=registry_snapshot.sources,
        revision_source_refs=registry_snapshot.revision.source_refs,
        filing_year=registry_snapshot.filing_year,
        period=registry_snapshot.period,
        authority=authority,
    )
    projection = _select_m303_annual_orden_projection(registry_snapshot, authority=authority)
    return M303RegimenSimplificadoSnapshot(
        filing_year=registry_snapshot.filing_year,
        support=registry_snapshot.supported_filing_years,
        registry_revision_id=registry_snapshot.revision.id,
        scope_decision=scope_decision,
        orden=m303_annual_orden_snapshot_from_projection(projection),
        record_design=record_design,
    )


def m303_annual_orden_snapshot_from_projection(
    projection: M303AnnualOrdenProjection,
) -> M303AnnualOrdenSnapshot:
    """Materialize one exact annual-Orden projection without selecting a filing revision."""
    return M303AnnualOrdenSnapshot(
        ejercicio=projection.ejercicio,
        registry_revision_id=projection.registry_revision_id,
        source_ref=projection.source_ref,
        source_content_digest=projection.source_content_digest,
        activities=projection.activities,
        activity_refs=tuple(
            ActividadOrdenAnualRef(
                orden_id=activity.orden_id,
                ejercicio=projection.ejercicio,
                registry_revision_id=projection.registry_revision_id,
                source_ref=projection.source_ref,
                source_content_digest=projection.source_content_digest,
            )
            for activity in projection.activities
        ),
        agricultural_authority=projection.agricultural_authority,
        non_agricultural_ingresos_a_cuenta=projection.non_agricultural_ingresos_a_cuenta,
        seasonal_indexes=projection.seasonal_indexes,
        difficult_justification=projection.difficult_justification,
        lorca_reduction=projection.lorca_reduction,
    )


def _select_m303_annual_orden_projection(
    registry_snapshot: RegistrySnapshot, *, authority: GovernedFactSource
) -> M303AnnualOrdenProjection:
    """Select the internal projection consumed only by the canonical resolver."""
    if registry_snapshot.modelo.id != form_for_role("iva.periodic", authority=authority):
        raise RegistryValidationError("annual Orden projection selector requires a Modelo 303 registry snapshot")
    support = registry_snapshot.supported_filing_years
    source_year = (
        registry_snapshot.authored_filing_year or registry_snapshot.filing_year
        if support is None
        else support.projection_coordinate(registry_snapshot.filing_year)
    )
    if source_year is None:
        raise RegistryValidationError("annual Orden request is outside the registry support envelope")
    return registry_snapshot.supplementary_ordenes.get(
        Modelo("303"), M303AnnualOrdenAuthority.empty()
    ).require_projection(
        ejercicio=source_year,
        registry_revision_id=registry_snapshot.revision.id,
    )


def _unique_active_record_design(
    *,
    sources: Mapping[SourceRefId, SourceReference],
    revision_source_refs: Sequence[SourceRefId],
    filing_year: int,
    period: str,
    authority: GovernedFactSource,
) -> SourceReference:
    filing_date = period_end_date(filing_year, period, authority=authority)
    candidates = tuple(
        source
        for source in sources.values()
        if source.kind is RegistrySourceKind.RECORD_DESIGN
        and source.id in revision_source_refs
        and source.record_design_epoch is not None
        and source.applies_from is not None
        and source.applies_from <= filing_date
        and (source.applies_to is None or source.applies_to >= filing_date)
    )
    if len(candidates) != 1:
        raise RegistryValidationError(
            f"modelo 303 revision must cite exactly one active record-design source, got {len(candidates)}",
        )
    return candidates[0]
