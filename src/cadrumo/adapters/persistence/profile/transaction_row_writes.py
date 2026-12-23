"""Secure-object writes composing a transaction catalogue batch: rows, deletions and figure traces.

A write that stops storing business figures a row's classification refuses
records each dropped figure in the bucket event history of the same batch;
the helpers here find such stored rows and compose that trace.

It works with :class:`Envelope`, :class:`SecureObjectRepository`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from ....domain.buckets.event import (
    BucketEvent,
    BucketEventHistoryCatalogue,
    BucketEventObjectType,
    BucketEventType,
)
from ....domain.buckets.event_repository import append_bucket_event, build_bucket_event
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.transactions.amount_keys import movement_amount_key
from ....domain.transactions.import_fingerprints import (
    derive_movement_day_key,
    existing_transaction_import_fingerprints,
)
from ....domain.transactions.ledger_links import LedgerLinkSubject, ledger_link_of
from ....domain.transactions.models import Transaction, validate_stored_transaction_json
from ....domain.transactions.repository import transaction_object_key
from ....domain.transactions.withheld_figures import (
    WITHHELD_FIGURE_COUNT_KEY,
    figures_held_without_business,
    withheld_figures_event_entries,
)
from ..storage.secure_object_namespaces import BUCKET_EVENT_HISTORY_NAMESPACE, TRANSACTION_CATALOGUE_NAMESPACE
from .bucket_event_segments import SEGMENT_KEY_PREFIX, BucketEventHistorySegment

if TYPE_CHECKING:  # pragma: no cover — import-cycle guard
    from ....core.secure_object_write import SecureObjectRoute, SecureObjectWrite
    from ..storage.sql.secure_object_records import SecureObjectDeletion
    from ..storage.sql.secure_objects import SecureObjectRepository
    from .buckets import BucketEventHistoryRepository


type FigureDrop = tuple[Mapping[str, object], datetime]
"""The business figures a write stops storing for one row, and when that write happens."""

_STORED_ROW_WRITE_ACTOR = "cadrumo.ledger.stored-row-write"
"""The actor of an event this repository records itself, for a drop no writer's event named."""

_WITHHELD_FIGURE_EVENT_PAYLOAD_VERSION = 1


def invoice_citation_lookup(bucket_id: str, invoice_id: str) -> str:
    """Return the lookup text the movements of ``bucket_id`` that cite ``invoice_id`` are found by."""
    return f"movement-citing-invoice:{bucket_id}:{invoice_id}"


def invoice_citations_built_lookup(bucket_id: str) -> str:
    """Return the lookup recording that every stored row of the bucket carries its invoice citation lookup."""
    return f"movement-citations-built:{bucket_id}"


def evidence_reference_lookup(bucket_id: str, reference: str) -> str:
    """Return the lookup text the movements of ``bucket_id`` that hold evidence ``reference`` are found by."""
    return f"movement-holding-evidence:{bucket_id}:{reference}"


def evidence_references_built_lookup(bucket_id: str) -> str:
    """Return the lookup recording that every stored row of the bucket carries its evidence reference lookups."""
    return f"movement-evidence-references-built:{bucket_id}"


def import_fingerprint_lookup(bucket_id: str, fingerprint: str) -> str:
    """Return the lookup text the movements of ``bucket_id`` a re-import would recognise by ``fingerprint`` carry."""
    return f"movement-import-fingerprint:{bucket_id}:{fingerprint}"


def movement_day_lookup(bucket_id: str, day_key: str) -> str:
    """Return the lookup text the movements of ``bucket_id`` sharing one day and amount are found by."""
    return f"movement-day-amount:{bucket_id}:{day_key}"


def import_keys_built_lookup(bucket_id: str) -> str:
    """Return the lookup recording that every stored row of the bucket carries its import and day lookups."""
    return f"movement-import-keys-built:{bucket_id}"


def movement_amount_lookup(bucket_id: str, amount_key: str) -> str:
    """Return the lookup text the movements of ``bucket_id`` moving one amount in one flow and currency are found by."""
    return f"movement-amount:{bucket_id}:{amount_key}"


def split_group_lookup(bucket_id: str, split_group_id: str) -> str:
    """Return the lookup text the rows of one split or merge group of ``bucket_id`` are found by."""
    return f"split-group:{bucket_id}:{split_group_id}"


def movement_amounts_built_lookup(bucket_id: str) -> str:
    """Return the lookup recording that every stored row of the bucket carries its amount and split-group lookups."""
    return f"movement-amounts-built:{bucket_id}"


def ledger_link_lookup(bucket_id: str, subject: LedgerLinkSubject, ref: str) -> str:
    """Return the lookup text the rows of ``bucket_id`` linked to one lease, property or position are found by."""
    return f"ledger-link:{bucket_id}:{subject.value}:{ref}"


def ledger_links_built_lookup(bucket_id: str) -> str:
    """Return the lookup recording that every stored row of the bucket carries its ledger-link lookup."""
    return f"movement-ledger-links-built:{bucket_id}"


