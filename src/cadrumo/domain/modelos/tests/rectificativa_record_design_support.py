"""Test support: find the record design a revision's rectificativa motive is admitted for."""

from __future__ import annotations

from ....core.operator_action_enums import NoRecoveryOutcome
from ...calculations.registry.authority import PinnedAuthorityOperation
from ...calculations.registry.schema import RegistrySnapshot
from ...calculations.registry.schema_references import SourceReference
from ..calculation_revision_amendment import m303_rectificativa_motive_is_applicable
from ..errors import ModeloValidatedRecord, ModeloValidationError


def m303_rectificativa_record_design_from_snapshot(
    snapshot: RegistrySnapshot,
    *,
    operation: PinnedAuthorityOperation,
) -> SourceReference | None:
    """Resolve the sole admitted record-design source owned by a snapshot.

    Core types:
    :class:`~cadrumo.domain.calculations.registry.schema.RegistrySnapshot`.
    """
    candidates = tuple(
        source
        for source in snapshot.sources.values()
        if source.id in snapshot.revision.source_refs
        and m303_rectificativa_motive_is_applicable(
            registry_revision_id=snapshot.revision.id,
            record_design=source,
            operation=operation,
        )
    )
    if len(candidates) > 1:
        raise ModeloValidationError(
            "M303 revision owns more than one admitted rectificativa record design",
            no_recovery_outcome=NoRecoveryOutcome.TERMINAL,
            record=ModeloValidatedRecord.REGISTRY_DECLARATION,
        )
    return candidates[0] if candidates else None
