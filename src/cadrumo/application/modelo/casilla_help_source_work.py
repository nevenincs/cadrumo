"""The declaration a box's outside figure is read from, named on its help card so the card opens that one.

A figure the formula reads from another return (a previous-filing binding, or a
relation folding earlier returns) is kept in that return. The help card names
the profile's declaration that holds it, so "open that declaration" opens that
very work unit rather than the list of declarations. A figure read from several
returns, or from one the profile has no single active declaration for, names
none: the card then opens the list, where the filer finds or creates it.
"""

from __future__ import annotations

from collections.abc import Mapping

from ...core.period import Period
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.work_unit import WorkUnitCatalogue
from ..calculations.cross_period_clean_state import cross_period_dependency_requirements
from .casilla_help import ModeloCasillaHelpCardV1, ModeloHelpOutsideFigureV1
from .work_address_errors import ModeloWorkSelectorError
from .work_selection import ModeloWorkSelectionMode, ModeloWorkSelectorRequest, select_modelo_work_resolution


def _earlier_returns(snapshot: RegistrySnapshot) -> dict[str, set[tuple[str, Period]]]:
    """Per binding, the earlier returns (modelo, period) the registry says it reads."""
    by_binding: dict[str, set[tuple[str, Period]]] = {}
    for requirement in cross_period_dependency_requirements(snapshot):
        for binding_id in requirement.origin_ids:
            by_binding.setdefault(binding_id, set()).add((requirement.source_modelo, requirement.period))
    return by_binding


def _active_work_unit_id(modelo: str, period: Period, *, catalogue: WorkUnitCatalogue, bucket_id: str) -> str | None:
    """The one active declaration of the profile for ``modelo`` and ``period``, or ``None``."""
    try:
        resolution = select_modelo_work_resolution(
            ModeloWorkSelectorRequest(
                bucket_id=bucket_id, modelo=ModeloCode(modelo), filing_year=period.filing_year, period=period
            ),
            catalogue=catalogue,
            bucket_id=bucket_id,
            mode=ModeloWorkSelectionMode.ACTIVE_NATURAL,
        )
    except ModeloWorkSelectorError:
        return None
    return None if resolution.work_unit is None else resolution.work_unit.work_unit_id


def _figure_binding_id(figure: ModeloHelpOutsideFigureV1, casilla_bindings: Mapping[str, str]) -> str | None:
    if figure.binding_id is not None:
        return figure.binding_id
    return None if figure.casilla_id is None else casilla_bindings.get(figure.casilla_id)


def with_source_declarations(
    card: ModeloCasillaHelpCardV1,
    *,
    snapshot: RegistrySnapshot,
    catalogue: WorkUnitCatalogue,
    bucket_id: str,
) -> ModeloCasillaHelpCardV1:
    """Name, on each outside figure read from exactly one earlier return, the profile's declaration of it.

    ``snapshot`` is the work's pinned :class:`RegistrySnapshot`.
    """
    if not card.outside_figures:
        return card
    earlier = _earlier_returns(snapshot)
    casilla_bindings = {
        casilla.id: str(casilla.binding) for casilla in snapshot.revision.casillas if casilla.binding is not None
    }
    figures: list[ModeloHelpOutsideFigureV1] = []
    for figure in card.outside_figures:
        binding_id = _figure_binding_id(figure, casilla_bindings)
        returns = (
            earlier.get(binding_id, set[tuple[str, Period]]()) if binding_id is not None else set[tuple[str, Period]]()
        )
        source = None
        if len(returns) == 1:
            ((modelo, period),) = returns
            source = _active_work_unit_id(modelo, period, catalogue=catalogue, bucket_id=bucket_id)
        figures.append(figure if source is None else figure.model_copy(update={"source_work_unit_id": source}))
    return card.model_copy(update={"outside_figures": tuple(figures)})


__all__ = ["with_source_declarations"]
