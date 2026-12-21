"""Bounded wire projection shared by every ledger transaction-removal receipt.

Removing one transaction and resetting the whole catalogue run the same
cascade: evidence and attachments removed with it, and the audit events it
wrote. Both receipts publish those findings through the one projection defined
here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from ...core.identity.bucket import BucketId
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.buckets.event import BUCKET_ACTOR_LABEL_MAX_LENGTH

MAX_LEDGER_REMOVAL_RECEIPT_ITEMS = 4096
MAX_LEDGER_REMOVAL_RECEIPT_REASON_LENGTH = 4096
_ReceiptIdentity = Annotated[str, Field(min_length=1, max_length=64)]
LedgerRemovalReceiptIdentities = Annotated[
    tuple[_ReceiptIdentity, ...], Field(max_length=MAX_LEDGER_REMOVAL_RECEIPT_ITEMS)
]


class LedgerRemovalReceiptProjection(BaseModel):
    """Bounded cascade and audit findings that every removal receipt carries."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    bucket_id: BucketId
    dry_run: bool = False
    actor: str = Field(min_length=1, max_length=BUCKET_ACTOR_LABEL_MAX_LENGTH)
    reason: str = Field(max_length=MAX_LEDGER_REMOVAL_RECEIPT_REASON_LENGTH)
    cascaded_purchase_invoice_evidence_ids: LedgerRemovalReceiptIdentities = ()
    cascaded_attachment_ids: LedgerRemovalReceiptIdentities = ()
    bucket_event_ids: LedgerRemovalReceiptIdentities = ()


__all__ = [
    "MAX_LEDGER_REMOVAL_RECEIPT_ITEMS",
    "MAX_LEDGER_REMOVAL_RECEIPT_REASON_LENGTH",
    "LedgerRemovalReceiptIdentities",
    "LedgerRemovalReceiptProjection",
]
