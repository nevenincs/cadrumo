"""Credential-free settlement after the host confirms native owner termination."""

from __future__ import annotations

from datetime import datetime

from ...core.hex import Hex64Str
from ...core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from .models import OperationId, OperationReconciliationOutcome, OperationTerminalReceipt
from .persistence.events import OperationReconciliationEvent, OperationTerminalEvent
from .persistence.journal import (
    OperationEventStream,
    OperationJournal,
    OperationLeaseRepository,
    OperationPersistedSnapshot,
)
from .persistence.leases import (
    OperationLeaseDisposition,
    OperationLeaseObservationDisposition,
    OperationOwnerLease,
)
from .persistence.replay import OperationReplayStatus
from .registry import OperationRegistry
from .settlement_snapshot import log_settlement, settlement_successor
from .supervisor_lease import declared_lease_scope_reference


async def settle_terminated_operation(
    *,
    operation_id: OperationId,
    terminated_owner_id: Hex64Str,
    journal: OperationJournal,
    leases: OperationLeaseRepository,
    registry: OperationRegistry,
    observed_at: datetime,
) -> bool:
    """Settle only the exact live lease belonging to a confirmed dead owner.

    The host must first fence admission and confirm native containment for this
    owner. The owner ID alone is not termination proof. Foreign and absent
    leases are untouched. Expired leases remain with ordinary reconciliation.
    No operand, profile key, lease renewal or executor is used here.
    """
    snapshot = await journal.load(operation_id)
    observation = await leases.inspect(
        declared_lease_scope_reference(registry, snapshot.identity),
        operation_id,
        observed_at=observed_at,
    )
    lease = observation.current
    if lease is None or lease.owner_id != terminated_owner_id or lease.operation_id != operation_id:
        return False
    if observation.disposition is not OperationLeaseObservationDisposition.ACTIVE:
        raise ValueError("terminated operation lease expired before settlement")
    if snapshot.lifecycle is OperationLifecycle.TERMINAL:
        # A crash between terminal persistence and lease removal can leave the
        # exact dead owner's lease. Release compares the complete predecessor.
        result = await leases.release(lease, observed_at=observed_at)
        if result.current is not None:
            raise ValueError("terminated operation lease changed before release")
        return True
    definition = registry.lookup(snapshot.identity.definition_id)
    contract = registry.lookup_public_contract(snapshot.identity.definition_id)
    if contract.definition_contract_digest != snapshot.definition_contract_digest:
        raise ValueError("terminated operation definition contract changed")
    effect = snapshot.interruption_effect
    if effect not in definition.capabilities.permitted_effects:
        raise ValueError("terminated operation effect is not declared")
    await _commit_interrupted(
        snapshot,
        effect=effect,
        lease=lease,
        lease_evidence_ref=observation.evidence_ref,
        journal=journal,
        observed_at=observed_at,
        cause="owner_terminated",
    )
    return True


async def settle_earlier_boot_lease(
    *,
    lease: OperationOwnerLease,
    journal: OperationJournal,
    events: OperationEventStream,
    leases: OperationLeaseRepository,
    observed_at: datetime,
) -> bool:
    """Settle what one lease an earlier runtime boot left still holds, so its subject is free again.

    The host calls this only after it owns the storage root's runtime endpoint
    and before it admits any connection: no owner of its own boot exists yet,
    and every worker of an earlier boot ended with that boot's runtime. A live
    lease found then has a dead owner, and nothing else would release it
    before it expires. Its operation settles ``INTERRUPTED`` with the effect
    the journal can vouch for, ``NONE`` only when no executor was entered,
    otherwise ``UNKNOWN``. A settled operation's leftover lease, and the lease
    of a submission that died before its journal existed, are released. A
    lease that changed or expired since it was listed is left to ordinary
    reconciliation. Like a lapse settlement, it needs neither the executor
    nor the definition's current contract, so an older build's record
    settles too. Returns whether the lease was released.
    """
    observation = await leases.inspect(lease.scope_ref, lease.operation_id, observed_at=observed_at)
    if observation.disposition is not OperationLeaseObservationDisposition.ACTIVE or observation.current != lease:
        return False
    probe = await events.read_after(lease.operation_id, 0, limit=1)
    if probe.status is OperationReplayStatus.UNKNOWN_OPERATION:
        return await _release_exact(lease, leases=leases, observed_at=observed_at)
    snapshot = await journal.load(lease.operation_id)
    if snapshot.lifecycle is OperationLifecycle.TERMINAL:
        return await _release_exact(lease, leases=leases, observed_at=observed_at)
    await _commit_interrupted(
        snapshot,
        effect=snapshot.interruption_effect,
        lease=lease,
        lease_evidence_ref=observation.evidence_ref,
        journal=journal,
        observed_at=observed_at,
        cause="owner_boot_ended",
    )
    return True


async def _release_exact(
    lease: OperationOwnerLease, *, leases: OperationLeaseRepository, observed_at: datetime
) -> bool:
    released = await leases.release(lease, observed_at=observed_at)
    return released.disposition is OperationLeaseDisposition.RELEASED


async def _commit_interrupted(
    snapshot: OperationPersistedSnapshot,
    *,
    effect: OperationEffect,
    lease: OperationOwnerLease,
    lease_evidence_ref: str,
    journal: OperationJournal,
    observed_at: datetime,
    cause: str,
) -> None:
    """Record an orphaned owner's operation as interrupted and release its exact lease in one commit."""
    receipt = OperationTerminalReceipt(
        identity=snapshot.identity,
        revision=snapshot.revision + 1,
        condition=OperationTerminalCondition.INTERRUPTED,
        effect=effect,
        settled_at=observed_at,
    )
    events = (
        OperationReconciliationEvent(
            identity=snapshot.identity,
            revision=receipt.revision,
            sequence=snapshot.event_cursor + 1,
            timestamp=observed_at,
            code="operation.reconciliation",
            outcome=OperationReconciliationOutcome.ORPHANED,
            lease_evidence_ref=lease_evidence_ref,
        ),
        OperationTerminalEvent(
            identity=snapshot.identity,
            revision=receipt.revision,
            sequence=snapshot.event_cursor + 2,
            timestamp=observed_at,
            code="operation.terminal",
            receipt=receipt,
        ),
    )
    successor = settlement_successor(snapshot, receipt, events)
    # Journal revision and complete lease are checked in one exclusion before
    # terminal persistence and release. A raced takeover cannot be deleted.
    await journal.commit_settlement(successor, expected_revision=snapshot.revision, lease=lease)
    log_settlement(receipt, cause=cause)
