"""Previous-filing source-mesh adapter.

Core types:
:class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from ...core.aggregation import BindingSourceKind, CalculationSourceLineageRole
from ...core.casilla_id import CasillaId
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.binding_targets import sole_bound_casilla
from ...domain.calculations.registry.binding_terminal_origin import TerminalOriginClass
from ...domain.calculations.registry.ids import BindingId
from ...domain.calculations.registry.runtime_graph import expression_binding_refs
from ...domain.calculations.registry.schema import RegistrySnapshot
from ...domain.modelos.calculation_revision_sources import CalculationNoteFact, CalculationNoteSentence
from ..aggregation.source_mesh import (
    CalculationSourceContext,
    CalculationSourceDiagnostic,
    CalculationSourceProvenance,
    CalculationSourceResolution,
)
from ..aggregation.source_resolution_operations import storage_degradation_resolution
from ..modelo.printed_boxes import first_printed_dependent, printed_boxes
from ..persistence_errors import PersistenceDegradationError
from ..user_profile.profile_read_ports import ProfileReadPorts
from .cross_period_clean_state import declared_attestable_carry_requirements
from .iva_compensation_history_ports import (
    IvaCompensationHistoryPersistenceError,
    IvaCompensationHistoryRepositoryProtocol,
)
from .observations_repository import CalculationObservationRepositoryProtocol

if TYPE_CHECKING:
    from .binding_prefill import LocalCalculationReader, PrefilledBinding, UnsatisfiedBinding


def _prefill_source_ref(item: PrefilledBinding, unknown: str) -> str:
    """Render one prefilled carry's source coordinate, naming each unknown axis.

    A coordinate axis the prefill could not establish is carried as ``None``, so
    it is rendered as an explicit unknown token: a blank segment would read as a
    coordinate that was established and found empty.
    """
    periods = ",".join(item.source_periods)
    return (
        f"{item.source_modelo or unknown}:"
        f"{item.source_filing_year if item.source_filing_year is not None else unknown}:"
        f"{periods or unknown}:{item.binding_id}"
    )


def _unsatisfied_message(context: CalculationSourceContext, item: UnsatisfiedBinding) -> str:
    return (
        f"Modelo {context.modelo} declares previous-filing binding {item.binding_id!r}, "
        f"but no observation for modelo {item.source_modelo} {item.source_filing_year} "
        f"{'+'.join(item.source_periods) if item.source_periods else '(any period)'} "
        "is in the local store, so the carry contributes nothing. File or capture the "
        "prior filing, or enter the value by hand, before filing."
    )


def _not_applied_while_unknown(snapshot: RegistrySnapshot, casilla_id: CasillaId | None, binding_id: str) -> bool:
    """Whether the registry leaves the amount of ``casilla_id`` out, rather than open, while ``binding_id`` is unknown.

    The registry declares such an amount with ``unless_unresolved``: an amount the official text
    applies only when a fact of an earlier return holds, such as the Modelo 130 reduction of
    box 13 (RIRPF art. 110.3.c; Modelo 130 instructions, casilla 13).
    """
    formula = next((item for item in snapshot.revision.formulas if item.target_casilla_id == casilla_id), None)
    return (
        formula is not None
        and formula.expression.op == "unless_unresolved"
        and binding_id in expression_binding_refs(formula.expression.args[0])
    )


def _unsatisfied_diagnostics(
    snapshot: RegistrySnapshot,
    item: UnsatisfiedBinding,
    *,
    context: CalculationSourceContext,
    resolver_id: str,
    attestable: bool,
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name the box an unsupplied prior-filing carry reaches and the filing or statement that would supply it.

    A carry usually feeds a formula rather than populating a box, so the box is the first one the
    form prints that waits on it. A carry that reaches no printed box states no fact.

    A carry whose figure the filer may state (``attestable``) names that figure and opens the
    statement that supplies it. Where the registry leaves the amount it conditions out while the
    figure is unknown, the box is worked out without it, and the note discloses the amount not
    applied instead of leaving the box open: leaving a reduction out cannot lower the instalment.
    """
    sole = sole_bound_casilla(snapshot.revision, item.binding_id)
    casilla_id = sole if sole is not None else first_printed_dependent(snapshot, item.binding_id)
    box = printed_boxes(snapshot.revision, None).number(casilla_id)
    not_applied = attestable and _not_applied_while_unknown(snapshot, casilla_id, item.binding_id)
    if box is None:
        fact = None
    elif attestable:
        fact = CalculationNoteFact.of(
            (
                CalculationNoteSentence.PRIOR_VALUE_NOT_APPLIED
                if not_applied
                else CalculationNoteSentence.PRIOR_VALUE_UNSTATED
            ),
            box=box,
            modelo=item.source_modelo,
            year=item.source_filing_year,
            # What the statement's door binds: the figure, and the declaration that reads it.
            figure=item.binding_id,
            declaration=context.modelo,
            declaration_year=context.filing_year,
            period=context.period.registry_token,
            **({} if context.work_unit_id is None else {"work_unit_id": context.work_unit_id}),
        )
    else:
        fact = CalculationNoteFact.of(
            CalculationNoteSentence.PRIOR_FILING_UNRECORDED,
            box=box,
            modelo=item.source_modelo,
            year=item.source_filing_year,
        )
    return (
        CalculationSourceDiagnostic(
            reason="prior_value_not_applied" if not_applied else "unresolved_binding",
            source_kind="previous_filing",
            resolver_id=resolver_id,
            binding_id=item.binding_id,
            casilla_id=casilla_id,
            message=_unsatisfied_message(context, item),
            fact=fact,
        ),
    )


