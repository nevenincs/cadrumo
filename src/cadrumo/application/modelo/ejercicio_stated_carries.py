"""A figure the filer stated for an earlier return, served to every declaration of the ejercicio that reads it.

The quarters of one ejercicio read the same earlier return for some carries: each
Modelo 130 quarter reads the previous ejercicio's Modelo 100 net activity income
for casilla 13. Where the application holds no such return the filer states the
figure (``attest_prior_value``), and that statement is recorded on the operator
layer of the declaration it was made on. A statement is about the earlier
return, not about the quarter, so the figure the filer stated for that return on
one declaration of the ejercicio stands for it on the others too.

Before a declaration is calculated, each attestable carry it does not state
itself takes the figure stated for exactly the same earlier returns on another
declaration of the same modelo and ejercicio: the nearest earlier period's,
else the nearest later one's, a figure stated on a declaration itself before one
it took in turn. The calculation records it on the declaration's own operator
layer as its statement, naming the declaration it was stated on, so
verification, the form and the withdrawal read it as they read any statement,
and the filer can still change it on any one declaration. A figure taken this
way is taken again on every later calculation, so it follows the declaration it
was stated on; until then verification names the difference when that
declaration states another figure. A carry whose earlier return the application now
holds is never taken: the return decides it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from ...core.authority_grade import RegistryAuthorityGrade
from ...core.casilla_id import CasillaId
from ...domain.calculations.registry.binding_prior_value_rules import set_aside_binding_ids
from ...domain.calculations.registry.ids import BindingId
from ...domain.modelos.calculation_revision_operator_layer import ValueAttestation
from ...domain.modelos.work_unit import WorkUnit, WorkUnitState
from ..calculations.cross_period_clean_state import (
    attestable_carry_sources,
    declared_attestable_carry_requirements,
    upstream_return_held,
)
from ..calculations.cross_period_models import CrossPeriodDependencyRequirement
from .calculation_action_ports import CalculationActionPorts


@dataclass(frozen=True, slots=True)
class EjercicioStatedCarry:
    """A figure stated on another declaration of the ejercicio for the earlier returns a carry reads."""

    value: Decimal
    attestation: ValueAttestation


def _source_keys(requirements: tuple[CrossPeriodDependencyRequirement, ...]) -> frozenset[tuple[str, int, str]]:
    return frozenset((item.source_modelo, item.filing_year, item.period.registry_token) for item in requirements)


def _attestation_keys(attestation: ValueAttestation) -> frozenset[tuple[str, int, str]]:
    return frozenset(
        (source.source_modelo, source.source_filing_year, source.source_period) for source in attestation.sources
    )


def _siblings_nearest_first(work_unit: WorkUnit, units: Mapping[str, WorkUnit]) -> tuple[WorkUnit, ...]:
    """The other live declarations of the same modelo and ejercicio: earlier periods nearest first, then later ones."""
    siblings = [
        unit
        for unit in units.values()
        if unit.work_unit_id != work_unit.work_unit_id
        and unit.state is WorkUnitState.BORRADOR
        and unit.bucket_id == work_unit.bucket_id
        and unit.modelo == work_unit.modelo
        and unit.filing_year == work_unit.filing_year
        and unit.period != work_unit.period
        and unit.current_calculation_revision_id is not None
    ]
    start = work_unit.period.start_date
    earlier = sorted(
        (unit for unit in siblings if unit.period.start_date < start),
        key=lambda unit: (unit.period.start_date, unit.work_unit_id),
        reverse=True,
    )
    later = sorted(
        (unit for unit in siblings if unit.period.start_date >= start),
        key=lambda unit: (unit.period.start_date, unit.work_unit_id),
    )
    return (*earlier, *later)


def ejercicio_stated_carries(
    work_unit: WorkUnit,
    *,
    ports: CalculationActionPorts,
    stated_binding_ids: frozenset[BindingId],
) -> dict[BindingId, EjercicioStatedCarry]:
    """The figures another declaration of the ejercicio states for carries ``work_unit`` does not state itself.

    ``stated_binding_ids`` are the bindings the declaration's own operator layer
    already holds a value for, which are never replaced. Each figure taken names
    the declaration it was stated on, so verification can tell when that
    declaration now states another.
    """
    if not work_unit.period.has_date_span():
        return {}
    operation = ports.operation
    snapshot = operation.snapshot(
        str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    work_catalogue = ports.work_unit_repository.load()
    open_carries = {
        binding_id: _source_keys(requirements)
        for binding_id, requirements in attestable_carry_sources(
            snapshot,
            operation=operation,
            observation_repository=ports.observation_repository,
            filing_catalogue=ports.filing_repository.load(),
            work_catalogue=work_catalogue,
        ).items()
        if binding_id not in stated_binding_ids and requirements
    }
    if not open_carries:
        return {}
    siblings = _siblings_nearest_first(work_unit, work_catalogue.work_units)
    if not siblings:
        return {}
    revisions = ports.calculation_repository.load(operation=operation)
    layers = tuple(
        (sibling.work_unit_id, layer)
        for sibling in siblings
        if (head := sibling.current_calculation_revision_id) is not None
        and (revision := revisions.get(head)) is not None
        and (layer := revision.operator_layer) is not None
    )
    taken: dict[BindingId, EjercicioStatedCarry] = {}
    # A figure stated on a declaration itself is preferred to one that declaration took from another.
    for own_statements_only in (True, False):
        for sibling_id, layer in layers:
            for binding_id, sources in open_carries.items():
                attestation = layer.value_attestations.get(binding_id)
                value = layer.binding_overrides.get(binding_id)
                if binding_id in taken or attestation is None or value is None:
                    continue
                if own_statements_only and attestation.taken_from_work_unit_id is not None:
                    continue
                if _attestation_keys(attestation) == sources:
                    origin = attestation.taken_from_work_unit_id or sibling_id
                    taken[binding_id] = EjercicioStatedCarry(
                        value=Decimal(value),
                        attestation=attestation.model_copy(update={"taken_from_work_unit_id": origin}),
                    )
    return taken


def statements_over_held_returns(
    work_unit: WorkUnit,
    *,
    ports: CalculationActionPorts,
    stated_binding_ids: frozenset[BindingId],
    casilla_inputs: Mapping[CasillaId, Decimal],
) -> frozenset[BindingId]:
    """The carries holding a figure the filer stated whose earlier returns the application now holds.

    A figure is stated for an earlier return the application does not hold; once
    it holds every return the carry reads, observed or recorded as filed, those
    returns decide the carry. A work unit not yet filed is no return: the
    statement still decides until it is filed. The statement stays the filer's,
    recorded and withdrawable, and verification names it while it differs from the
    return; it no longer stands in for the return. A carry whose held return the
    declaration's own marks set aside is still decided by the statement.
    ``casilla_inputs`` are the run's casilla inputs, which carry those marks.
    """
    if not stated_binding_ids:
        return frozenset[BindingId]()
    operation = ports.operation
    snapshot = operation.snapshot(
        str(work_unit.modelo),
        filing_year=work_unit.filing_year,
        period=work_unit.period.registry_token,
        grade=RegistryAuthorityGrade.CALCULATION,
    )
    declared = {
        binding_id: requirements
        for binding_id, requirements in declared_attestable_carry_requirements(
            snapshot, support=operation.supported_filing_years()
        ).items()
        if binding_id in stated_binding_ids
    }
    if not declared:
        return frozenset[BindingId]()
    set_aside = set_aside_binding_ids(snapshot.revision, casilla_inputs)
    filing_catalogue = ports.filing_repository.load()
    return frozenset(
        binding_id
        for binding_id, requirements in declared.items()
        if binding_id not in set_aside
        and requirements
        and all(
            upstream_return_held(
                requirement, observation_repository=ports.observation_repository, filing_catalogue=filing_catalogue
            )
            for requirement in requirements
        )
    )


__all__ = ["EjercicioStatedCarry", "ejercicio_stated_carries", "statements_over_held_returns"]
