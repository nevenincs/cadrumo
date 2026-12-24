"""Bind the canonical modelo readiness readers to the admitted profile."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from cadrumo_client.contracts.access_refusals import AccessDenialCode

from ..application.modelo.query_read_contracts import ModeloQueryReadPorts
from ..application.user_profile.access_errors import ProfileAccessRefusedError
from ..core.bucket_pointer import require_active_bucket_id
from ..core.identity.bucket import canonical_bucket_id
from ..domain.calculations.registry.authority import PinnedAuthorityOperation
from .adapter_composition_work_ports import build_state_projection_read_ports

if TYPE_CHECKING:
    from ..application.workbench_capture_memory import WorkbenchCaptureMemoryOwner


def build_modelo_query_read_ports(
    *,
    bucket_id: str,
    operation: PinnedAuthorityOperation,
    capture_memory: WorkbenchCaptureMemoryOwner | None = None,
) -> ModeloQueryReadPorts:
    """Reject a changed worker binding before composing encrypted readers.

    With ``capture_memory`` the projection keeps its ledger preflight reports
    in the profile's session memory, under the epoch of the store it reads.
    """
    normalized_bucket_id = canonical_bucket_id(bucket_id)
    if require_active_bucket_id() != normalized_bucket_id:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    from ..adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
    from ..adapters.persistence.storage.secure_object_namespaces import (
        LEDGER_READINESS_REPORT_NAMESPACE,
        OPERATION_SECURE_REFERENCE_NAMESPACE,
    )
    from ..application.ledger.preflight_memo import HeldLedgerPreflight

    objects = secure_object_repository_for_bucket(normalized_bucket_id)
    read_ports = build_state_projection_read_ports(operation=operation, objects=objects, bucket_id=normalized_bucket_id)
    if capture_memory is not None:
        # Every operation, this read included, keeps its request and result in the first, and no
        # readiness input is there. The second holds only what reads keep of their own derivations,
        # each derived from objects of other namespaces and served only while the state it names stands.
        unread = frozenset(
            {OPERATION_SECURE_REFERENCE_NAMESPACE.namespace, LEDGER_READINESS_REPORT_NAMESPACE.namespace}
        )
        read_ports = replace(
            read_ports,
            ledger_preflight=HeldLedgerPreflight(
                reports=capture_memory.for_profile(bucket_id).ledger_preflight,
                store_epoch=partial(objects.content_epoch, excluding=unread),
            ),
        )
    return ModeloQueryReadPorts(bucket_id=normalized_bucket_id, read_ports=read_ports)


__all__ = ["build_modelo_query_read_ports"]
