"""Bulk and rule-based ledger classification services.

CSV bulk classification parses
:class:`~application.ledger.models.BulkClassifyRow` records, converts populated
fields into :class:`~application.ledger.models.ManualLedgerTransactionPatch`,
and applies them through
:func:`~application.ledger.manual_update.update_manual_transaction_fields`. Rule
application evaluates :class:`~domain.transactions.classification_rule.LedgerClassificationRule`
instances over active transactions and returns
:class:`~application.ledger.models.ApplyRulesResult`.

Batch persistence uses the application co-commit ports so the end-of-batch save
can compose the catalogue write with bucket events in one secure-object unit of
work.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from pydantic import ValidationError

from ...domain.calculations.registry.authority import PinnedAuthorityOperation

if TYPE_CHECKING:
    from datetime import datetime

    from ...core.period import Period
    from ...domain.transactions.classification_rule import LedgerClassificationRule
    from ...domain.transactions.models import TransactionCatalogue
    from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
    from .models import LedgerRemovalBlocker
    from .rule_repository import LedgerClassificationRuleRepositoryProtocol

from ...core.errors.hierarchy import CadrumoError, InternalInvariantError
from ...core.external_constants import CLASSIFIED_BY_MANUAL
from ...core.pattern_search import PatternSearchOverrunError, PatternSearchUnreadableError, first_matching_patterns
from ...domain.buckets.event import BucketEvent
from ...domain.calculations.registry.governed_fact_boundary import validate_governed_model
from ...domain.transactions.classification_effects import takes_changes
from ...domain.transactions.dates import transaction_filing_date
from ...domain.transactions.enums import BusinessClassification, TransactionLifecycleState, is_classified
from ...domain.transactions.errors import TransactionIdPrefixError, TransactionValidationError
from ...domain.transactions.facets import TransactionFacet
from ...domain.transactions.models import Transaction
from ...domain.transactions.state_tally import TransactionStateTally, tallied_count
from .action_ports import LedgerActionPorts
from .actions_common import (
    blockers_by_source_transaction_id,
    normalise_timestamp,
    replace_transaction,
    replace_transactions_and_events,
    require_transaction,
    resolve_bucket_event_repository,
    resolve_transaction_repository,
    transaction_modelo_source_ids,
)
from .classify_patch import build_bulk_row_classification_patch
from .id_resolution import resolve_stored_transaction_id, resolve_transaction_id
from .manual_read import LedgerSelectionNeedsPeriodError, read_period_selection
from .manual_update import command_from_patch, prepare_manual_transaction_update, update_manual_transaction_fields
from .models import (
    BULK_CLASSIFY_ALLOWED_COLUMNS,
    BulkClassifyFailure,
    BulkClassifyResult,
    BulkClassifyRow,
    ManualLedgerTransactionPatch,
    ManualLedgerTransactionResult,
)
from .read_ports import FacetMovementPageReader
from .state_counts import ledger_state_tally
from .validation_messages import ledger_refusal_sentence

#: Rows decrypted by one read of the classification index while a rule run gathers its scope.
_RULE_SCOPE_PAGE_ROWS: Final = 500
_BULK_CLASSIFY_NON_PATCH_COLUMNS = frozenset({"transaction_id"})
_BULK_CLASSIFY_PATCH_COLUMNS = BULK_CLASSIFY_ALLOWED_COLUMNS - _BULK_CLASSIFY_NON_PATCH_COLUMNS
type _ParsedBulkClassifyRow = tuple[int, BulkClassifyRow, frozenset[str]]


def _row_refusal(error: Exception) -> str:
    """Say why one row was not taken, in the operator's language.

    A row refused by a registered rule carries that rule's own translated
    sentence, whether it was raised directly or re-raised across Pydantic's
    validator protocol. Pydantic's own text, its documentation URL and the
    cell values it echoes never reach the result a person reads.
    """
    return ledger_refusal_sentence(error, fallback=type(error).__name__)


def _raw_csv_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _validate_bulk_classify_headers(fieldnames: Sequence[str] | None) -> bool:
    """Validate CSV columns before any row or storage processing begins."""
    if fieldnames is None:
        return False
    unknown = frozenset(fieldnames) - BULK_CLASSIFY_ALLOWED_COLUMNS
    if unknown:
        raise TransactionValidationError(
            f"bulk classify CSV contains unknown columns: {', '.join(sorted(unknown))}",
            context={"unknown_columns": sorted(unknown)},
        )
    if "transaction_id" not in fieldnames or "classification" not in fieldnames:
        raise TransactionValidationError(
            "bulk classify CSV must include 'transaction_id' and 'classification' columns",
        )
    return True


def _surplus_bulk_classify_failure(
    idx: int,
    raw_row: Mapping[str | None, object],
) -> BulkClassifyFailure | None:
    """Return the localized failure for a row wider than its CSV header."""
    transaction_id = _raw_csv_text(raw_row.get("transaction_id", ""))
    if not raw_row.get(None):
        return None
    return BulkClassifyFailure(
        row_index=idx,
        transaction_id=transaction_id,
        reason="bulk classify CSV row has more cells than header columns",
    )


def _normalise_bulk_classify_row(
    raw_row: Mapping[str | None, object],
) -> tuple[str, dict[str, str | None], list[str]]:
    """Trim textual CSV cells and identify cells that cannot be classified."""
    transaction_id = _raw_csv_text(raw_row.get("transaction_id", ""))
    normalised_row: dict[str, str | None] = {}
    malformed_cells: list[str] = []
    for key, value in raw_row.items():
        if key is None:
            malformed_cells.append("<extra>")
            continue
        if value is not None and not isinstance(value, str):
            malformed_cells.append(key)
            continue
        normalised_row[key] = (value.strip() or None) if value is not None else None
    return transaction_id, normalised_row, malformed_cells


def _parse_bulk_classify_data_row(
    idx: int,
    raw_row: Mapping[str | None, object],
) -> tuple[BulkClassifyRow | None, frozenset[str], BulkClassifyFailure | None]:
    """Parse one normalized row and retain its source-row failure context."""
    transaction_id, normalised_row, malformed_cells = _normalise_bulk_classify_row(raw_row)
    if malformed_cells:
        return (
            None,
            frozenset[str](),
            BulkClassifyFailure(
                row_index=idx,
                transaction_id=transaction_id,
                reason=f"bulk classify CSV row contains non-text cells: {', '.join(malformed_cells)}",
            ),
        )
    try:
        parsed = BulkClassifyRow.model_validate(
            # A present-but-blank optional cell (e.g. an empty
            # ``taxable_base`` on a classification-only row) maps to
            # ``None`` so the row behaves exactly as if the column were
            # absent; a populated cell carries its trimmed text into the
            # same typed ``Decimal`` coercion the single-classify path
            # uses, so a malformed value reds the row rather than
            # coercing silently.
            normalised_row,
            strict=False,
        )
    except (ValidationError, ValueError, KeyError) as exc:
        return (
            None,
            frozenset[str](),
            BulkClassifyFailure(
                row_index=idx,
                transaction_id=transaction_id,
                reason=_row_refusal(exc),
            ),
        )
    if not is_classified(parsed.classification):
        # Mirror the single-classify guard: only BUSINESS / PERSONAL / MIXED
        # are operator-assignable. A row naming a pipeline-managed state
        # (SKIPPED_BY_RULE, FAILED_VALIDATION, ...) reds rather than applying.
        return (
            None,
            frozenset[str](),
            BulkClassifyFailure(
                row_index=idx,
                transaction_id=parsed.transaction_id,
                reason=(
                    f"classification '{parsed.classification.value}' is set automatically by aeat; "
                    "use BUSINESS, PERSONAL, or MIXED"
                ),
            ),
        )
    return parsed, _provided_bulk_classify_patch_columns(normalised_row), None


def _provided_bulk_classify_patch_columns(normalised_row: Mapping[str, str | None]) -> frozenset[str]:
    """Return populated patch columns, excluding the row identity column."""
    return frozenset(
        column
        for column in _BULK_CLASSIFY_PATCH_COLUMNS
        if column != "classification" and normalised_row.get(column) is not None
    )


def parse_bulk_classify_rows(csv_text: str) -> tuple[list[_ParsedBulkClassifyRow], list[BulkClassifyFailure]]:
    """Parse the CSV header and collect localized row failures in input order."""
    # Parse the CSV header to detect unknown columns before touching storage.
    reader = csv.DictReader(io.StringIO(csv_text))
    if not _validate_bulk_classify_headers(reader.fieldnames):
        return [], []

    parsed_rows: list[_ParsedBulkClassifyRow] = []
    parse_failures: list[BulkClassifyFailure] = []
    for idx, raw_row in enumerate(reader):
        surplus_failure = _surplus_bulk_classify_failure(idx, raw_row)
        if surplus_failure is not None:
            parse_failures.append(surplus_failure)
            continue
        parsed, provided_patch_columns, parse_failure = _parse_bulk_classify_data_row(idx, raw_row)
        if parse_failure is not None:
            parse_failures.append(parse_failure)
        elif parsed is not None:
            parsed_rows.append((idx, parsed, provided_patch_columns))
    return parsed_rows, parse_failures


class _BulkRowOutcome(NamedTuple):
    """The per-row result of applying one parsed bulk-classify row.

    ``working`` is the (possibly-updated) working :class:`TransactionCatalogue`;
    on a skip or a failure it is the unchanged input catalogue. Exactly one of
    ``applied``, ``skipped``, or ``failure is not None`` characterises the row.
    """

    working: TransactionCatalogue
    events: tuple[BucketEvent, ...]
    applied: bool
    skipped: bool
    failure: BulkClassifyFailure | None


def _apply_one_bulk_classify_row(
    *,
    working: TransactionCatalogue,
    parsed_row: _ParsedBulkClassifyRow,
    bucket_id: str,
    actor: str,
    source_command: str,
    now: datetime,
    blockers_by_txid: dict[str, tuple[LedgerRemovalBlocker, ...]],
    ports: LedgerActionPorts,
    stored_id: str | TransactionIdPrefixError,
) -> _BulkRowOutcome:
    """Validate and apply one parsed row against the working catalogue.

    ``stored_id`` is the stored transaction the row's handle names, or why it
    names none. A handle naming no stored row may still name a row an earlier
    row of this batch produced, which only the working catalogue holds.

    Returns the row outcome without mutating shared batch state; the caller
    folds the outcome into the accumulated counters, events, and catalogue.
    """
    idx, row, provided_patch_columns = parsed_row
    try:
        if isinstance(stored_id, str):
            resolved_transaction_id = stored_id
        elif stored_id.translated_message != "application.ledger.errors.transaction_id_prefix_no_match":
            # A handle that names several stored rows stays ambiguous however few the batch has read.
            raise stored_id
        else:
            try:
                resolved_transaction_id = resolve_transaction_id(row.transaction_id, working.transactions.keys())
            except TransactionIdPrefixError:
                raise stored_id from None
        current = require_transaction(working, resolved_transaction_id)
        if not takes_changes(current.lifecycle_state):
            raise TransactionValidationError(
                "only active ledger transactions can be edited; archived, stashed, and split-parent rows are immutable",
                context={
                    "transaction_id": resolved_transaction_id,
                    "lifecycle_state": current.lifecycle_state.value,
                },
            )
        patch = build_bulk_row_classification_patch(
            row, provided_patch_columns, current=current, operation=ports.operation
        )
        source_ids = transaction_modelo_source_ids(current)
        blockers = tuple(b for txid in source_ids for b in blockers_by_txid.get(txid, ()))
        command = command_from_patch(
            bucket_id=bucket_id,
            current=current,
            patch=patch,
            actor=actor,
            source_command=source_command,
            operation=ports.operation,
        )
        prepared = prepare_manual_transaction_update(
            current=current,
            command=command,
            previous_transaction_id=resolved_transaction_id,
            now=now,
            ports=ports,
            # Every row of the table states a classification, changed or not.
            decides_classification=True,
            finalized_blockers=blockers,
        )
        if prepared is None:
            # field-for-field identical â€” classification already applied.
            return _BulkRowOutcome(working, (), applied=False, skipped=True, failure=None)
        replacement, events = prepared
        # The repository refuses a rule-breaking row for the whole write; checking it
        # here keeps the refusal on its own row so the batch's other rows still apply.
        validate_governed_model(replacement, authority=ports.operation)
        updated = replace_transaction(working, old_transaction_id=resolved_transaction_id, replacement=replacement)
        return _BulkRowOutcome(updated, tuple(events), applied=True, skipped=False, failure=None)
    except (CadrumoError, ValidationError, ValueError) as exc:
        failure = BulkClassifyFailure(
            row_index=idx,
            transaction_id=row.transaction_id,
            reason=_row_refusal(exc),
        )
        return _BulkRowOutcome(working, (), applied=False, skipped=False, failure=failure)


def _apply_bulk_classify_rows(
    *,
    bucket_id: str,
    actor: str,
    source_command: str,
    ports: LedgerActionPorts,
    parsed_rows: list[_ParsedBulkClassifyRow],
) -> tuple[int, int, list[BulkClassifyFailure], list[str]]:
    apply_failures: list[BulkClassifyFailure] = []
    all_event_ids: list[str] = []
    applied = 0
    skipped = 0

    # Read once, write once: the rows the table names are read by key, changed
    # in memory, and written as one unit guarded on those rows alone, so the
    # batch costs what its own rows cost whatever else the ledger holds.
    now = normalise_timestamp(None)
    repository = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    event_repo = resolve_bucket_event_repository(bucket_id=bucket_id, repository=ports.bucket_event_repository)
    blockers_by_txid = blockers_by_source_transaction_id(
        bucket_id=bucket_id,
        work_unit_repository=ports.work_unit_repository,
        calculation_repository=ports.calculation_repository,
        operation=ports.operation,
    )
    stored_ids: list[str | TransactionIdPrefixError] = []
    for _idx, row, _columns in parsed_rows:
        try:
            stored_ids.append(resolve_stored_transaction_id(row.transaction_id, repository, operation=ports.operation))
        except TransactionIdPrefixError as unresolved:
            stored_ids.append(unresolved)
    named = {stored_id for stored_id in stored_ids if isinstance(stored_id, str)}
    while True:
        opened = repository.load_by_ids(named, operation=ports.operation)
        working = opened
        apply_failures = []
        all_event_ids = []
        applied = 0
        skipped = 0
        all_events: list[BucketEvent] = []
        for parsed_row, stored_id in zip(parsed_rows, stored_ids, strict=True):
            outcome = _apply_one_bulk_classify_row(
                working=working,
                parsed_row=parsed_row,
                bucket_id=bucket_id,
                actor=actor,
                source_command=source_command,
                now=now,
                blockers_by_txid=blockers_by_txid,
                ports=ports,
                stored_id=stored_id,
            )
            working = outcome.working
            if outcome.failure is not None:
                apply_failures.append(outcome.failure)
            elif outcome.skipped:
                skipped += 1
            else:
                all_events.extend(outcome.events)
                all_event_ids.extend(event.event_id for event in outcome.events)
                applied += 1
        # An edit that gives a row a new identity is judged against whatever is
        # stored under it, so such a row joins the rows the batch is decided against.
        renamed = set(working.transactions) - set(opened.transactions)
        taken = set(repository.load_by_ids(renamed, operation=ports.operation).transactions) if renamed else set[str]()
        if not taken:
            break
        named |= taken

    if all_events:
        replace_transactions_and_events(
            transaction_repository=repository,
            event_repository=event_repo,
            opened=tuple(opened.transactions.values()),
            written=tuple(working.transactions.values()),
            events=tuple(all_events),
            operation=ports.operation,
        )

    return applied, skipped, apply_failures, all_event_ids


def bulk_classify_from_csv(
    *,
    bucket_id: str,
    csv_text: str,
    actor: str,
    source_command: str = "aeat app ledger classify --file",
    ports: LedgerActionPorts,
) -> BulkClassifyResult:
    """Apply batch classifications from a CSV string.

    The CSV must contain ``transaction_id`` and ``classification`` columns;
    ``category_id``, ``business_pct``, ``usage_ratio_id``, ``taxable_base``,
    ``iva_rate``, ``iva_amount``, ``iva_category``, and ``irpf_category`` are
    optional. Blank optional cells are treated as omitted, so a partial CSV
    classification row preserves existing tax facts instead of clearing them
    accidentally. Populated tax facts ride the same
    :class:`~application.ledger.models.ManualLedgerTransactionPatch` and the
    :func:`~application.ledger.manual_update.update_manual_transaction_fields` write
    path the single-classify surface uses, so a bulk row persists the same typed
    ``taxable_base``/``iva_rate``/``iva_amount``/``iva_category``/
    ``irpf_category`` values as ``--id``-mode classify with identical
    validation. Unknown columns are rejected before any writes. Rows that fail
    validation (unknown transaction id, invalid classification value, malformed
    tax fact, pydantic error) are collected in ``failures`` and the remaining
    valid rows are applied
    (partial-success semantics matching the ledger import pattern).

    Returns a :class:`~application.ledger.models.BulkClassifyResult`.
    """
    parsed_rows, parse_failures = parse_bulk_classify_rows(csv_text)
    if not parsed_rows and not parse_failures:
        return BulkClassifyResult(total=0, applied=0, skipped=0)

    applied, skipped, apply_failures, all_event_ids = _apply_bulk_classify_rows(
        bucket_id=bucket_id,
        actor=actor,
        source_command=source_command,
        ports=ports,
        parsed_rows=parsed_rows,
    )
    all_failures = parse_failures + apply_failures
    return BulkClassifyResult(
        total=len(parsed_rows) + len(parse_failures),
        applied=applied,
        skipped=skipped,
        failures=tuple(all_failures),
        bucket_event_ids=tuple(all_event_ids),
    )


def add_classification_rule(
    *,
    bucket_id: str,
    description_pattern: str,
    classification: BusinessClassification,
    category_id: str | None = None,
    priority: int = 100,
    actor: str,
    rule_repository: LedgerClassificationRuleRepositoryProtocol | None = None,
) -> LedgerClassificationRule:
    """Persist a new ledger classification rule and return it.

    ``rule_id`` is content-addressed: adding the same
    ``description_pattern + classification + category_id`` combination
    twice produces the same id and the repository save overwrites the
    prior entry (idempotent creation).

    Returns a :class:`~domain.transactions.classification_rule.LedgerClassificationRule`.

    Raises :exc:`ValueError` when ``description_pattern`` is not a valid
    regex, as validated by
    :class:`~domain.transactions.classification_rule.LedgerClassificationRule`,
    and when no classification write could carry out the rule's decision.
    """
    from ...domain.transactions.classification_rule import LedgerClassificationRule, require_new_rule_decision
    from .rule_repository import ledger_classification_rule_repository

    repo = (
        rule_repository if rule_repository is not None else ledger_classification_rule_repository(bucket_id=bucket_id)
    )
    require_new_rule_decision(classification, category_id)
    rule = LedgerClassificationRule.create(
        description_pattern=description_pattern,
        classification=classification,
        category_id=category_id,
        priority=priority,
        actor=actor,
    )
    repo.save(rule)
    return rule


class ClassificationRulePlanRow(NamedTuple):
    """One transaction the stored rules would classify, and the rule that wins."""

    transaction_id: str
    description: str
    matched_rule_id: str
    classification: BusinessClassification
    category_id: str | None


class ClassificationRulePlan(NamedTuple):
    """What applying the stored rules right now would do, without doing it.

    Carries the same counters the applied result reports, so a preview and the
    run it previews describe the same scan rather than two different summaries.
    """

    rules_evaluated: int
    transactions_scanned: int
    skipped_already_classified: int
    no_match: int
    matches: tuple[ClassificationRulePlanRow, ...]


def classification_rule_in_scope(transaction: Transaction, *, reaffirm: bool) -> bool:
    """Return whether one transaction belongs to the rule-engine scan."""
    if not takes_changes(transaction.lifecycle_state):
        return False
    if transaction.business_classification is BusinessClassification.NOT_YET_PROCESSED:
        return True
    return reaffirm and transaction.classified_by == CLASSIFIED_BY_MANUAL


def _classification_rule_scope(
    transactions: Iterable[Transaction],
    *,
    reaffirm: bool,
) -> tuple[tuple[Transaction, ...], int]:
    """Collect in-scope rows and count active rows excluded from that scope."""
    rows = tuple(transactions)
    in_scope = tuple(
        transaction for transaction in rows if classification_rule_in_scope(transaction, reaffirm=reaffirm)
    )
    skipped_already_classified = sum(
        1
        for transaction in rows
        if takes_changes(transaction.lifecycle_state)
        and not classification_rule_in_scope(transaction, reaffirm=reaffirm)
        and transaction.business_classification is not BusinessClassification.NOT_YET_PROCESSED
    )
    return in_scope, skipped_already_classified


def _unprocessed_rows(
    repository: TransactionCatalogueRepositoryProtocol, start: date, end: date, *, operation: PinnedAuthorityOperation
) -> tuple[Transaction, ...]:
    """Read the rows filed in ``[start, end]`` that are not yet processed, a page of the classification index at a time.

    Raises:
        InternalInvariantError: The repository keeps no classification index,
            or the index names a row the store holds elsewhere.
    """
    if not isinstance(repository, FacetMovementPageReader):
        raise InternalInvariantError("a rule run needs the ledger's classification index")
    rows: list[Transaction] = []
    after: tuple[date, str] | None = None
    while True:
        page = repository.load_facet_page(
            start,
            end,
            facets=((TransactionFacet.CLASSIFICATION, BusinessClassification.NOT_YET_PROCESSED.value),),
            descending=False,
            after=after,
            limit=_RULE_SCOPE_PAGE_ROWS,
            operation=operation,
        )
        if page is None:
            raise InternalInvariantError("the ledger's classification index names a row the store holds elsewhere")
        found, _total = page
        rows.extend(found)
        if len(found) < _RULE_SCOPE_PAGE_ROWS:
            return tuple(rows)
        last = found[-1]
        after = (transaction_filing_date(last), last.transaction_id)


def _unprocessed_scope(
    repository: TransactionCatalogueRepositoryProtocol,
    period: Period | None,
    *,
    ports: LedgerActionPorts,
    operation: PinnedAuthorityOperation,
) -> tuple[tuple[Transaction, ...], int]:
    """Read the active unprocessed rows filed in ``period`` (or anywhere), and count the active classified ones.

    Raises:
        LedgerSelectionNeedsPeriodError: ``period`` has no calendar date span.
        InternalInvariantError: No plain tally is bound or it does not hold every row.
    """
    if period is not None and not period.has_date_span():
        raise LedgerSelectionNeedsPeriodError
    if ports.state_tally_reader is None:
        raise InternalInvariantError("a rule run needs the ledger's plain tally to count the rows it skips")
    tally = ledger_state_tally(ports.state_tally_reader, period, operation=operation)
    if tally is None:
        raise InternalInvariantError("a rule run needs the ledger's plain tally to count the rows it skips")
    start, end = (date.min, date.max) if period is None else (period.start_date, period.end_date)
    rows = _unprocessed_rows(repository, start, end, operation=operation)
    in_scope = tuple(row for row in rows if classification_rule_in_scope(row, reaffirm=False))
    return in_scope, _tallied_active_classified(tally)


def _tallied_active_classified(tally: TransactionStateTally) -> int:
    """Count the tallied rows that take changes and are already past ``NOT_YET_PROCESSED``."""
    return sum(
        tallied_count(tally, lifecycle_state=state)
        - tallied_count(tally, lifecycle_state=state, business_classification=BusinessClassification.NOT_YET_PROCESSED)
        for state in TransactionLifecycleState
        if takes_changes(state)
    )


class ClassificationRuleSearchRefusedError(CadrumoError):
    """A stored rule could not be searched with, so the scan has no answer and nothing was written."""

    reason: Literal["pattern_overrun", "invalid_pattern"]

    def __init__(self, rule_id: str, *, reason: Literal["pattern_overrun", "invalid_pattern"]) -> None:
        """Name the rule and why it has no answer."""
        super().__init__(f"classification rule {rule_id} could not be searched with")
        self.rule_id = rule_id
        self.reason = reason


def _winning_rule_positions(
    transactions: tuple[Transaction, ...],
    rules: tuple[LedgerClassificationRule, ...],
) -> tuple[int | None, ...]:
    """Find each description's first matching rule in one bounded batch."""
    try:
        return first_matching_patterns(
            [rule.description_pattern for rule in rules],
            [transaction.raw.description for transaction in transactions],
        )
    except PatternSearchOverrunError as error:
        raise ClassificationRuleSearchRefusedError(
            rules[error.pattern_index].rule_id, reason="pattern_overrun"
        ) from None
    except PatternSearchUnreadableError as error:
        raise ClassificationRuleSearchRefusedError(
            rules[error.pattern_index].rule_id, reason="invalid_pattern"
        ) from None


