"""The earlier quarters of an ejercicio that are not filed, read from their own latest calculation.

An instalment declaration is worked out from the ones before it in the same
year. While an earlier one is not filed, the later one is calculated from the
earlier one's latest calculation and says so. Where the earlier one has no
calculation either, the later one is refused before the ledger is read, since
nothing the ledger holds could supply the figure.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from functools import cache
from typing import TYPE_CHECKING

from ...core.casilla_id import CasillaId
from ...core.period import Period
from ...domain.calculations.registry.binding_targets import bound_casilla_binding_ids
from ...domain.calculations.registry.bindings import RegistryModeloObservation
from ...domain.calculations.registry.errors import RegistryValidationError
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.schema_input_kind import InputKind
from ...domain.modelos.calculation_revision import CalculationRevisionCatalogue
from ...domain.modelos.work_unit import WorkUnit, WorkUnitCatalogue
from ..calculations.binding_prefill import (
    LocalCalculationReader,
    LocalPeriodCalculation,
    own_ejercicio_quarter_requirements,
    unfiled_quarter_calculations,
)
from ..calculations.revision_carry_gate import revision_carry_outcome
from .calculation_input_refusal_doors import missing_input_listing_verdict
from .reconciliation_sources import unfiled_calculation

if TYPE_CHECKING:
    from ...domain.calculations.registry.relations import RegistryFoldRequirement
    from ...domain.calculations.registry.schema import RegistrySnapshot
    from .calculation_action_ports import CalculationActionPorts


def local_calculation_reader(bucket_id: str, *, ports: CalculationActionPorts) -> LocalCalculationReader:
    """Read an unfiled period's latest calculation from the calculation's own stores.

    The catalogues are read once, and only when a period that is not filed is
    asked for. A calculation made under an edition the law no longer selects
    for its period, or one that leaves a box the carry needs without a value,
    is not one the carry can use.
    """

    @cache
    def catalogues() -> tuple[WorkUnitCatalogue, CalculationRevisionCatalogue]:
        return ports.work_unit_repository.load(), ports.calculation_repository.load(operation=ports.operation)

    def read(requirement: RegistryFoldRequirement) -> LocalPeriodCalculation | None:
        work_catalogue, calculation_catalogue = catalogues()
        period = Period.from_year_and_code(requirement.filing_year, requirement.periods[0])
        revision = unfiled_calculation(
            requirement.source_modelo,
            period,
            bucket_id=bucket_id,
            work_catalogue=work_catalogue,
            calculation_catalogue=calculation_catalogue,
        )
        if (
            revision is None
            or revision_carry_outcome(revision.registry_snapshot_ref, operation=ports.operation).refused
        ):
            return None
        observation = RegistryModeloObservation(
            modelo=requirement.source_modelo,
            filing_year=requirement.filing_year,
            period=requirement.periods[0],
            observations=revision.observations,
        )
        required = (
            requirement.source_casilla_ids
            if requirement.required_source_casilla_ids is None
            else requirement.required_source_casilla_ids
        )
        if not set(required) <= set(observation.casilla_values):
            return None
        return LocalPeriodCalculation(
            calculation_revision_id=revision.calculation_revision_id,
            observation=observation,
            registry_snapshot_ref=revision.registry_snapshot_ref,
        )

    return read


def periods_read_from_own_calculation(
    work_unit: WorkUnit, snapshot: RegistrySnapshot, *, ports: CalculationActionPorts
) -> frozenset[tuple[str, Period]]:
    """The unfiled earlier periods whose own calculation supplies this declaration's instalment carries.

    ``snapshot`` is the :class:`RegistrySnapshot` of the declaration being calculated.
    """
    found = unfiled_quarter_calculations(
        own_ejercicio_quarter_requirements(snapshot),
        repository=ports.observation_repository,
        read_local_calculation=local_calculation_reader(work_unit.bucket_id, ports=ports),
    )
    return frozenset((modelo, Period.from_year_and_code(year, code)) for modelo, year, code in found)


def unanswered_quarter_carry(
    work_unit: WorkUnit,
    snapshot: RegistrySnapshot,
    *,
    answered_binding_ids: frozenset[BindingId],
    casilla_inputs: Mapping[CasillaId, Decimal],
) -> RegistryValidationError | None:
    """The refusal the engine raises for a box that prints only an instalment carry, if no source answers it.

    Only a box bound to the carry alone is named, because nothing but the
    earlier quarters or the filer can fill it, so the refusal does not depend
    on any other source. Whether the earlier quarters answer it is the caller's
    question. ``snapshot`` is the :class:`RegistrySnapshot` of the declaration
    being calculated; ``work_unit`` is its work, whose bindings the refusal lists.
    """
    carries = {
        binding_id
        for requirement in own_ejercicio_quarter_requirements(snapshot, answered_binding_ids=answered_binding_ids)
        for binding_id in requirement.binding_ids
    } - answered_binding_ids
    if not carries:
        return None
    for casilla in snapshot.revision.casillas:
        if casilla.input_kind != InputKind.BOUND or casilla.id in casilla_inputs:
            continue
        binding_ids = bound_casilla_binding_ids(casilla)
        if len(binding_ids) == 1 and binding_ids[0] in carries:
            return RegistryValidationError(
                f"bound casilla {casilla.id!r} requires resolved value for one of {binding_ids!r}",
                translated_message="errors.calc.bound_casilla_binding_value_missing",
                context={"casilla_id": casilla.id, "binding_id": binding_ids[0]},
                precondition_verdict=missing_input_listing_verdict(work_unit),
            )
    return None


__all__ = ["local_calculation_reader", "periods_read_from_own_calculation", "unanswered_quarter_carry"]
