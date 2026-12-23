"""Execution steps shared by registered live AEAT operations in a profile worker."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.identity.digest import ContentDigest
from ...core.identity.profile import canonical_profile_bucket_id
from ...core.logging import get_logger
from ...core.operations import OperationEffect, profile_operation_subject
from ...core.time.clock import now
from ..operations.capabilities import OperationOwnedResource
from ..operations.models import OperationRequest
from ..operations.owner import OperationExecutorContext
from ..user_profile.access_errors import ProfileAccessRefusedError
from .session import LiveSessionWriteReceipt

log = get_logger(__name__)

if TYPE_CHECKING:
    from .filed_data_ports import FiledEffectGuard
    from .filed_history_operation import (
        FiledHistoryBrowserResources,
        FiledHistoryBrowserResourcesFactory,
        FiledHistoryComposition,
        FiledHistoryCompositionFactory,
        FiledHistoryProviderPreflight,
    )


def require_exact_profile_worker(profile_id: UUID, subject_ref: str, *, active_bucket_id: str) -> str:
    """Return the canonical bucket id, refusing work outside this exact profile worker.

    The caller reads ``active_bucket_id`` from the worker's bucket pointer, so a
    worker with no active profile fails before any identity comparison.
    """
    bucket_id = canonical_profile_bucket_id(profile_id)
    if active_bucket_id != bucket_id or subject_ref != profile_operation_subject(bucket_id):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    return bucket_id


def require_live_executor_identity[PayloadT: BaseModel](
    request: OperationRequest[PayloadT], context: OperationExecutorContext, *, definition_id: str
) -> None:
    """Refuse a request this executor was not registered and invoked for."""
    if (
        request.definition_id != definition_id
        or context.identity.definition_id != request.definition_id
        or context.identity.subject_ref != request.subject_ref
    ):
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)


async def own_provider_browser(
    context: OperationExecutorContext,
    browser_resources_factory: FiledHistoryBrowserResourcesFactory,
    *,
    acquire_phase: str,
) -> FiledHistoryBrowserResources:
    """Own the provider browser process before announcing remote acquisition."""
    resources = browser_resources_factory()
    context.cleanup.own(resources, family=OperationOwnedResource.PROCESS)
    await context.events.phase(acquire_phase)
    return resources


def fenced_persistence_guard(context: OperationExecutorContext, *, persist_phase: str) -> FiledEffectGuard:
    """Return the guard each local write of a remote capture enters.

    Every entry announces persistence, takes a fresh irreversible fence and only
    then marks the effect unknown, so an interrupted write is never reported as
    no change.
    """

    @asynccontextmanager
    async def guard() -> AsyncGenerator[None]:
        await context.events.phase(persist_phase)
        async with context.cancellation.irreversible_section():
            await context.events.effect(OperationEffect.UNKNOWN)
            yield

    return guard


class CooperativeStop:
    """One operation's cooperative stop: asked for between requests, taken where no write is under way.

    Once the supervisor has recorded a cancellation it refuses every later write
    fence. :meth:`fenced` tells that refusal apart from a write that failed, so
    the executor acknowledges the stop instead of settling as failed. Nothing
    is written after the request: what was read and not yet stored is read
    again by the next run.
    """

    def __init__(self, context: OperationExecutorContext, *, writes: bool = True) -> None:
        """Bind the operation whose cancellation this watches and whether it writes at all."""
        self._context = context
        self._session_receipt: LiveSessionWriteReceipt | None = None
        self._writes = writes
        self._fence_refused = False
        self._fence_entered = False

    def track(self, session_receipt: LiveSessionWriteReceipt) -> LiveSessionWriteReceipt:
        """Count the provider session writes of ``session_receipt`` in the effect of a stop; return it."""
        self._session_receipt = session_receipt
        return session_receipt

    def requested(self) -> bool:
        """Return whether the supervisor has recorded a cancellation request."""
        return self._context.cancellation.cancellation_requested

    @property
    def wrote(self) -> bool:
        """Return whether a write fence of a writing operation was entered."""
        return self._writes and self._fence_entered

    def fenced(self, guard: FiledEffectGuard) -> FiledEffectGuard:
        """Return ``guard`` with a refusal to open it for a waiting cancellation told apart."""

        @asynccontextmanager
        async def fence() -> AsyncGenerator[None]:
            entered = False
            try:
                async with guard():
                    entered = self._fence_entered = True
                    yield
            except ValueError:
                if not entered and self.requested():
                    self._fence_refused = True
                raise

        return fence

    def write_fence(self) -> FiledEffectGuard:
        """Return the fence each local write enters: a fresh irreversible section that marks the effect unknown first.

        Nothing is declared until a write begins, so a run that ends before its
        first write settles with no effect; the diagnostic a refused sign-in
        keeps is custody of that attempt, not an effect, and enters no fence.
        The declaration is repeated after a
        completed session write reported its update, so a later interrupted
        write is never settled as that update.
        """
        context = self._context

        @asynccontextmanager
        async def guard() -> AsyncGenerator[None]:
            async with context.cancellation.irreversible_section():
                if self._writes and context.effect is not OperationEffect.UNKNOWN:
                    await context.events.effect(OperationEffect.UNKNOWN)
                yield

        return self.fenced(guard)

    async def acknowledged(self) -> bool:
        """Acknowledge a waiting cancellation with the effect of the fences completed; ``False`` when none waits."""
        if not self.requested():
            return False
        log.info("live operation stopped on request fence_refused=%s wrote=%s", self._fence_refused, self.wrote)
        effect = OperationEffect.UPDATED if self.wrote else OperationEffect.NONE
        if self._session_receipt is not None:
            effect = self._session_receipt.combine(effect)
        await self._context.events.effect(effect)
        await self._context.cancellation.acknowledge_cancellation()
        return True

    async def acknowledged_refusal(self) -> bool:
        """Acknowledge the cancellation a refused write fence met; ``False`` when no fence was refused for one."""
        return self._fence_refused and await self.acknowledged()


async def publish_live_capture_report(
    context: OperationExecutorContext,
    report: BaseModel,
    *,
    result_phase: str,
    effect: OperationEffect,
    fence: FiledEffectGuard | None = None,
) -> ContentDigest:
    """Settle the capture's effect, then store its report under a fresh fence."""
    await context.events.phase(result_phase)
    await context.events.effect(effect)
    async with (fence or context.cancellation.irreversible_section)():
        return await context.operands.put(report, written_at=now())


