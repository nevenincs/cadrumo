"""Read census evidence from its existing operation journals and encrypted operands."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final
from uuid import UUID

from ...core.errors.hierarchy import InternalInvariantError
from ...core.operations import OperationTerminalCondition, profile_operation_subject
from ..operations.persistence.journal import (
    OperationJournal,
    OperationPersistedSnapshot,
    OperationRecoveryInventoryDisposition,
    OperationSecureReferenceStore,
)
from ..persistence_errors import PersistenceDegradationError
from .censal_observation import CensalObservation
from .censal_operation import CENSAL_OPERATION_DEFINITION_ID, CensalOperationResult, CensalReviewedOperand
from .censal_preview_operation import CENSAL_PREVIEW_OPERATION_DEFINITION_ID, CensalPreviewOperationResult

CENSAL_CAPTURE_HISTORY: Final = "censal_capture_history"
"""The read that fails when an unreadable record might hold a newer census than every readable one."""

type CensalObservationReader = Callable[[UUID], Awaitable[CensalObservation | None]]


def _census_subjects(profile_id: UUID) -> dict[str, str]:
    """The subject each census definition is opened for, for this profile."""
    return {
        CENSAL_OPERATION_DEFINITION_ID: str(profile_id),
        CENSAL_PREVIEW_OPERATION_DEFINITION_ID: profile_operation_subject(str(profile_id)),
    }


async def read_latest_censal_observation(
    profile_id: UUID,
    *,
    journal: OperationJournal,
    operands: OperationSecureReferenceStore,
) -> CensalObservation | None:
    """Resolve the newest successful own-profile capture, including rejected local adoption.

    A preview or a review owns its evidence already. Reading that custody avoids
    a second mutable snapshot store. Failed operations cannot replace a previous
    capture, and a historical preview without evidence is not an empty census.
    Only the journal records opened for a census definition are read; one that
    cannot be read, or whose definition cannot, might hold a newer capture, so
    the lookup says its history is unavailable instead of answering from the
    others; each caller degrades that one read. A capture taken after the
    unreadable record was last written is newer than anything that record
    holds, so it answers: reading the census again is the way out. Among
    captures of one instant the first in identifier order answers.
    """
    subjects = _census_subjects(profile_id)
    captures = await journal.definition_inventory(definition_ids=frozenset(subjects))
    latest: CensalObservation | None = None
    for entry in captures:
        if entry.disposition is not OperationRecoveryInventoryDisposition.TERMINAL:
            continue
        snapshot = await journal.load(entry.operation_id)
        observation = await _snapshot_observation(snapshot, profile_id, subjects, operands)
        if observation is not None and (latest is None or observation.captured_at > latest.captured_at):
            latest = observation
    for entry in captures:
        if entry.disposition is OperationRecoveryInventoryDisposition.REFUSED and (
            latest is None or entry.last_written_at is None or latest.captured_at <= entry.last_written_at
        ):
            raise PersistenceDegradationError(CENSAL_CAPTURE_HISTORY)
    return latest


async def _snapshot_observation(
    snapshot: OperationPersistedSnapshot,
    profile_id: UUID,
    subjects: dict[str, str],
    operands: OperationSecureReferenceStore,
) -> CensalObservation | None:
    if (
        snapshot.identity.subject_ref != subjects.get(snapshot.identity.definition_id)
        or snapshot.terminal_condition is not OperationTerminalCondition.SUCCEEDED
    ):
        return None
    receipt = snapshot.terminal_receipt
    if receipt is None or receipt.result_ref is None:
        raise InternalInvariantError("settled census capture has no result reference")
    if snapshot.identity.definition_id == CENSAL_PREVIEW_OPERATION_DEFINITION_ID:
        preview = await operands.resolve(receipt.result_ref, CensalPreviewOperationResult)
        if preview.profile_id != profile_id:
            raise InternalInvariantError("stored census preview belongs to another profile")
        observation = preview.observation
    else:
        result = await operands.resolve(receipt.result_ref, CensalOperationResult)
        reviewed = await operands.resolve(result.reviewed_proposal_digest, CensalReviewedOperand)
        if reviewed.baseline.profile_id != str(profile_id):
            raise InternalInvariantError("stored census review belongs to another profile")
        observation = reviewed.observation
    return observation