def held_evidence_references(transaction: Transaction) -> tuple[str, ...]:
    """Return the evidence a movement holds: its purchase-invoice evidence and its attachments, each once."""
    references = (
        *(() if transaction.purchase_invoice_evidence_id is None else (transaction.purchase_invoice_evidence_id,)),
        *transaction.attachment_ids,
    )
    return tuple(dict.fromkeys(references))


def transaction_row_routes(
    bucket_id: str, transaction: Transaction, *, derived_import_fingerprint: str | None = None
) -> tuple[SecureObjectRoute, ...]:
    """Return the keyed lookups of one transaction row.

    The row is found by the invoice it cites, the evidence it holds, every
    fingerprint a re-import of its movement would carry, its day and amount,
    the amount it moves in its flow and currency, the split or merge group it
    belongs to, and the lease, property or position it is linked to, each
    without any row being decrypted. ``derived_import_fingerprint`` is the
    fingerprint a caller derived from this row's raw movement, direction and
    own account; without it the fingerprint is derived here.
    """
    from ....core.secure_object_write import SecureObjectRoute

    link = ledger_link_of(transaction)
    fingerprints = existing_transaction_import_fingerprints(transaction, derived=derived_import_fingerprint)
    lookups = (
        *(() if transaction.invoice_id is None else (invoice_citation_lookup(bucket_id, transaction.invoice_id),)),
        *(evidence_reference_lookup(bucket_id, reference) for reference in held_evidence_references(transaction)),
        *(import_fingerprint_lookup(bucket_id, fingerprint) for fingerprint in sorted(fingerprints)),
        movement_day_lookup(bucket_id, derive_movement_day_key(transaction.raw)),
        movement_amount_lookup(bucket_id, movement_amount_key(transaction)),
        *(
            ()
            if transaction.split_lineage is None
            else (split_group_lookup(bucket_id, transaction.split_lineage.split_group_id),)
        ),
        *(() if link is None else (ledger_link_lookup(bucket_id, *link),)),
    )
    return tuple(SecureObjectRoute(lookup_key=lookup, value=transaction.transaction_id) for lookup in lookups)


def transaction_row_write(
    *,
    bucket_id: str,
    transaction: Transaction,
    written_at: datetime,
    payload: bytes,
    expected_revision_id: str | None = None,
    derived_import_fingerprint: str | None = None,
) -> SecureObjectWrite:
    """The encrypted-row write of ``transaction``, optionally guarded on its expected revision.

    The row carries the keyed lookups of :func:`transaction_row_routes`, given
    ``derived_import_fingerprint`` when the caller derived it from this row.
    """
    from ....core.secure_object_write import SecureObjectWrite

    return SecureObjectWrite(
        namespace=TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        object_key=transaction_object_key(bucket_id, transaction.transaction_id),
        classification=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
        schema_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        written_at=written_at,
        payload=payload,
        expected_revision_id=expected_revision_id,
        routes=transaction_row_routes(bucket_id, transaction, derived_import_fingerprint=derived_import_fingerprint),
    )


def transaction_row_deletion(
    *, bucket_id: str, transaction_id: str, expected_revision_id: str | None = None
) -> SecureObjectDeletion:
    """The removal of one transaction row by its key digest, optionally guarded on its opened revision."""
    from ..storage.crypto.encrypted_columns import secure_object_key_digest
    from ..storage.sql.secure_object_records import SecureObjectDeletion

    return SecureObjectDeletion(
        namespace=TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        hashed_object_key=secure_object_key_digest(transaction_object_key(bucket_id, transaction_id)),
        expected_revision_id=expected_revision_id,
    )


def stored_rows_holding_figures(
    objects: SecureObjectRepository,
    *,
    bucket_id: str,
    transaction_ids: Iterable[str],
    refuse_legacy: Callable[[tuple[str, ...]], None],
    authority: GovernedFactSource,
) -> dict[str, Transaction]:
    """Return the stored rows among ``transaction_ids`` that hold figures their classification refuses.

    ``objects`` is the :class:`SecureObjectRepository` it uses.
    """
    from ..storage.crypto.encrypted_columns import secure_object_key_digest
    from ..storage.envelope.contract import Envelope

    selected = authority
    object_key_by_id = {
        transaction_id: transaction_object_key(bucket_id, transaction_id) for transaction_id in transaction_ids
    }
    if not object_key_by_id:
        return {}
    transaction_id_by_digest = {
        secure_object_key_digest(object_key): transaction_id for transaction_id, object_key in object_key_by_id.items()
    }
    holding: dict[str, Transaction] = {}
    for record in objects.load_many_current(
        TRANSACTION_CATALOGUE_NAMESPACE.namespace,
        object_key_by_id.values(),
        expected_class=TRANSACTION_CATALOGUE_NAMESPACE.sensitivity,
        current_version=TRANSACTION_CATALOGUE_NAMESPACE.schema_version,
        refuse_legacy=refuse_legacy,
    ):
        transaction_id = transaction_id_by_digest.get(bytes(record.object_key))
        if transaction_id is None:
            continue
        stored_row = validate_stored_transaction_json(
            Envelope[Transaction],
            record.payload,
            authority=selected,
        ).payload
        if figures_held_without_business(stored_row, authority=authority):
            holding[transaction_id] = stored_row
    return holding


