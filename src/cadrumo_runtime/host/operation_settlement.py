"""Operation inventory and settlement for a profile worker."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import TYPE_CHECKING

from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.application.operations.errors import OperationUnsettledError
from cadrumo.application.operations.models import (
    OperationDefinitionId,
    OperationId,
    OperationIdentity,
    OperationReference,
)
from cadrumo.application.user_profile.access_errors import ProfileAccessRefusedError
from cadrumo.core.logging import get_logger
from cadrumo.core.operations import OperationLifecycle
from cadrumo_client.contracts.access_refusals import AccessDenialCode

if TYPE_CHECKING:
    from cadrumo.application.operations.persistence.journal import OperationRecoveryInventoryEntry
    from cadrumo.application.operations.supervisor import OperationSupervisor

    from .operation_host import ProfileWorkerOperationHost

LAPSE_CHECK_SECONDS = 30.0
_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class UnknownStateOperation:
    """An unsettled operation whose record this build cannot vouch for, so it never writes, settles or removes it.

    Its record is unreadable, or readable only by ignoring members a newer
    build wrote (``foreign``). ``definition_id`` and ``subject_ref`` are what
    the record still names of itself; either is ``None`` when it cannot be
    told, and an unknown subject cannot be shown to differ from any other.
    """

    operation_id: OperationId
    definition_id: OperationDefinitionId | None
    subject_ref: OperationReference | None
    foreign: bool

    def holds(self, definition_id: str, subject_ref: str) -> bool:
        """Whether a write of ``definition_id`` on ``subject_ref`` could conflict with this operation."""
        return self.definition_id == definition_id and self.subject_ref in {None, subject_ref}


def _unknown_state(entry: OperationRecoveryInventoryEntry) -> UnknownStateOperation | None:
    """The operation an inventory entry leaves of unknown state, or ``None`` for an ordinary entry."""
    from cadrumo.application.operations.persistence.journal import OperationRecoveryInventoryDisposition

    if entry.disposition is OperationRecoveryInventoryDisposition.REFUSED:
        coordinates = entry.unread_coordinates
        return UnknownStateOperation(
            operation_id=entry.operation_id,
            definition_id=None if coordinates is None else coordinates.definition_id,
            subject_ref=None if coordinates is None else coordinates.subject_ref,
            foreign=False,
        )
    if entry.foreign and entry.disposition is OperationRecoveryInventoryDisposition.NONTERMINAL:
        return UnknownStateOperation(
            operation_id=entry.operation_id,
            definition_id=entry.definition_id,
            subject_ref=entry.subject_ref,
            foreign=True,
        )
    return None


async def verify_inventory(host: ProfileWorkerOperationHost) -> None:
    """Verify and retain the current durable recovery inventory.

    An unsettled record this build cannot read, or can read only by ignoring
    members a newer build wrote, never refuses the profile. Its operation is
    named once here and kept in :attr:`ProfileWorkerOperationHost.unknown_state`:
    only a write that could conflict with it, and a request addressed to it,
    are refused until whoever can read it settles it.
    """
    async with host.inventory_lock:
        if host.inventory_verified:
            return
        services = await host.composed_off_loop()
        from cadrumo.application.operations.persistence.journal import OperationRecoveryInventoryDisposition

        try:
            # Only the records not yet settled: a profile's settled history is never read to start work.
            inventory = await services.recovery_inventory()
        except (RepositoryError, ValueError) as error:
            _log.warning("operation refused for an unavailable journal inventory error=%s", type(error).__name__)
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
        if host.closed:
            raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
        unknown: dict[OperationId, UnknownStateOperation] = {}
        unsettled: set[OperationId] = set()
        for entry in inventory:
            operation = _unknown_state(entry)
            if operation is not None:
                unknown[entry.operation_id] = operation
            elif entry.disposition is OperationRecoveryInventoryDisposition.NONTERMINAL:
                unsettled.add(entry.operation_id)
        for operation in unknown.values():
            _log.warning(
                "operation of unknown state kept unsettled and unwritten, its conflicting writes refused "
                "operation=%s definition=%s subject_known=%s foreign=%s",
                operation.operation_id,
                operation.definition_id or "unknown",
                operation.subject_ref is not None,
                operation.foreign,
            )
        host.unknown_state.update(unknown)
        host.unsettled.update(unsettled)
        host.inventory_verified = True


def refuse_unknown_state_conflict(host: ProfileWorkerOperationHost, definition_id: str, subject_ref: str) -> None:
    """Refuse a write that could conflict with an operation of unknown state, as its busy subject.

    A definition that leaves no record changed is never refused, nor is one
    this registry does not hold: its admission refuses it by itself.
    """
    if not host.unknown_state:
        return
    try:
        contract = host.composed().submission.supervisor.registry.lookup_public_contract(definition_id)
    except KeyError:
        return
    if not contract.may_change_records():
        return
    for operation in host.unknown_state.values():
        if operation.holds(definition_id, subject_ref):
            _log.warning(
                "operation subject held by an operation of unknown state definition=%s holder=%s",
                definition_id,
                operation.operation_id,
            )
            raise ProfileAccessRefusedError(AccessDenialCode.SUBJECT_BUSY, holder_operation_id=operation.operation_id)


def refuse_unknown_state_operation(host: ProfileWorkerOperationHost, operation_id: OperationId) -> None:
    """Refuse a request addressed to an operation of unknown state: this build cannot vouch for its record."""
    if operation_id in host.unknown_state:
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


async def settle_lapsed_operations(host: ProfileWorkerOperationHost) -> None:
    """Settle every operation whose owner stopped renewing its lease and whose grace has passed.

    Its owner is gone, and its submitter has had a whole lease to continue
    it, so nothing else would ever settle it. Checked at most every
    :data:`LAPSE_CHECK_SECONDS` as the profile is used; a failure is logged
    with the operation and never refuses the caller's own request.
    """
    now = monotonic()
    checked_at = host.lapse_checked_at
    if host.lapse_lock.locked() or (checked_at is not None and now - checked_at < LAPSE_CHECK_SECONDS):
        return
    async with host.lapse_lock:
        host.lapse_checked_at = now
        supervisor = host.composed().submission.supervisor
        for operation_id in sorted(host.unsettled):
            try:
                settled = await supervisor.settle_lapsed(operation_id, grace=supervisor.lease_duration)
            except (RepositoryError, ValueError) as error:
                _log.warning(
                    "lapsed operation left unsettled operation=%s error=%s", operation_id, type(error).__name__
                )
                continue
            if settled is not None and settled.lifecycle is OperationLifecycle.TERMINAL:
                host.unsettled.discard(operation_id)


async def settlement(host: ProfileWorkerOperationHost, identity: OperationIdentity, *, timeout: float) -> bool:
    """Wait for an original rotation's terminal journal without old-key disclosure.

    Timeout cancels only this waiter. The canonical supervisor shields its
    settlement task, which remains owned until it terminates or is drained.
    A terminal failure is settled too; this acknowledgment claims no
    successful domain effect or available private result.
    """
    supervisor = _settlement_supervisor(host, identity, timeout)
    return await _await_settlement(host, supervisor, identity, timeout)


def _settlement_supervisor(
    host: ProfileWorkerOperationHost, identity: OperationIdentity, timeout: float
) -> OperationSupervisor:
    from cadrumo.application.auth.operation_definitions import PROFILE_ROTATION_OPERATION_DEFINITION_ID

    original = host.submissions.get(identity.operation_id)
    services = host.services
    if (
        host.closed
        or services is None
        or original is None
        or original[1].receipt.operation_id != identity.operation_id
        or identity.definition_id != PROFILE_ROTATION_OPERATION_DEFINITION_ID
        or not isfinite(timeout)
        or not 0 < timeout <= 5
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
    return services.submission.supervisor


async def _await_settlement(
    host: ProfileWorkerOperationHost, supervisor: OperationSupervisor, identity: OperationIdentity, timeout: float
) -> bool:
    wait = asyncio.timeout(timeout)
    try:
        async with wait:
            observed = await supervisor.inspect(identity.operation_id)
            if observed.identity != identity:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_DENIED)
            terminal = await supervisor.settled(identity.operation_id)
            if terminal.identity != identity or terminal.lifecycle is not OperationLifecycle.TERMINAL:
                raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)
            return True
    except TimeoutError:
        if wait.expired():
            return False
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
    except (RepositoryError, OperationUnsettledError, KeyError, ValueError):
        raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE) from None
