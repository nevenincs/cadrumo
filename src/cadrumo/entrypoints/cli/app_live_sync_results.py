"""Typed JSON transport schema for the local AEAT sync status read.

Core types:
:class:`~cadrumo.core.json_contract.OutputSchema`.
"""

from __future__ import annotations

from ...application.aeat_sync.workspace import AeatSyncStatusV1
from ...core.identity.bucket import BucketId
from ...core.json_contract import OutputSchema


class SyncStatusResult(OutputSchema):
    """The per-area AEAT sync standing exactly as the registered read served it.

    The status is read from stored captures only; no AEAT request is made, and
    the payload carries nothing the backend did not serve.
    """

    bucket_id: BucketId
    status: AeatSyncStatusV1


__all__ = ["SyncStatusResult"]