async def publish_live_read_report(
    context: OperationExecutorContext,
    report: BaseModel,
    *,
    result_phase: str,
    effect: OperationEffect,
    task_name: str,
) -> ContentDigest:
    """Settle a read's effect, then store its report even if the caller is cancelled meanwhile."""
    await context.events.phase(result_phase)
    await context.events.effect(effect)
    return await await_cancellation_complete(context.operands.put(report, written_at=now()), task_name=task_name)


async def track_capture_session(context: OperationExecutorContext, *, may_write: bool) -> LiveSessionWriteReceipt:
    """Start tracking provider session writes for a capture.

    A capture that may write locally reports an unknown effect first, so an
    interruption before its report settles is never mistaken for no change.
    """
    if may_write:
        await context.events.effect(OperationEffect.UNKNOWN)
    return LiveSessionWriteReceipt(context.events.effect)


async def prepare_provider_capture(
    context: OperationExecutorContext,
    profile_id: UUID,
    output_root: Path,
    composition_factory: FiledHistoryCompositionFactory,
    browser_resources_factory: FiledHistoryBrowserResourcesFactory,
    provider_preflight: FiledHistoryProviderPreflight,
    *,
    preflight_phase: str,
    acquire_phase: str,
    may_write: bool,
) -> tuple[FiledHistoryComposition, FiledHistoryBrowserResources, LiveSessionWriteReceipt]:
    """Preflight authority before constructing and owning capture resources."""
    await context.events.phase(preflight_phase)
    provider_preflight(profile_id, context.authority_operation)
    composition = composition_factory(output_root, operation=context.authority_operation)
    resources = await own_provider_browser(context, browser_resources_factory, acquire_phase=acquire_phase)
    session_receipt = await track_capture_session(context, may_write=may_write)
    return composition, resources, session_receipt
