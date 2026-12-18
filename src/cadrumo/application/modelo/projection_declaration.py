"""The dated declaration of how the quarterly Modelo 130 figures reach the annual Modelo 100.

The registry declares which quarterly declaration feeds which annual return, the
edition of that return the mapping was authored against, and which box carries
each figure. Another filing year is answered by carrying the mapping across from
that edition, as long as its own annual return prints the same boxes; how the
mapping was carried travels with the result (:func:`projection_mapping_edition`).
The projection reads the declaration here, and the work form asks the same
:func:`modelo_projection_available` for its ``projectable`` capability, so the
operation and the capability can never disagree about a year.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId, validated_casilla_id
from ...core.period import Period
from ...domain.calculations.registry.errors import GovernedFactNotApplicableError, RegistryValidationError
from ...domain.calculations.registry.facts.resolution import MappingFactQuery, ResolvedMappingFact
from ...domain.calculations.registry.schema_base import DateAxis
from ...domain.calculations.registry.schema_references import TemporalProjectionDirection
from ...domain.calculations.registry.temporal import revision_temporal_resolution
from .registry_input_refusals import registry_integrity_verdict

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


@dataclass(frozen=True, slots=True)
class ProjectionDeclaration:
    """The modelos, period and boxes the dated cross-model projection fact declares."""

    source_modelo: str
    target_modelo: str
    target_period: str
    target_revision: str
    ingresos: CasillaId
    gastos: CasillaId
    rendimiento_neto: CasillaId
    resultado_final: CasillaId
    rendimiento_neto_projected: CasillaId
    base_liquidable_general: CasillaId
    cuota_integra_estatal: CasillaId
    cuota_integra_autonomica: CasillaId
    cuota_liquida_estatal: CasillaId
    cuota_liquida_autonomica: CasillaId
    cuota_resultante: CasillaId
    pagos_fraccionados: CasillaId

    @property
    def target_casillas(self) -> tuple[CasillaId, ...]:
        """Every annual-return box the mapping writes or reads."""
        return (
            self.rendimiento_neto_projected,
            self.base_liquidable_general,
            self.cuota_integra_estatal,
            self.cuota_integra_autonomica,
            self.cuota_liquida_estatal,
            self.cuota_liquida_autonomica,
            self.cuota_resultante,
            self.pagos_fraccionados,
        )


@dataclass(frozen=True, slots=True)
class ProjectionMappingEdition:
    """The annual-return edition the mapping was authored against, and how it reaches a filing year."""

    revision_id: str
    authored_filing_year: int
    direction: TemporalProjectionDirection


def registry_projection_declaration(year: int, *, operation: PinnedAuthorityOperation) -> ProjectionDeclaration:
    """Resolve the dated cross-model projection declaration from the registry."""
    resolved = operation.resolve_governed_fact(
        MappingFactQuery(
            fact_id="modelo-100-m130-projection-mapping",
            date_axis=DateAxis.FILING_PERIOD,
            effective_date=date(year, 12, 31),
        ),
    )
    if not isinstance(resolved, ResolvedMappingFact):
        raise TypeError("selected projection declaration must resolve as a mapping fact")
    return projection_declaration_from(resolved)


def projection_declaration_from(resolved: ResolvedMappingFact) -> ProjectionDeclaration:
    """Read the declared entries, refusing a mapping that omits one."""
    entries = {entry.key: str(entry.value) for entry in resolved.payload.entries}

    def declared(key: str) -> str:
        try:
            return entries[key]
        except KeyError as exc:
            raise RegistryValidationError(
                f"projection mapping is missing {key!r}",
                precondition_verdict=registry_integrity_verdict("projection_declaration"),
            ) from exc

    def box(key: str) -> CasillaId:
        return validated_casilla_id(declared(key), surface=f"projection mapping {key}")

    return ProjectionDeclaration(
        source_modelo=declared("source.modelo"),
        target_modelo=declared("target.modelo"),
        target_period=declared("period.default"),
        target_revision=declared("revision"),
        ingresos=box("source.casilla.ingresos"),
        gastos=box("source.casilla.gastos"),
        rendimiento_neto=box("source.casilla.rendimiento_neto"),
        resultado_final=box("source.casilla.resultado_final"),
        rendimiento_neto_projected=box("target.casilla.rendimiento_neto_projected"),
        base_liquidable_general=box("target.casilla.base_liquidable_general"),
        cuota_integra_estatal=box("target.casilla.cuota_integra_estatal"),
        cuota_integra_autonomica=box("target.casilla.cuota_integra_autonomica"),
        cuota_liquida_estatal=box("target.casilla.cuota_liquida_estatal"),
        cuota_liquida_autonomica=box("target.casilla.cuota_liquida_autonomica"),
        cuota_resultante=box("target.casilla.cuota_resultante"),
        pagos_fraccionados=box("target.casilla.pagos_fraccionados"),
    )


def projection_mapping_edition(
    declaration: ProjectionDeclaration, *, filing_year: int, operation: PinnedAuthorityOperation
) -> ProjectionMappingEdition:
    """State which edition ``declaration`` was authored against and how it was carried to ``filing_year``."""
    revisions = operation.modelo_directory(declaration.target_modelo).revisions
    authored = next((revision for revision in revisions if str(revision.id) == declaration.target_revision), None)
    if authored is None:
        raise RegistryValidationError(
            f"projection mapping names no published revision {declaration.target_revision!r}",
            precondition_verdict=registry_integrity_verdict("projection_declaration"),
        )
    resolution = revision_temporal_resolution(
        authored,
        filing_year=filing_year,
        period=declaration.target_period,
        support=operation.supported_filing_years(),
    )
    return ProjectionMappingEdition(
        revision_id=declaration.target_revision,
        authored_filing_year=resolution.authored_filing_year,
        direction=resolution.projection_direction,
    )


def _prints_the_mapped_boxes(
    declaration: ProjectionDeclaration, *, registry_revision_id: str, operation: PinnedAuthorityOperation
) -> bool:
    """Whether another edition of the annual return holds every mapped box under the same meaning.

    A box number alone proves nothing across editions, because a form may reuse
    it, so each box must also keep the semantic role it has in the edition the
    mapping was authored against.
    """
    authored = {
        casilla.id: casilla.semantic_role
        for casilla in operation.revision(declaration.target_modelo, declaration.target_revision).casillas
    }
    asked = {
        casilla.id: casilla.semantic_role
        for casilla in operation.revision(declaration.target_modelo, registry_revision_id).casillas
    }
    return all(
        box in asked and authored.get(box) is not None and asked[box] == authored[box]
        for box in declaration.target_casillas
    )


def modelo_projection_available(
    *,
    modelo: str,
    period: Period,
    filing_year: int,
    registry_revision_id: str,
    operation: PinnedAuthorityOperation,
) -> bool:
    """Whether the registry lets this declaration's revision ask for the annual projection.

    The cross-model projection declaration names the modelo, period and edition
    it was authored against. That edition's own declarations are projectable,
    and so are those of every other edition whose form holds the same boxes; a
    form on which a mapped box is missing or means something else is not. The
    answer follows the registry and never the modelo's number.
    """
    try:
        declaration = registry_projection_declaration(filing_year, operation=operation)
    except GovernedFactNotApplicableError:
        return False
    if declaration.target_modelo != modelo or declaration.target_period != period.registry_token:
        return False
    return declaration.target_revision == registry_revision_id or _prints_the_mapped_boxes(
        declaration, registry_revision_id=registry_revision_id, operation=operation
    )


__all__ = [
    "ProjectionDeclaration",
    "ProjectionMappingEdition",
    "modelo_projection_available",
    "projection_declaration_from",
    "projection_mapping_edition",
    "registry_projection_declaration",
]
