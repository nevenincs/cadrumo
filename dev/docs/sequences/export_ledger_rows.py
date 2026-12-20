"""The rows a recorded ledger export covers, read from its audit event while the sandbox is open.

The export event's identity covers which transactions the file holds, yet the
receipt reports only the file (its count, size and digest), never its rows.
The event this frame recorded is read back here, so the evidence check can
derive the complete event identity without the receipt carrying the rows.
"""

from __future__ import annotations

from pydantic import JsonValue

from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from cadrumo.core.config import load_settings
from cadrumo.domain.buckets.event import BucketEventObjectType, BucketEventType

from .export_evidence import LedgerExportRecordedRows


def ledger_export_recorded_rows(
    document: dict[str, JsonValue] | None, *, profile_id: str
) -> LedgerExportRecordedRows | None:
    """The row digest of the export event a ledger export frame names, or ``None`` for any other frame.

    Only the one event the receipt names is read, and only when it is a ledger
    export event of that receipt's export; whether it binds the receipt is the
    evidence check's to decide.
    """
    if document is None or document.get("command") != "ledger.export":
        return None
    result = document.get("result")
    if not isinstance(result, dict):
        return None
    event_ids = result.get("bucket_event_ids")
    export_id = result.get("export_id")
    if not isinstance(event_ids, list) or len(event_ids) != 1 or not isinstance(event_ids[0], str):
        return None
    objects = secure_object_repository_for_bucket(profile_id, load_settings())
    event = BucketEventHistoryRepository(objects=objects).load().get(event_ids[0])
    if (
        event is None
        or event.event_type is not BucketEventType.LEDGER_TRANSACTION_EXPORTED
        or event.object_type is not BucketEventObjectType.LEDGER_EXPORT
        or event.object_id != export_id
    ):
        return None
    return LedgerExportRecordedRows.model_validate(
        {key: event.payload.get(key) for key in LedgerExportRecordedRows.model_fields},
    )