def _prefilled_provenance(
    item: PrefilledBinding, *, resolver_id: str, unknown: str
) -> tuple[CalculationSourceProvenance, ...]:
    """Trace one carry to the returns it read, the calculations that stood in for unfiled ones, and settled boxes.

    A carry any earlier period's calculation stands in for rests on a derived
    figure, never on a filed one, so its terminal origin says so.
    """
    primary_ref = _prefill_source_ref(item, unknown)
    primary = CalculationSourceProvenance(
        resolver_id=resolver_id,
        resolved_binding_source=BindingSourceKind.PREVIOUS_FILING,
        contributor_source_kind="previous_filing",
        contributor_binding_source=BindingSourceKind.PREVIOUS_FILING,
        lineage_role=CalculationSourceLineageRole.PRIMARY,
        source_ref=primary_ref,
        parent_source_ref=None,
        terminal_origin=(
            TerminalOriginClass.DERIVED_CALCULATION
            if item.unfiled_calculations
            else TerminalOriginClass.FILED_MODELO_CASILLA
        ),
        dependency_treatment=item.dependency_treatment,
    )
    calculations = tuple(
        CalculationSourceProvenance(
            resolver_id=resolver_id,
            resolved_binding_source=BindingSourceKind.PREVIOUS_FILING,
            contributor_source_kind="local_calculation",
            contributor_binding_source=None,
            lineage_role=CalculationSourceLineageRole.CONTRIBUTOR,
            source_ref=f"{primary_ref}:{local.observation.period}:{local.calculation_revision_id}",
            parent_source_ref=primary_ref,
            fingerprint=local.calculation_revision_id,
            source_modelo=local.observation.modelo,
            source_filing_year=local.observation.filing_year,
            source_periods=(local.observation.period,),
        )
        for local in item.unfiled_calculations
    )
    settled = tuple(
        CalculationSourceProvenance(
            resolver_id=resolver_id,
            resolved_binding_source=BindingSourceKind.PREVIOUS_FILING,
            contributor_source_kind="settled_by_design",
            contributor_binding_source=None,
            lineage_role=CalculationSourceLineageRole.CONTRIBUTOR,
            source_ref=f"{primary_ref}:{box.source_period}:{box.casilla_id}:{'+'.join(box.settled.formula_ids)}",
            parent_source_ref=primary_ref,
            source_modelo=box.source_modelo,
            source_filing_year=box.source_filing_year,
            source_periods=(box.source_period,),
            source_casilla_ids=(box.casilla_id,),
            legal_refs=box.settled.legal_refs,
            source_refs=box.settled.source_refs,
        )
        for box in item.settled_casillas
    )
    return (primary, *calculations, *settled)