def with_withheld_figure_trace(
    objects: SecureObjectRepository,
    *,
    bucket_id: str,
    extra_writes: tuple[SecureObjectWrite, ...],
    drops: Mapping[str, FigureDrop],
) -> tuple[SecureObjectWrite, ...]:
    """Return ``extra_writes`` with the event history recording every figure the batch stops storing.

    A row whose stored form held business figures its classification
    refuses loses them on this write. The writer's own event of that row
    normally names them already; a drop no event of this batch names gets
    an event of its own in the same batch, so no write drops a figure
    silently. The event-history write the caller composed keeps its
    revision guard; a batch without one gets one composed against the
    history as it stands, guarded on that revision.

    ``objects`` is the :class:`SecureObjectRepository` it uses.
    """
    if not drops:
        return extra_writes
    from .buckets import BucketEventHistoryRepository

    history = BucketEventHistoryRepository(objects=objects)
    position = _event_history_write_position(extra_writes)
    if position is not None and not extra_writes[position].object_key.startswith(SEGMENT_KEY_PREFIX):
        return _with_trace_in_composed_catalogue(history, bucket_id, extra_writes, position, drops)
    appended = () if position is None else _appended_events(extra_writes[position])
    named = _transactions_named_with_withheld_figures(appended)
    traced = tuple(
        _withheld_figure_event(bucket_id, transaction_id, figures, occurred_at)
        for transaction_id, (figures, occurred_at) in sorted(drops.items())
        if transaction_id not in named
    )
    if not traced:
        return extra_writes
    trace = history.append_write((*appended, *traced))
    if position is None:
        return (*extra_writes, trace)
    return (*extra_writes[:position], trace, *extra_writes[position + 1 :])


def _with_trace_in_composed_catalogue(
    history: BucketEventHistoryRepository,
    bucket_id: str,
    extra_writes: tuple[SecureObjectWrite, ...],
    position: int,
    drops: Mapping[str, FigureDrop],
) -> tuple[SecureObjectWrite, ...]:
    """Add the figure trace to a write that stores the whole history, keeping that write's revision guard."""
    stored_history, _stored_revision = history.load_revisioned()
    catalogue, expected_revision = _composed_event_history(extra_writes[position])
    named = _transactions_named_with_withheld_figures(
        event for event_id, event in catalogue.events.items() if event_id not in stored_history.events
    )
    for transaction_id, (figures, occurred_at) in sorted(drops.items()):
        if transaction_id not in named:
            catalogue = append_bucket_event(
                catalogue, _withheld_figure_event(bucket_id, transaction_id, figures, occurred_at)
            )
    trace = history.to_secure_object_write(catalogue, expected_revision_id=expected_revision)
    return (*extra_writes[:position], trace, *extra_writes[position + 1 :])


def _withheld_figure_event(
    bucket_id: str, transaction_id: str, figures: Mapping[str, object], occurred_at: datetime
) -> BucketEvent:
    """The event recording the figures a stored row loses on this write."""
    return build_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.LEDGER_TRANSACTION_UPDATED,
        occurred_at=occurred_at,
        actor=_STORED_ROW_WRITE_ACTOR,
        object_type=BucketEventObjectType.LEDGER_TRANSACTION,
        object_id=transaction_id,
        payload={"mutation_kind": "withheld_figures_dropped", **withheld_figures_event_entries(figures)},
        payload_version=_WITHHELD_FIGURE_EVENT_PAYLOAD_VERSION,
    )


def _event_history_write_position(extra_writes: tuple[SecureObjectWrite, ...]) -> int | None:
    """The index of the first bucket event-history write the caller composed, if any."""
    return next(
        (
            index
            for index, write in enumerate(extra_writes)
            if write.namespace == BUCKET_EVENT_HISTORY_NAMESPACE.namespace
        ),
        None,
    )


def _composed_event_history(composed: SecureObjectWrite) -> tuple[BucketEventHistoryCatalogue, str | None]:
    """The event history a caller's composed write carries, with that write's revision guard."""
    from ..storage.envelope.contract import Envelope

    catalogue = Envelope[BucketEventHistoryCatalogue].model_validate_json(composed.payload).payload
    return catalogue, composed.expected_revision_id


def _appended_events(composed: SecureObjectWrite) -> tuple[BucketEvent, ...]:
    """The events a caller's composed append carries."""
    from ..storage.envelope.contract import Envelope

    return tuple(Envelope[BucketEventHistorySegment].model_validate_json(composed.payload).payload.events.values())


def _transactions_named_with_withheld_figures(new_events: Iterable[BucketEvent]) -> set[str]:
    """The transactions a new ledger event of this batch already records withheld figures for."""
    return {
        event.object_id
        for event in new_events
        if event.object_type is BucketEventObjectType.LEDGER_TRANSACTION and WITHHELD_FIGURE_COUNT_KEY in event.payload
    }