def _planned_rule_matches(
    transactions: tuple[Transaction, ...],
    rules: tuple[LedgerClassificationRule, ...],
) -> tuple[int, tuple[ClassificationRulePlanRow, ...]]:
    """Build ordered winning-rule rows and count transactions with no match."""
    matches: list[ClassificationRulePlanRow] = []
    no_match = 0
    for transaction, position in zip(transactions, _winning_rule_positions(transactions, rules), strict=True):
        if position is None:
            no_match += 1
            continue
        winner = rules[position]
        matches.append(
            ClassificationRulePlanRow(
                transaction_id=transaction.transaction_id,
                description=transaction.raw.description,
                matched_rule_id=winner.rule_id,
                classification=winner.classification,
                category_id=winner.category_id,
            )
        )
    return no_match, tuple(matches)


def plan_classification_rules(
    *,
    bucket_id: str,
    reaffirm: bool = False,
    period: Period | None = None,
    ports: LedgerActionPorts,
    rule_repository: LedgerClassificationRuleRepositoryProtocol | None = None,
    operation: PinnedAuthorityOperation,
) -> ClassificationRulePlan:
    """Resolve which stored rule would classify each in-scope transaction.

    This is the ONE place scope and first-match are decided. ``apply`` writes
    the plan it returns and a preview renders it, so a preview cannot promise
    an outcome the run does not produce -- the failure mode of two engines that
    agree only until one of them is edited.

    Scope is ACTIVE transactions in ``NOT_YET_PROCESSED`` filed in ``period``,
    or anywhere in the ledger without one; only those rows are read, through
    the classification index, and the rows skipped as already classified are
    counted from the plain tally. ``reaffirm`` widens the scope to ACTIVE rows
    already classified manually, which only the rows themselves show, so it
    reads the rows filed in a dated ``period`` and is refused without one.
    Rules are evaluated in stored priority order and the first match wins.

    Args:
        bucket_id: The owning profile bucket.
        reaffirm: Whether to re-run over manually classified rows.
        period: The filing period whose rows the run covers.
        ports: Explicit ledger persistence bundle for the bucket.
        rule_repository: Injected rule store; resolved when omitted.
        operation: The pinned authority operation the caller holds.

    Returns:
        The planned matches and the counters describing the scan.

    Raises:
        LedgerSelectionNeedsPeriodError: ``reaffirm`` without a dated period,
            or a period without a calendar date span.
        InternalInvariantError: The ports bind no plain tally or classification
            index, or the tally does not hold every row.
    """
    from .rule_repository import ledger_classification_rule_repository

    tx_repo = resolve_transaction_repository(bucket_id=bucket_id, repository=ports.transaction_repository)
    rule_repo = (
        rule_repository if rule_repository is not None else ledger_classification_rule_repository(bucket_id=bucket_id)
    )
    rules: tuple[LedgerClassificationRule, ...] = rule_repo.list_rules()
    if reaffirm:
        selection = read_period_selection(tx_repo, period, operation=operation)
        # The selection is a superset chosen by eligible span; the run covers the rows filed in the period.
        in_scope, skipped_already_classified = _classification_rule_scope(
            (row for row in selection.values() if period is not None and period.contains(transaction_filing_date(row))),
            reaffirm=True,
        )
    else:
        in_scope, skipped_already_classified = _unprocessed_scope(tx_repo, period, ports=ports, operation=operation)
    no_match, matches = _planned_rule_matches(in_scope, rules)

    return ClassificationRulePlan(
        rules_evaluated=len(rules),
        transactions_scanned=len(in_scope),
        skipped_already_classified=skipped_already_classified,
        no_match=no_match,
        matches=tuple(matches),
    )


def apply_classification_rule_match(
    *,
    bucket_id: str,
    row: ClassificationRulePlanRow,
    actor: str,
    source_command: str,
    reaffirm: bool,
    ports: LedgerActionPorts,
) -> ManualLedgerTransactionResult:
    """Apply one row from the canonical plan through the normal manual mutation.

    The operation supervisor uses this semantic write boundary to place an
    irreversible fence around each independent transaction/event co-commit, so
    patch construction and ``rule:<id>`` provenance are single-sourced.
    """
    patch = ManualLedgerTransactionPatch(
        business_classification=row.classification,
        category_id=row.category_id,
    )
    return update_manual_transaction_fields(
        bucket_id=bucket_id,
        transaction_id=row.transaction_id,
        patch=patch,
        actor=actor,
        classified_by_override=f"rule:{row.matched_rule_id}",
        source_command=source_command,
        reaffirm=reaffirm,
        ports=ports,
    )


__all__ = [
    "ClassificationRuleSearchRefusedError",
    "add_classification_rule",
    "apply_classification_rule_match",
    "bulk_classify_from_csv",
    "classification_rule_in_scope",
]