def _unfiled_period_diagnostics(
    prefilled: tuple[PrefilledBinding, ...], *, resolver_id: str
) -> tuple[CalculationSourceDiagnostic, ...]:
    """Name each earlier period whose own calculation stood in for its filed return, once per period.

    The figure may change until that period is filed, so the calculation is
    kept and shown while checking, exporting and recording wait.
    """
    notes: dict[str, CalculationSourceDiagnostic] = {}
    for item in prefilled:
        for local in item.unfiled_calculations:
            source = local.observation
            notes.setdefault(
                source.period,
                CalculationSourceDiagnostic(
                    reason="prior_period_unfiled",
                    source_kind="previous_filing",
                    binding_source=BindingSourceKind.PREVIOUS_FILING,
                    resolver_id=resolver_id,
                    binding_id=item.binding_id,
                    source_ref=local.calculation_revision_id,
                    message=(
                        f"Modelo {source.modelo} {source.period} {source.filing_year} is not filed, so its figures "
                        "were read from its latest calculation. File it, then calculate this declaration again."
                    ),
                    fact=CalculationNoteFact.of(
                        CalculationNoteSentence.PRIOR_PERIOD_READ_FROM_CALCULATION,
                        modelo=source.modelo,
                        period=f"{source.period} {source.filing_year}",
                    ),
                ),
            )
    return tuple(notes[period] for period in sorted(notes))


class PreviousFilingSourceResolver:
    """Resolve previous-filing bindings from the prior-year local store."""

    resolver_id: ClassVar[str] = "previous_filing"
    owned_sources: ClassVar[tuple[BindingSourceKind, ...]] = (BindingSourceKind.PREVIOUS_FILING,)

    def __init__(
        self,
        *,
        operation: PinnedAuthorityOperation,
        repository: CalculationObservationRepositoryProtocol,
        iva_history_repository: IvaCompensationHistoryRepositoryProtocol,
        profile_read_ports: ProfileReadPorts,
        registry_snapshot: RegistrySnapshot | None = None,
        excluded_binding_ids: frozenset[BindingId] | None = None,
        read_local_calculation: LocalCalculationReader | None = None,
    ) -> None:
        """Bind the composed observation repository and registry collaborators."""
        self._repository = repository
        self._operation = operation
        self._iva_history_repository = iva_history_repository
        self._profile_read_ports = profile_read_ports
        self._registry_snapshot = registry_snapshot
        self._excluded_binding_ids = excluded_binding_ids or frozenset()
        self._read_local_calculation = read_local_calculation

    def resolve(self, context: CalculationSourceContext) -> CalculationSourceResolution:
        """Resolve prior-filing bindings for one calculation context."""
        if self._registry_snapshot is not None:
            snapshot = self._registry_snapshot
        else:
            snapshot = self._operation.reading_snapshot(
                context.modelo,
                filing_year=context.filing_year,
                period=context.period.registry_token,
            )
        from .binding_prefill import UNKNOWN_SOURCE_COORDINATE, resolve_bindings_from_local_store
        from .relation_prefill import activity_start_date_for_bucket

        try:
            report = resolve_bindings_from_local_store(
                snapshot,
                operation=self._operation,
                repository=self._repository,
                iva_history_repository=self._iva_history_repository,
                activity_start_date=activity_start_date_for_bucket(
                    context.bucket_id,
                    profile_path_values_reader=self._profile_read_ports.path_values,
                ),
                excluded_binding_ids=self._excluded_binding_ids,
                # A carry the caller answers is not refused for being unknown
                # in an earlier return that cannot show it: the answer is its value.
                answered_binding_ids=frozenset(context.caller_binding_values)
                | frozenset(context.caller_enum_binding_values),
                read_local_calculation=self._read_local_calculation,
            )
        except (PersistenceDegradationError, IvaCompensationHistoryPersistenceError) as exc:
            return storage_degradation_resolution(
                resolver_id=self.resolver_id,
                owned_sources=self.owned_sources,
                source_kinds=self.owned_sources,
                error=exc,
            )
        attestable = declared_attestable_carry_requirements(snapshot)
        return CalculationSourceResolution(
            resolver_id=self.resolver_id,
            owned_sources=self.owned_sources,
            binding_values=report.binding_values,
            unresolved_binding_ids=tuple(item.binding_id for item in report.unsatisfied),
            diagnostics=tuple(
                diagnostic
                for item in report.unsatisfied
                for diagnostic in _unsatisfied_diagnostics(
                    snapshot,
                    item,
                    context=context,
                    resolver_id=self.resolver_id,
                    attestable=item.binding_id in attestable,
                )
            )
            + _unfiled_period_diagnostics(report.prefilled, resolver_id=self.resolver_id),
            provenance=tuple(
                row
                for item in report.prefilled
                for row in _prefilled_provenance(item, resolver_id=self.resolver_id, unknown=UNKNOWN_SOURCE_COORDINATE)
            ),
        )


__all__ = ["PreviousFilingSourceResolver"]
