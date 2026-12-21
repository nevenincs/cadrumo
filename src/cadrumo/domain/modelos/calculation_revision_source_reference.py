"""The ledger transactions one stored calculation revision draws on, read apart from its tax content.

A ledger write that must not undo a sealed declaration needs only which
revision, of which work unit, in which state, cites which transactions. Those
four facts carry no filing year, edition or registry content, so they are read
without the registry authority a full calculation revision is validated
against.
"""

from __future__ import annotations

from pydantic import BaseModel

from ...core.identity.hex_ids import WorkUnitId
from ...core.models import STRICT_FROZEN_CONFIG
from .calculation_revision import CalculationRevisionState


class CalculationRevisionSourceReference(BaseModel):
    """One stored calculation revision's state and the ledger transactions it cites."""

    model_config = STRICT_FROZEN_CONFIG

    calculation_revision_id: str
    work_unit_id: WorkUnitId
    state: CalculationRevisionState
    source_transaction_ids: tuple[str, ...]


__all__ = ["CalculationRevisionSourceReference"]
