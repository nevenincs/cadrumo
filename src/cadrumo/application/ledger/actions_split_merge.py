"""Split and merge services for manual ledger transaction lineage.

Split operations load a :class:`TransactionCatalogue` through a
:class:`TransactionCatalogueRepositoryProtocol`, mark parent and child rows with
:class:`~cadrumo.domain.transactions.lineage_models.SplitLineage`, append audit events through a
:class:`BucketEventHistoryRepositoryProtocol`, and return
:class:`~cadrumo.application.ledger.models.SplitTransactionResult`. Merge operations
verify the complete child cohort and return
:class:`~cadrumo.application.ledger.models.MergeTransactionsResult`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ...core.errors.hierarchy import InternalInvariantError
from ...core.hashing import sha256_hex
from ...domain.buckets.event import BucketEvent, BucketEventType
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.currency.service import eur_at_rate
from ...domain.modelos.protocols import CalculationRevisionCatalogueRepositoryProtocol
from ...domain.modelos.work_unit_repository import WorkUnitCatalogueRepositoryProtocol
from ...domain.renta.actividad_asset.claims import current_revisions
from ...domain.transactions.classification_effects import takes_changes
from ...domain.transactions.enums import BusinessClassification, SplitRole, TransactionLifecycleState
from ...domain.transactions.errors import TransactionSplitOwnedByAssetError, TransactionValidationError
from ...domain.transactions.lineage_models import (
    SplitLineage,
    TransactionLifecycleLineageEntry,
    derive_split_group_id,
)
from ...domain.transactions.models import (
    Transaction,
    TransactionCatalogue,
)
from ...domain.transactions.raw_transaction import RawProvenance, RawTransaction, SourceFormat
from ..actividad_asset.ports import ActivityAssetHistoryRepository
from .action_ports import LedgerActionPorts
from .actions_common import (
    blocking_modelo_references,
    build_ledger_bucket_event,
    normalise_timestamp,
    raise_finalized_modelo_blocked,
    replace_transactions_and_events,
    require_actor,
    require_recordable_reason,
    require_source_command,
    require_transaction,
    resolve_bucket_event_repository,
    resolve_row_writing_transaction_repository,
    transaction_modelo_source_ids,
    withheld_figures_event_payload,
)
from .fx_value_consistency import require_consistent_fx_value
from .manual_update import command_from_patch, prepare_manual_transaction_update
from .models import (
    ManualLedgerTransactionPatch,
    MergeTransactionsResult,
    SplitChildCommand,
    SplitTransactionResult,
)
from .persistence_ports import LedgerPersistenceConflictError

SPLIT_CHILDREN_MIN = 2
"""The fewest parts a split makes: one part only restates the movement under a new id."""


@dataclass(frozen=True)
class SplitAmountProblem:
    """What is wrong with split amounts: their sum, or the part at ``index``."""

    child_sum: Decimal
    index: int | None = None
    negative: bool = False


def split_amount_problem(*, parent_amount: Decimal, amounts: tuple[Decimal, ...]) -> SplitAmountProblem | None:
    """Return the first thing wrong with these magnitudes as parts of ``parent_amount``.

    Two contracts in order (amounts are non-negative magnitudes; flow is carried by
    ``direction``, which every child inherits from the parent, so there is no sign to
    reconcile):

    * ``sum(amounts) == parent_amount`` exactly - no rounding slack; bank ledgers carry
      exact cents.
    * Every amount is above zero; a zero-amount child is a modelling error.
    """
    child_sum = sum(amounts, start=Decimal("0"))
    if child_sum != parent_amount:
        return SplitAmountProblem(child_sum=child_sum)
    for index, amount in enumerate(amounts):
        if amount <= Decimal("0"):
            return SplitAmountProblem(child_sum=child_sum, index=index, negative=amount < Decimal("0"))
    return None


def split_transaction(
    *,
    bucket_id: str,
    transaction_id: str,
    children: tuple[SplitChildCommand, ...],
    actor: str,
    source_command: str = "aeat app ledger split",
    reason: str = "",
    ports: LedgerActionPorts,
    occurred_at: datetime | None = None,
    released_asset_id: str | None = None,
) -> SplitTransactionResult:
    """Redistribute one parent transaction into N child transactions.

    Pre-conditions:

    - Parent must be in ACTIVE lifecycle state.
    - Parent must not be referenced by a finalized modelo calculation.
    - Parent must not be the acquisition of an activity asset, except the one
      asset ``released_asset_id`` names, which its own form moves onto a part.
    - At least two children must be supplied.
    - Sum of child amounts equals the parent amount exactly (no rounding).
    - Child amounts are non-negative magnitudes; direction is inherited
      from the parent (the builder copies ``parent.direction``).

    Effect:

    - Parent transitions ACTIVE -> SPLIT and gains
      ``split_lineage`` with role=PARENT and the child ids as siblings.
    - Each child is persisted as ACTIVE with
      ``split_lineage`` role=CHILD and (parent + other-child) ids as siblings.
    - Children inherit currency, direction, and (by default)
      counterparty / booked_date / value_date from the parent.
    - Children default to ``BusinessClassification.NOT_YET_PROCESSED``
      to force conscious tax treatment per row; classification, evidence,
      and attachment links are NOT auto-cloned. The parent's IVA deduction
      kind is: it says what the purchase was, which each part still is, and
      a part classified later without it would leave the 303 unable to deduct.
    - A single ``LEDGER_TRANSACTION_SPLIT`` event is emitted, anchored on
      the parent transaction id so ``for_object(parent_id)`` returns the
      whole lineage chain in chronological order.
    - Catalogue + event are persisted atomically.

    Returns a :class:`~cadrumo.application.ledger.models.SplitTransactionResult`.
    """
    now = normalise_timestamp(occurred_at)
    trimmed_actor = require_actor(actor, operation="ledger split")
    require_recordable_reason(reason, operation="ledger split")
    trimmed_source_command = require_source_command(source_command, operation="ledger split")
    require_splittable_child_count(bucket_id=bucket_id, transaction_id=transaction_id, children=children)
    repository = resolve_row_writing_transaction_repository(
        bucket_id=bucket_id,
        repository=ports.transaction_repository,
    )
    event_repository = resolve_bucket_event_repository(bucket_id=bucket_id, repository=ports.bucket_event_repository)
    catalogue = repository.load_by_ids((transaction_id,), operation=ports.operation)
    parent_after, final_children, event, split_group_id, child_ids = _build_split_state(
        catalogue=catalogue,
        bucket_id=bucket_id,
        transaction_id=transaction_id,
        children=children,
        actor=trimmed_actor,
        source_command=trimmed_source_command,
        reason=reason,
        now=now,
        work_unit_repository=ports.work_unit_repository,
        calculation_repository=ports.calculation_repository,
        activity_asset_history=ports.activity_asset_history,
        released_asset_id=released_asset_id,
        operation=ports.operation,
    )

    replace_transactions_and_events(
        transaction_repository=repository,
        event_repository=event_repository,
        opened=(require_transaction(catalogue, transaction_id),),
        written=(parent_after, *final_children),
        events=(event,),
        operation=ports.operation,
    )

    return SplitTransactionResult(
        bucket_id=bucket_id,
        parent_transaction_id=parent_after.transaction_id,
        split_group_id=split_group_id,
        child_transaction_ids=child_ids,
        parent_transaction=parent_after,
        child_transactions=final_children,
        bucket_event_id=event.event_id,
    )


def _split_identity(
    parent: Transaction,
    children: tuple[SplitChildCommand, ...],
) -> tuple[tuple[Decimal, ...], str]:
    """Derive the ordered child inputs and content-addressed split group."""
    child_amounts = tuple(child.amount for child in children)
    child_narratives = tuple(child.description for child in children)
    split_group_id = derive_split_group_id(
        parent_transaction_id=parent.transaction_id,
        child_amounts=child_amounts,
        child_narratives=child_narratives,
    )
    return child_amounts, split_group_id


def build_initial_split_children(
    *,
    parent: Transaction,
    children: tuple[SplitChildCommand, ...],
    occurred_at: datetime,
    actor: str,
    source_command: str,
) -> tuple[Transaction, ...]:
    """Build child rows before their cross-referencing lineage is attached."""
    return tuple(
        _build_split_child_transaction(
            parent=parent,
            child=child,
            index=index,
            occurred_at=occurred_at,
            actor=actor,
            source_command=source_command,
        )
        for index, child in enumerate(children)
    )


def require_unique_split_child_ids(children: tuple[Transaction, ...]) -> tuple[str, ...]:
    """Return child IDs, refusing a content-addressed collision in the cohort."""
    child_ids = tuple(transaction.transaction_id for transaction in children)
    if len(set(child_ids)) != len(child_ids):
        raise TransactionValidationError(
            "ledger split produced duplicate child transaction ids; "
            "vary amount, description, value_date, or counterparty between siblings",
            context={"child_ids": child_ids},
        )
    return child_ids


def _build_split_parent_transition(
    *,
    parent: Transaction,
    split_group_id: str,
    child_ids: tuple[str, ...],
    actor: str,
    source_command: str,
    reason: str,
    now: datetime,
) -> Transaction:
    """Mark the parent as split and append its lifecycle transition."""
    parent_lineage = SplitLineage(
        split_group_id=split_group_id,
        role=SplitRole.PARENT,
        sibling_transaction_ids=child_ids,
    )
    parent_transition = TransactionLifecycleLineageEntry(
        previous_state=parent.lifecycle_state,
        state=TransactionLifecycleState.SPLIT,
        actor=actor,
        source_command=source_command,
        changed_at=now,
        reason=reason.strip() or "split",
    )
    return parent.model_copy(
        update={
            "lifecycle_state": TransactionLifecycleState.SPLIT,
            "lifecycle_lineage": (*parent.lifecycle_lineage, parent_transition),
            "split_lineage": parent_lineage,
            # D6: splitting the parent is a mutating edit; re-stamp modified_at.
            "modified_at": now,
        },
    )


def _build_final_split_children(
    *,
    parent: Transaction,
    initial_children: tuple[Transaction, ...],
    split_group_id: str,
    child_ids: tuple[str, ...],
    child_eur_values: tuple[Decimal, ...] | None,
) -> tuple[Transaction, ...]:
    """Attach reciprocal child lineage and inherited FX values."""
    return tuple(
        transaction.model_copy(
            update={
                "split_lineage": SplitLineage(
                    split_group_id=split_group_id,
                    role=SplitRole.CHILD,
                    sibling_transaction_ids=(
                        parent.transaction_id,
                        *(other for other in child_ids if other != transaction.transaction_id),
                    ),
                ),
                "fx_rate": parent.fx_rate,
                "value_in_eur": None if child_eur_values is None else child_eur_values[index],
            },
        )
        for index, transaction in enumerate(initial_children)
    )


def _build_split_event(
    *,
    bucket_id: str,
    parent: Transaction,
    split_group_id: str,
    child_ids: tuple[str, ...],
    actor: str,
    source_command: str,
    reason: str,
    now: datetime,
) -> BucketEvent:
    """Build the single audit event anchoring the split lineage."""
    return build_ledger_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.LEDGER_TRANSACTION_SPLIT,
        occurred_at=now,
        actor=actor,
        object_id=parent.transaction_id,
        payload={
            "source_command": source_command,
            "reason": reason.strip(),
            "split_group_id": split_group_id,
            "parent_transaction_id": parent.transaction_id,
            # A count, never the joined child ids. A payload value is capped at
            # 500 characters and a transaction id is a 64-char SHA-256 digest,
            # so eight children joined on commas is 519 and a split into eight
            # or more could not construct the event recording it — the same
            # arithmetic that broke transaction removal at eight attachments.
            # Nothing is lost: every child carries this split_group_id as a
            # required field, and the group id is in this payload, so the cohort
            # is recoverable from the transaction catalogue.
            "child_count": str(len(child_ids)),
        },
    )


def _build_split_state(
    *,
    catalogue: TransactionCatalogue,
    bucket_id: str,
    transaction_id: str,
    children: tuple[SplitChildCommand, ...],
    actor: str,
    source_command: str,
    reason: str,
    now: datetime,
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    activity_asset_history: ActivityAssetHistoryRepository | None,
    released_asset_id: str | None,
    operation: PinnedAuthorityOperation,
) -> tuple[Transaction, tuple[Transaction, ...], BucketEvent, str, tuple[str, ...]]:
    """Build the parent transition, child rows, and split event in memory.

    Resolves and guards the parent, validates the child amounts, and returns the
    ``(parent_after, final_children, split_event, split_group_id, child_ids)``
    tuple without persisting anything. Both :func:`split_transaction` and the
    atomic evidence-driven classified split reuse this builder so the split shape
    is defined once.
    """
    parent = resolve_active_split_parent(catalogue, bucket_id=bucket_id, transaction_id=transaction_id)
    _reject_split_with_finalized_modelo_blockers(
        parent=parent,
        bucket_id=bucket_id,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        operation=operation,
    )
    _reject_split_of_asset_acquisition(
        parent=parent,
        activity_asset_history=activity_asset_history,
        released_asset_id=released_asset_id,
    )
    validate_split_child_amounts(parent_amount=parent.raw.amount, children=children)

    child_amounts, split_group_id = _split_identity(parent, children)
    child_transactions_initial = build_initial_split_children(
        parent=parent,
        children=children,
        occurred_at=now,
        actor=actor,
        source_command=source_command,
    )
    child_ids = require_unique_split_child_ids(child_transactions_initial)
    parent_after = _build_split_parent_transition(
        parent=parent,
        split_group_id=split_group_id,
        child_ids=child_ids,
        actor=actor,
        source_command=source_command,
        reason=reason,
        now=now,
    )
    child_eur_values = split_child_eur_values(parent=parent, child_amounts=child_amounts)
    final_children = _build_final_split_children(
        parent=parent,
        initial_children=child_transactions_initial,
        split_group_id=split_group_id,
        child_ids=child_ids,
        child_eur_values=child_eur_values,
    )
    _require_split_preserves_eur_total(parent=parent, children=final_children)
    _require_split_children_valid(final_children)
    event = _build_split_event(
        bucket_id=bucket_id,
        parent=parent,
        split_group_id=split_group_id,
        child_ids=child_ids,
        actor=actor,
        source_command=source_command,
        reason=reason,
        now=now,
    )
    return parent_after, final_children, event, split_group_id, child_ids


def split_transaction_with_classified_children(
    *,
    bucket_id: str,
    transaction_id: str,
    children: tuple[SplitChildCommand, ...],
    child_classifications: tuple[ManualLedgerTransactionPatch, ...],
    classified_by: str,
    actor: str,
    source_command: str,
    reason: str = "",
    ports: LedgerActionPorts,
    occurred_at: datetime | None = None,
    expected_current: Transaction | None = None,
    released_asset_id: str | None = None,
) -> SplitTransactionResult:
    """Split a parent and persist fully-classified children in ONE transaction.

    This is the atomic evidence-driven split writer. It builds the parent
    transition, every child, each child's inherited validated evidence link and
    provenance, its classification and registry-derived IVA substrate, and every
    audit event entirely in memory, then persists the whole set with a single
    catalogue-and-events save. No generic field patch is issued after the split,
    so there is no intermediate state in which a child exists split but
    unclassified or evidence-less. Any child evidence-validation or build failure
    raises before the save, leaving the parent ACTIVE and no child, catalogue
    entry, or event persisted.

    ``child_classifications`` is one
    :class:`~cadrumo.application.ledger.models.ManualLedgerTransactionPatch` per child (in
    the same order as ``children``) carrying the classification, IVA substrate, and
    inherited evidence to stamp on that child. ``classified_by`` is the shared
    provenance stamp (e.g. an ``llm:<model>`` label).

    Returns a :class:`~cadrumo.application.ledger.models.SplitTransactionResult` whose
    ``child_transactions`` are the classified, evidence-bearing children.
    """
    now = normalise_timestamp(occurred_at)
    trimmed_actor = require_actor(actor, operation="ledger classified split")
    require_recordable_reason(reason, operation="ledger classified split")
    trimmed_source_command = require_source_command(source_command, operation="ledger classified split")
    require_splittable_child_count(bucket_id=bucket_id, transaction_id=transaction_id, children=children)
    if len(children) != len(child_classifications):
        raise TransactionValidationError(
            "each split child must carry exactly one classification patch",
            context={"children": len(children), "classifications": len(child_classifications)},
        )
    repository = resolve_row_writing_transaction_repository(
        bucket_id=bucket_id,
        repository=ports.transaction_repository,
    )
    event_repository = resolve_bucket_event_repository(bucket_id=bucket_id, repository=ports.bucket_event_repository)
    catalogue = repository.load_by_ids((transaction_id,), operation=ports.operation)

    if expected_current is not None and require_transaction(catalogue, transaction_id) != expected_current:
        raise LedgerPersistenceConflictError(
            "transaction changed since it was reviewed; obtain a new review before splitting",
            context={"transaction_id": transaction_id},
        )

    parent_after, bare_children, split_event, split_group_id, child_ids = _build_split_state(
        catalogue=catalogue,
        bucket_id=bucket_id,
        transaction_id=transaction_id,
        children=children,
        actor=trimmed_actor,
        source_command=trimmed_source_command,
        reason=reason,
        now=now,
        work_unit_repository=ports.work_unit_repository,
        calculation_repository=ports.calculation_repository,
        activity_asset_history=ports.activity_asset_history,
        released_asset_id=released_asset_id,
        operation=ports.operation,
    )

    classified_children: list[Transaction] = []
    child_events: list[BucketEvent] = []
    for bare_child, patch in zip(bare_children, child_classifications, strict=True):
        command = command_from_patch(
            bucket_id=bucket_id,
            current=bare_child,
            patch=patch,
            actor=trimmed_actor,
            source_command=trimmed_source_command,
            classified_by_override=classified_by,
            operation=ports.operation,
        )
        prepared = prepare_manual_transaction_update(
            current=bare_child,
            command=command,
            previous_transaction_id=bare_child.transaction_id,
            now=now,
            ports=ports,
            decides_classification=True,
        )
        if prepared is None:
            classified_children.append(bare_child)
            continue
        replacement, events = prepared
        # A child's transaction_id is content-addressed over its RAW movement only.
        # A classification patch must therefore never change it; if a caller ever
        # passes a raw field (amount/date/counterparty), the replacement would land
        # under a new id while siblings, lineage, and the result still name the
        # stale id — a silently corrupted split group. Refuse rather than persist it.
        if replacement.transaction_id != bare_child.transaction_id:
            raise TransactionValidationError(
                "split child classification changed its transaction id; a per-child "
                "classification patch must not alter raw movement fields "
                "(amount, currency, dates, counterparty, description)",
                context={
                    "expected_transaction_id": bare_child.transaction_id,
                    "produced_transaction_id": replacement.transaction_id,
                },
            )
        # prepare_manual_transaction_update rebuilds the row from the command and
        # does not carry split_lineage; restore the child's lineage so the split
        # group linkage survives the classification in the same atomic write.
        classified_children.append(replacement.model_copy(update={"split_lineage": bare_child.split_lineage}))
        child_events.extend(events)

    replace_transactions_and_events(
        transaction_repository=repository,
        event_repository=event_repository,
        opened=(require_transaction(catalogue, transaction_id),),
        written=(parent_after, *classified_children),
        events=(split_event, *child_events),
        operation=ports.operation,
    )

    return SplitTransactionResult(
        bucket_id=bucket_id,
        parent_transaction_id=parent_after.transaction_id,
        split_group_id=split_group_id,
        child_transaction_ids=child_ids,
        parent_transaction=parent_after,
        child_transactions=tuple(classified_children),
        bucket_event_id=split_event.event_id,
    )


def resolve_active_split_parent(
    catalogue: TransactionCatalogue,
    *,
    bucket_id: str,
    transaction_id: str,
) -> Transaction:
    """Load the split-parent transaction and assert it is currently ACTIVE.

    Only ACTIVE transactions can be split - splitting a SPLIT or
    ARCHIVED row would corrupt the lifecycle chain. The state
    refusal carries the actual lifecycle state in its context so an
    operator can diagnose why the split is blocked.

    ``catalogue`` is a :class:`TransactionCatalogue`.
    """
    parent = require_transaction(catalogue, transaction_id)
    if not takes_changes(parent.lifecycle_state):
        raise TransactionValidationError(
            "only active ledger transactions can be split",
            context={
                "bucket_id": bucket_id,
                "transaction_id": transaction_id,
                "lifecycle_state": parent.lifecycle_state.value,
            },
        )
    return parent


def _reject_split_with_finalized_modelo_blockers(
    *,
    parent: Transaction,
    bucket_id: str,
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    """Refuse the split if any finalized modelo calculation references the parent.

    The blocking-references probe walks the work-unit + calculation
    catalogues for any verified-complete or filed revision whose
    source-transaction set contains the parent (or any synthetic
    successor). A non-empty blocker list maps directly to the
    operator-facing "transaction frozen by filed modelo" error.
    """
    transaction_ids = transaction_modelo_source_ids(parent)
    blockers = blocking_modelo_references(
        bucket_id=bucket_id,
        transaction_ids=transaction_ids,
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        operation=operation,
    )
    if blockers:
        raise_finalized_modelo_blocked(
            operation="ledger split",
            transaction_ids=transaction_ids,
            blockers=blockers,
        )


def _reject_split_of_asset_acquisition(
    *,
    parent: Transaction,
    activity_asset_history: ActivityAssetHistoryRepository | None,
    released_asset_id: str | None,
) -> None:
    """Refuse a split of a payment an activity asset names as its acquisition.

    The asset would keep naming the split row, whose amount the ledger no longer
    holds as one movement. Only the asset's own form splits such a payment: it names
    the asset in ``released_asset_id`` and moves it onto its part in the same flow.
    """
    if activity_asset_history is None:
        raise InternalInvariantError(
            "a ledger split needs the activity-asset register to know which payments an asset owns"
        )
    history = activity_asset_history.load()
    owners = tuple(
        asset_id
        for asset_id, revision in sorted(current_revisions(history.revisions).items())
        if parent.transaction_id in revision.acquisition_transaction_ids and asset_id != released_asset_id
    )
    if not owners:
        return
    descriptors = {asset_id: history.current_descriptor(asset_id) for asset_id in owners}
    names = [asset_id if descriptor is None else descriptor.facts.name for asset_id, descriptor in descriptors.items()]
    raise TransactionSplitOwnedByAssetError(
        "ledger split refused because an activity asset names the transaction as its acquisition",
        context={
            "transaction_id": parent.transaction_id,
            "asset_ids": ",".join(owners),
            "asset": ", ".join(names),
        },
    )


def require_splittable_child_count(
    *,
    bucket_id: str,
    transaction_id: str,
    children: tuple[SplitChildCommand, ...],
) -> None:
    """Refuse a split that does not divide the parent into at least two rows.

    Fewer than two children is not a split: one child reproduces the parent
    under a new id and marks the original SPLIT, leaving a lineage group whose
    only member restates what it came from.

    Checked here rather than inside :func:`_build_split_state` even though the
    builder owns every other child-shape rule, because this one is answerable
    from the caller's own arguments. Deferring it would make an operator pay an
    encrypted-storage load, and would let a missing-parent or finalized-revision
    refusal answer first when the count is the thing they can actually fix.

    Raises:
        TransactionValidationError: When fewer than two children are supplied.
    """
    if len(children) < SPLIT_CHILDREN_MIN:
        raise TransactionValidationError(
            "ledger split requires at least two children",
            context={"bucket_id": bucket_id, "transaction_id": transaction_id, "child_count": len(children)},
        )


def split_child_eur_values(
    *,
    parent: Transaction,
    child_amounts: tuple[Decimal, ...],
) -> tuple[Decimal, ...] | None:
    """Re-derive each child's EUR value from the PARENT's rate.

    Splitting copied the parent's currency but not its conversion, so every
    child of a converted foreign parent came out foreign-with-no-conversion.
    Downstream that is not a rounding difference: the aggregation gates refuse
    such a row outright, and the money roll-up now excludes it, so a split
    silently removed the parent's value from every euro-denominated view of
    the ledger.

    The rate is taken VERBATIM rather than back-solved per child. The relation
    is multiplicative -- ``amount * fx_rate = value_in_eur`` -- and
    ``effective_eur_taxable_base`` multiplies each child's OWN base by that
    child's rate, so giving a child a rate fitted to its rounded EUR value
    would break ``gross == base + iva`` once re-expressed in euros. One rate,
    applied to each child's amount, keeps every derived euro figure consistent.

    The last child by index absorbs the residual. Rounding each child
    independently cannot be relied on to re-sum to the parent's stored total,
    and that total is the figure the filing already asserts, so the cents that
    rounding cannot place go to one child rather than being lost. Returns
    ``None`` for an unconverted parent, which has no conversion to distribute.
    """
    if parent.fx_rate is None or parent.value_in_eur is None:
        return None
    rounded = [eur_at_rate(amount, parent.fx_rate) for amount in child_amounts]
    rounded[-1] = parent.value_in_eur - sum(rounded[:-1], start=Decimal("0"))
    return tuple(rounded)


def _require_split_preserves_eur_total(
    *,
    parent: Transaction,
    children: tuple[Transaction, ...],
) -> None:
    """Refuse a split whose children do not re-sum to the parent's EUR value.

    The construction above already makes this hold arithmetically, so this
    catches a future change that breaks it -- most plausibly a reordering that
    pairs a child with another child's derived value. A split that quietly
    changed the euro total would be indistinguishable from a correct one at
    every later surface, which is why it is refused here rather than trusted.
    """
    if parent.value_in_eur is None:
        return
    total = sum((child.value_in_eur or Decimal("0") for child in children), start=Decimal("0"))
    if total != parent.value_in_eur:
        raise TransactionValidationError(
            "ledger split children must re-sum to the parent's EUR value exactly",
            context={
                "parent_transaction_id": parent.transaction_id,
                "parent_value_in_eur": str(parent.value_in_eur),
                "child_value_total": str(total),
            },
        )


def _require_split_children_valid(children: tuple[Transaction, ...]) -> None:
    """Refuse a split child whose inherited conversion fails the checks a new row meets.

    Attaching lineage and the inherited rate through ``model_copy`` bypasses the
    model's own validators and the write-boundary rate check, so a residual that
    the last child absorbs could land negative or far from ``amount * fx_rate``
    and be stored as a valid row. The total is preserved by construction, so the
    refusal is the only honest outcome: the cent distribution cannot be repaired
    here without changing the rounding every valid split relies on.
    """
    for index, child in enumerate(children):
        if child.value_in_eur is not None and child.value_in_eur < Decimal("0"):
            raise TransactionValidationError(
                "ledger split would leave a child with a negative EUR value; "
                "the parent's converted total cannot be distributed across these amounts",
                context={"child_index": index, "child_value_in_eur": str(child.value_in_eur)},
            )
        require_consistent_fx_value(child)
        Transaction.model_validate(child.model_dump())


def validate_split_child_amounts(
    *,
    parent_amount: Decimal,
    children: tuple[SplitChildCommand, ...],
) -> None:
    """Refuse magnitudes :func:`split_amount_problem` finds wrong as parts of the parent."""
    problem = split_amount_problem(parent_amount=parent_amount, amounts=tuple(child.amount for child in children))
    if problem is None:
        return
    if problem.index is None:
        raise TransactionValidationError(
            "ledger split child amounts must sum to the parent amount exactly",
            context={
                "parent_amount": str(parent_amount),
                "child_sum": str(problem.child_sum),
                "child_amounts": tuple(str(child.amount) for child in children),
            },
        )
    if problem.negative:
        raise TransactionValidationError(
            "ledger split child amount must be a non-negative magnitude; children inherit the parent's direction",
            context={"child_index": problem.index, "child_amount": str(children[problem.index].amount)},
        )
    raise TransactionValidationError(
        "ledger split child amount must not be zero",
        context={"child_index": problem.index},
    )


def _build_split_child_transaction(
    *,
    parent: Transaction,
    child: SplitChildCommand,
    index: int,
    occurred_at: datetime,
    actor: str,
    source_command: str,
) -> Transaction:
    """Build one child Transaction.

    ``split_lineage`` is filled in by the caller once all child ids are
    known so siblings can reference each other.
    """
    parent_raw = parent.raw
    provider_transaction_id = f"split:{parent.transaction_id}:{index:04d}"
    raw_child = RawTransaction(
        provider_transaction_id=provider_transaction_id,
        booked_date=child.booked_date or parent_raw.booked_date,
        value_date=child.value_date if child.value_date is not None else parent_raw.value_date,
        amount=child.amount,
        currency=parent_raw.currency,
        counterparty=child.counterparty if child.counterparty is not None else parent_raw.counterparty,
        description=child.description,
        provenance=RawProvenance(
            source_path=Path.cwd() / ".cadrumo-ledger-split",
            source_sha256=sha256_hex(f"split:{parent.transaction_id}:{index}".encode()),
            source_row_index=index + 1,
            source_format=SourceFormat.MANUAL,
            ingested_at=occurred_at,
            provider_name="ledger-split",
        ),
        raw_fields={"parent_transaction_id": parent.transaction_id, "split_index": str(index)},
        # A part is still the statement's movement, so it keeps the reference the statement printed.
        statement_reference=parent_raw.statement_reference,
    )
    return Transaction.model_validate(
        {
            "raw": raw_child,
            "direction": parent.direction,
            "operation_date": parent.operation_date,
            "accrual_date": parent.accrual_date,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": parent.source_jurisdiction,
            "group_label": parent.group_label,
            "own_account_id": parent.own_account_id,
            "created_by": actor,
            "source_command": source_command,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "notes": "",
            "deduction_fact_kind": parent.deduction_fact_kind,
            # D6: a split child is a freshly-created row.
            "created_at": occurred_at,
            "modified_at": occurred_at,
        },
    )


def merge_transactions(
    *,
    bucket_id: str,
    child_transaction_ids: tuple[str, ...],
    actor: str,
    source_command: str = "aeat app ledger merge",
    reason: str = "",
    ports: LedgerActionPorts,
    occurred_at: datetime | None = None,
) -> MergeTransactionsResult:
    """Re-merge a complete cohort of split children into a fresh transaction.

    Returns a :class:`~cadrumo.application.ledger.models.MergeTransactionsResult`.

    Pre-conditions:

    - At least two child ids supplied.
    - All children exist in the catalogue.
    - All children share the same ``split_group_id``.
    - All children are currently ACTIVE.
    - The parent recorded in each child's lineage is in SPLIT state.
    - The cohort is complete - the children supplied must equal the
      parent's recorded sibling set (no partial re-merge).
    - Neither the parent nor any child is referenced by a finalized
      modelo calculation.

    Effect:

    - Children transition ACTIVE -> ARCHIVED with a lifecycle lineage
      entry recording the merge.
    - Parent transitions SPLIT -> ARCHIVED with its lifecycle lineage
      extended; the parent's split_lineage role=PARENT is preserved
      for audit so the chain is reconstructable.
    - A fresh transaction is persisted with a content-addressed id
      derived from a synthesized ``merged:{split_group_id}`` provider
      key plus the parent's amount / narrative / value_date, and
      ``split_lineage`` role=MERGED carrying the merged child ids.
    - One ``LEDGER_TRANSACTION_MERGED`` event is emitted, anchored on
      the parent transaction id so ``for_object(parent_id)`` returns
      the entire split + merge chain in chronological order.
    - Catalogue + event are persisted atomically.
    """
    now = normalise_timestamp(occurred_at)
    trimmed_actor = require_actor(actor, operation="ledger merge")
    require_recordable_reason(reason, operation="ledger merge")
    trimmed_source_command = require_source_command(source_command, operation="ledger merge")
    if len(child_transaction_ids) < 2:
        raise TransactionValidationError(
            "ledger merge requires at least two child transactions",
            context={"bucket_id": bucket_id, "child_count": len(child_transaction_ids)},
        )
    if len(set(child_transaction_ids)) != len(child_transaction_ids):
        raise TransactionValidationError(
            "ledger merge child ids must be unique",
            context={"bucket_id": bucket_id, "child_transaction_ids": tuple(child_transaction_ids)},
        )

    repository = resolve_row_writing_transaction_repository(
        bucket_id=bucket_id,
        repository=ports.transaction_repository,
    )
    event_repository = resolve_bucket_event_repository(bucket_id=bucket_id, repository=ports.bucket_event_repository)
    named = repository.load_by_ids(child_transaction_ids, operation=ports.operation)

    children = tuple(require_transaction(named, child_id) for child_id in child_transaction_ids)
    split_group_id = _resolve_merge_split_group(
        children=children,
        bucket_id=bucket_id,
        child_transaction_ids=child_transaction_ids,
    )
    group_ids = repository.transaction_ids_in_split_groups((split_group_id,), operation=ports.operation)[split_group_id]
    group = repository.load_by_ids(group_ids, operation=ports.operation)
    parent = _resolve_merge_parent(
        catalogue=group,
        bucket_id=bucket_id,
        split_group_id=split_group_id,
        child_transaction_ids=child_transaction_ids,
    )

    _reject_merge_with_finalized_modelo_blockers(
        bucket_id=bucket_id,
        members=(parent, *children),
        work_unit_repository=ports.work_unit_repository,
        calculation_repository=ports.calculation_repository,
        operation=ports.operation,
    )

    sorted_child_ids = tuple(sorted(child_transaction_ids))
    merged_transaction = build_merged_transaction(
        parent=parent,
        split_group_id=split_group_id,
        sorted_child_ids=sorted_child_ids,
        occurred_at=now,
        actor=trimmed_actor,
        source_command=trimmed_source_command,
    )
    if (
        merged_transaction.transaction_id
        in repository.load_by_ids((merged_transaction.transaction_id,), operation=ports.operation).transactions
    ):
        raise TransactionValidationError(
            "ledger merge produced an id that already exists in the catalogue",
            context={"merged_transaction_id": merged_transaction.transaction_id},
        )

    parent_after, archived_children = _archive_merge_members(
        parent=parent,
        children=children,
        actor=trimmed_actor,
        source_command=trimmed_source_command,
        changed_at=now,
        reason=reason,
    )

    event = _build_merge_event(
        bucket_id=bucket_id,
        actor=trimmed_actor,
        source_command=trimmed_source_command,
        occurred_at=now,
        reason=reason,
        split_group_id=split_group_id,
        parent=parent,
        merged_transaction=merged_transaction,
        sorted_child_ids=sorted_child_ids,
    )

    # Every row read is opened, so a concurrent change to the parent, a child or
    # another member of the group refuses the write. A parent row appearing in
    # the group after this read is not guarded: the group id is derived from the
    # parent's own id, so no other row can be split into the same group.
    opened = {**group.transactions, **{child.transaction_id: child for child in children}}
    written = {**opened, parent_after.transaction_id: parent_after}
    for archived_child in archived_children:
        written[archived_child.transaction_id] = archived_child
    written[merged_transaction.transaction_id] = merged_transaction

    replace_transactions_and_events(
        transaction_repository=repository,
        event_repository=event_repository,
        opened=tuple(opened.values()),
        written=tuple(written.values()),
        events=(event,),
        operation=ports.operation,
    )

    return MergeTransactionsResult(
        bucket_id=bucket_id,
        split_group_id=split_group_id,
        parent_transaction_id=parent.transaction_id,
        merged_transaction_id=merged_transaction.transaction_id,
        source_child_ids=sorted_child_ids,
        merged_transaction=merged_transaction,
        parent_transaction=parent_after,
        bucket_event_id=event.event_id,
    )


def _reject_merge_with_finalized_modelo_blockers(
    *,
    bucket_id: str,
    members: tuple[Transaction, ...],
    work_unit_repository: WorkUnitCatalogueRepositoryProtocol,
    calculation_repository: CalculationRevisionCatalogueRepositoryProtocol,
    operation: PinnedAuthorityOperation,
) -> None:
    blocking_pool: list[str] = []
    for member in members:
        blocking_pool.extend(transaction_modelo_source_ids(member))
    blockers = blocking_modelo_references(
        bucket_id=bucket_id,
        transaction_ids=tuple(blocking_pool),
        work_unit_repository=work_unit_repository,
        calculation_repository=calculation_repository,
        operation=operation,
    )
    if blockers:
        raise_finalized_modelo_blocked(
            operation="ledger merge",
            transaction_ids=tuple(blocking_pool),
            blockers=blockers,
        )


def build_merged_transaction(
    *,
    parent: Transaction,
    split_group_id: str,
    sorted_child_ids: tuple[str, ...],
    occurred_at: datetime,
    actor: str,
    source_command: str,
) -> Transaction:
    """Build the merged transaction that rejoins the children of a split group."""
    # Its content-addressed id varies from the parent's because the
    # synthesized provider_id is unique.
    parent_raw = parent.raw
    merged_provider_id = f"merged:{split_group_id}"
    merged_raw = RawTransaction(
        provider_transaction_id=merged_provider_id,
        booked_date=parent_raw.booked_date,
        value_date=parent_raw.value_date,
        amount=parent_raw.amount,
        currency=parent_raw.currency,
        counterparty=parent_raw.counterparty,
        description=parent_raw.description,
        provenance=RawProvenance(
            source_path=Path.cwd() / ".cadrumo-ledger-merge",
            source_sha256=sha256_hex(merged_provider_id.encode("utf-8")),
            source_row_index=1,
            source_format=SourceFormat.MANUAL,
            ingested_at=occurred_at,
            provider_name="ledger-merge",
        ),
        raw_fields={
            "parent_transaction_id": parent.transaction_id,
            "split_group_id": split_group_id,
            "merged_child_count": str(len(sorted_child_ids)),
        },
        statement_reference=parent_raw.statement_reference,
    )
    return Transaction.model_validate(
        {
            "raw": merged_raw,
            "direction": parent.direction,
            "operation_date": parent.operation_date,
            "accrual_date": parent.accrual_date,
            "business_classification": BusinessClassification.NOT_YET_PROCESSED,
            "source_jurisdiction": parent.source_jurisdiction,
            "group_label": parent.group_label,
            "own_account_id": parent.own_account_id,
            "created_by": actor,
            "source_command": source_command,
            "lifecycle_state": TransactionLifecycleState.ACTIVE,
            "split_lineage": SplitLineage(
                split_group_id=split_group_id,
                role=SplitRole.MERGED,
                sibling_transaction_ids=sorted_child_ids,
            ),
            "notes": "",
            # The merged row restates the parent's money exactly -- ``merged_raw``
            # copies its amount and currency verbatim -- so the parent's foreign
            # conversion still describes it and there is nothing to re-derive.
            # Dropping it would leave a row with a foreign currency and no euro
            # value, and ``summarize_manual_transactions`` counts such a row at
            # its face number: a merged 1000 USD parent would re-enter the totals
            # as 1000 EUR, with the parent archived and the figure gone from the
            # active catalogue.
            "fx_rate": parent.fx_rate,
            "value_in_eur": parent.value_in_eur,
            # D6: the merged transaction is a freshly-created row.
            "created_at": occurred_at,
            "modified_at": occurred_at,
        },
    )


def _archive_merge_members(
    *,
    parent: Transaction,
    children: tuple[Transaction, ...],
    actor: str,
    source_command: str,
    changed_at: datetime,
    reason: str,
) -> tuple[Transaction, tuple[Transaction, ...]]:
    transition_reason = reason.strip() or "merge"
    archived_children: list[Transaction] = []
    for child in children:
        transition = TransactionLifecycleLineageEntry(
            previous_state=child.lifecycle_state,
            state=TransactionLifecycleState.ARCHIVED,
            actor=actor,
            source_command=source_command,
            changed_at=changed_at,
            reason=transition_reason,
        )
        archived_children.append(
            child.model_copy(
                update={
                    "lifecycle_state": TransactionLifecycleState.ARCHIVED,
                    "lifecycle_lineage": (*child.lifecycle_lineage, transition),
                    # D6: archiving a child on merge is a mutating edit.
                    "modified_at": changed_at,
                },
            ),
        )

    parent_transition = TransactionLifecycleLineageEntry(
        previous_state=parent.lifecycle_state,
        state=TransactionLifecycleState.ARCHIVED,
        actor=actor,
        source_command=source_command,
        changed_at=changed_at,
        reason=transition_reason,
    )
    parent_after = parent.model_copy(
        update={
            "lifecycle_state": TransactionLifecycleState.ARCHIVED,
            "lifecycle_lineage": (*parent.lifecycle_lineage, parent_transition),
            # D6: archiving the parent on merge is a mutating edit.
            "modified_at": changed_at,
        },
    )
    return parent_after, tuple(archived_children)


def _build_merge_event(
    *,
    bucket_id: str,
    actor: str,
    source_command: str,
    occurred_at: datetime,
    reason: str,
    split_group_id: str,
    parent: Transaction,
    merged_transaction: Transaction,
    sorted_child_ids: tuple[str, ...],
) -> BucketEvent:
    return build_ledger_bucket_event(
        bucket_id=bucket_id,
        event_type=BucketEventType.LEDGER_TRANSACTION_MERGED,
        occurred_at=occurred_at,
        actor=actor,
        object_id=parent.transaction_id,
        payload={
            "source_command": source_command,
            "reason": reason.strip(),
            "split_group_id": split_group_id,
            "parent_transaction_id": parent.transaction_id,
            "merged_transaction_id": merged_transaction.transaction_id,
            # A count, never the joined source ids, for the reason given on the
            # split event above: eight 64-char ids joined is 519 characters
            # against a 500-character payload slot, so merging eight or more
            # children could not record its own event. The cohort stays
            # recoverable through the split_group_id carried here.
            "child_count": str(len(sorted_child_ids)),
            **withheld_figures_event_payload(parent),
        },
    )


def _resolve_merge_split_group(
    *,
    children: tuple[Transaction, ...],
    bucket_id: str,
    child_transaction_ids: tuple[str, ...],
) -> str:
    """Validate child shape and return the shared ``split_group_id``.

    Rejects: any child without a split_lineage, any disagreement on
    split_group_id across the cohort, any child not in ACTIVE state,
    and any child not carrying split_lineage role=CHILD.
    """
    split_group_ids = {
        child.split_lineage.split_group_id if child.split_lineage is not None else None for child in children
    }
    if None in split_group_ids or len(split_group_ids) != 1:
        raise TransactionValidationError(
            "ledger merge children must all share one split_group_id",
            context={"bucket_id": bucket_id, "child_transaction_ids": tuple(child_transaction_ids)},
        )
    split_group_id = next(iter(split_group_ids))
    if split_group_id is None:
        raise TransactionValidationError(
            "ledger merge children must all share one split_group_id",
            context={"bucket_id": bucket_id, "child_transaction_ids": tuple(child_transaction_ids)},
        )
    for child in children:
        _require_child_active_and_role(child)
    return split_group_id


def _require_child_active_and_role(child: Transaction) -> None:
    if not takes_changes(child.lifecycle_state):
        raise TransactionValidationError(
            "ledger merge children must all be active",
            context={
                "child_transaction_id": child.transaction_id,
                "lifecycle_state": child.lifecycle_state.value,
            },
        )
    if child.split_lineage is None or child.split_lineage.role is not SplitRole.CHILD:
        raise TransactionValidationError(
            "ledger merge children must carry split_lineage role=CHILD",
            context={"child_transaction_id": child.transaction_id},
        )


def _resolve_merge_parent(
    *,
    catalogue: TransactionCatalogue,
    bucket_id: str,
    split_group_id: str,
    child_transaction_ids: tuple[str, ...],
) -> Transaction:
    """Find the unique split-parent for ``split_group_id`` and verify the cohort.

    Rejects: zero / multiple parent candidates, parent not in SPLIT
    state, parent not carrying split_lineage role=PARENT, or supplied
    children not matching the parent's recorded sibling set.
    """
    parent_candidates = tuple(
        transaction
        for transaction in catalogue.transactions.values()
        if transaction.split_lineage is not None
        and transaction.split_lineage.role is SplitRole.PARENT
        and transaction.split_lineage.split_group_id == split_group_id
    )
    if len(parent_candidates) != 1:
        raise TransactionValidationError(
            "ledger merge could not resolve a unique parent for the split_group_id",
            context={
                "bucket_id": bucket_id,
                "split_group_id": split_group_id,
                "candidate_count": len(parent_candidates),
            },
        )
    parent = parent_candidates[0]
    if parent.lifecycle_state is not TransactionLifecycleState.SPLIT:
        raise TransactionValidationError(
            "ledger merge parent must be in SPLIT state",
            context={"parent_transaction_id": parent.transaction_id, "lifecycle_state": parent.lifecycle_state.value},
        )
    if parent.split_lineage is None or parent.split_lineage.role is not SplitRole.PARENT:
        raise TransactionValidationError(
            "ledger merge parent must carry split_lineage role=PARENT",
            context={"parent_transaction_id": parent.transaction_id},
        )
    expected_children = set(parent.split_lineage.sibling_transaction_ids)
    if expected_children != set(child_transaction_ids):
        raise TransactionValidationError(
            "ledger merge cohort is incomplete; every child of the split_group must be supplied",
            context={
                "parent_transaction_id": parent.transaction_id,
                "expected_children": tuple(sorted(expected_children)),
                "supplied": tuple(sorted(child_transaction_ids)),
            },
        )
    return parent


__all__ = [
    "merge_transactions",
    "require_splittable_child_count",
    "split_transaction",
    "split_transaction_with_classified_children",
]
