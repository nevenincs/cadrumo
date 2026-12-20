"""The values a declaration's current calculation stored for its bindings.

The bindings preview shows them as they were stored: nothing is calculated
again, no source is read and no record is written. A value keeps the grade it
reaches, so a capped or projected figure is never shown as ready to file.
The stored values are those of the current :class:`CalculationRevision`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...core.authority_grade import RegistryAuthorityGrade
from ...core.period import Period
from ...domain.modelos.codes import ModeloCode
from ...domain.modelos.work_unit import WorkUnitState
from .query_read_contracts import (
    ModeloBindingCalculatedValueV1,
    ModeloBindingResolvedRowV1,
    ModeloBindingsCalculationV1,
)
from .selectors import ModeloCalculationRevisionSelector, select_modelo_calculation_revision
from .work_selection import ModeloWorkSelectorRequest, select_modelo_work_resolution

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation
    from ...domain.calculations.registry.ids import BindingId
    from ...domain.calculations.registry.schema import BindingDefinition, RegistrySnapshot
    from ...domain.modelos.calculation_revision import CalculationRevision
    from .calculation_action_ports import CalculationActionPorts


@dataclass(frozen=True, slots=True)
class StoredBindingValues:
    """One current calculation and the pinned edition its bindings belong to."""

    revision: CalculationRevision
    snapshot: RegistrySnapshot
    bindings: dict[BindingId, BindingDefinition]

    def calculation(self) -> ModeloBindingsCalculationV1:
        """Identify the stored calculation and how its edition reaches the filing year."""
        return ModeloBindingsCalculationV1(
            work_unit_id=self.revision.work_unit_id,
            calculation_revision_id=self.revision.calculation_revision_id,
            state=self.revision.state,
            calculated_at=self.revision.created_at,
            grade=self.snapshot.effective_authority_grade,
            direction=self.snapshot.revision_projection_direction,
            authored_filing_year=self.snapshot.edition_filing_year,
        )

    def on_row(self, row: ModeloBindingResolvedRowV1) -> ModeloBindingResolvedRowV1:
        """Put the stored value of ``row``'s binding beside its declaration."""
        binding = self.bindings[row.binding_id]
        return row.model_copy(
            update={
                "calculated": self._scalar(binding),
                "calculated_row_count": len(self.revision.row_binding_values.get(binding.id, {})),
            }
        )

    def _scalar(self, binding: BindingDefinition) -> ModeloBindingCalculatedValueV1 | None:
        # The revision's replay map holds the settled value of every scalar binding, whichever source gave it.
        value = self.revision.binding_overrides.get(binding.id)
        if value is None:
            return None
        typed = self.revision.operator_layer
        cap = binding.grade_cap
        edition_grade = self.snapshot.effective_authority_grade
        return ModeloBindingCalculatedValueV1(
            value=value,
            data_type=binding.value.data_type,
            channel=binding.value.channel,
            supplied_by=(
                None if typed is None else "person" if binding.id in typed.binding_overrides else "declared_source"
            ),
            grade=(
                edition_grade if cap is None else min(edition_grade, cap.grade, key=tuple(RegistryAuthorityGrade).index)
            ),
            grade_cap_reason=None if cap is None else cap.reason,
        )


def stored_binding_values(
    snapshot: RegistrySnapshot, *, period: Period, ports: CalculationActionPorts, operation: PinnedAuthorityOperation
) -> StoredBindingValues | None:
    """Read the current calculation of the declaration in use for ``period``, or ``None`` when there is none.

    A discarded declaration, one never calculated and one held on another
    edition than ``snapshot``'s give no value to these bindings.

    Core types: :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    bucket_id = ports.work_unit_repository.bucket_id
    if bucket_id is None:
        return None
    unit = select_modelo_work_resolution(
        ModeloWorkSelectorRequest(
            bucket_id=bucket_id, modelo=ModeloCode(snapshot.modelo.id), filing_year=period.filing_year, period=period
        ),
        catalogue=ports.work_unit_repository.load(),
        bucket_id=bucket_id,
    ).work_unit
    if (
        unit is None
        or unit.state is WorkUnitState.DESCARTADO
        or unit.current_calculation_revision_id is None
        or unit.revision_id != snapshot.revision.id
    ):
        return None
    selection = select_modelo_calculation_revision(
        unit,
        selector=ModeloCalculationRevisionSelector.CURRENT,
        calculation_repository=ports.calculation_repository,
        operation=operation,
    )
    return StoredBindingValues(
        revision=selection.revision,
        snapshot=snapshot,
        bindings={binding.id: binding for binding in snapshot.revision.bindings},
    )


__all__ = ["StoredBindingValues", "stored_binding_values"]
