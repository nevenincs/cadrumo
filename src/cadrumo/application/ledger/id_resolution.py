"""Transaction-id prefix resolution and display-id width computation.

Provides the cross-cutting helpers required by the ledger CLI surface to
deliver the dual `full_id` / `display_id` identity contract and the stable
operator lineage handle across edits:

- :func:`compute_display_id_width` returns the minimum prefix width that
  keeps every transaction id in the supplied set uniquely addressable,
  with a floor of :data:`MINIMUM_DISPLAY_ID_WIDTH`. The width grows
  automatically as the bucket fills; it is never hard-coded to 8.
- :func:`resolve_transaction_id` accepts a user-supplied prefix and
  returns the matching canonical 64-character hash, raising
  :exc:`cadrumo.domain.transactions.errors.TransactionIdPrefixError` on
  zero-match or ambiguous-prefix conditions.
- :func:`resolve_lineage_transaction_id` extends that resolver with a
  read-side lineage lookup: when a prefix names no *live* row but it
  (or an unambiguous prefix of it) names a superseded id in some live
  row's edit-lineage chain, the resolver returns that current row's id,
  so an old handle written down before an edit keeps answering.
- :func:`resolve_lineage_transaction` answers the same question from a
  repository, reading one row when the handle is a full live id and the
  whole catalogue only when the prefix or lineage resolution needs it.

The matching rule: a prefix matches a full id when the full id starts
with the prefix (lowercase, hex). A prefix that equals a full id resolves
trivially. Empty input and non-hex characters are refused.

Lineage resolution is a *read-side lookup convenience over the
authoritative content-addressed id*, not a change to how ids are minted.
The content hash (see
:func:`cadrumo.domain.transactions.models.derive_transaction_id`) remains the single
authority for storage, audit, and machine consumers; this module never
freezes an id across an edit. It only lets a historical handle resolve to
the row that now carries the edited content.
"""

from __future__ import annotations

from collections.abc import Iterable

from ...core.hashing import HEX_ALPHABET
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.errors import TransactionIdPrefixError
from ...domain.transactions.ledger_walk import every_transaction
from ...domain.transactions.models import Transaction, TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from .actions_common import transaction_modelo_source_ids
from .protocols import TransactionRowWriterProtocol

MINIMUM_DISPLAY_ID_WIDTH = 8
_FULL_ID_LENGTH = 64


def compute_display_id_width(transaction_ids: Iterable[str]) -> int:
    """Return the minimum unique-prefix width over ``transaction_ids``.

    Args:
        transaction_ids: Full 64-character hex transaction ids drawn from
            the active bucket.

    Returns:
        The smallest width ``w`` such that every id's first ``w``
        characters uniquely identify it within the supplied set, capped
        below by :data:`MINIMUM_DISPLAY_ID_WIDTH` and above by
        :data:`_FULL_ID_LENGTH`.
    """
    ids = tuple(transaction_ids)
    if not ids:
        return MINIMUM_DISPLAY_ID_WIDTH
    for width in range(MINIMUM_DISPLAY_ID_WIDTH, _FULL_ID_LENGTH + 1):
        prefixes = {tx_id[:width] for tx_id in ids}
        if len(prefixes) == len(set(ids)):
            return width
    return _FULL_ID_LENGTH


def resolve_transaction_id(prefix: str, transaction_ids: Iterable[str]) -> str:
    """Resolve ``prefix`` to a single full transaction id.

    Args:
        prefix: A user-supplied prefix or full id. Lowercase hex.
        transaction_ids: The full ids known to the active bucket.

    Returns:
        The unique full transaction id matching ``prefix``.

    Raises:
        TransactionIdPrefixError: When ``prefix`` is empty, contains
            non-hex characters, matches no transaction, or matches more
            than one transaction. The error message lists all collision
            candidates so the operator can disambiguate by lengthening
            their prefix.
    """
    normalized = normalise_transaction_id_prefix(prefix)
    return _resolve_normalised_transaction_id(prefix, normalized, transaction_ids)


def resolve_stored_transaction_id(
    prefix: str, repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> str:
    """Resolve ``prefix`` to the one stored transaction id it names, as :func:`resolve_transaction_id` does.

    A repository that keeps an id index answers from it, reading no
    transaction. A repository without one is resolved against the ids of its
    loaded catalogue. The refusals are the same either way.

    Raises:
        TransactionIdPrefixError: As :func:`resolve_transaction_id`.
    """
    normalized = normalise_transaction_id_prefix(prefix)
    if isinstance(repository, TransactionRowWriterProtocol):
        return _resolve_normalised_transaction_id(
            prefix, normalized, repository.transaction_ids_with_prefix(normalized, operation=operation)
        )
    return _resolve_normalised_transaction_id(
        prefix, normalized, every_transaction(repository, operation=operation).transactions
    )


def open_stored_transaction(
    prefix: str, repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> tuple[str, TransactionCatalogue]:
    """Resolve ``prefix`` as :func:`resolve_stored_transaction_id` does and read the one row it names.

    Returns:
        The resolved id and a catalogue holding that row alone.

    Raises:
        TransactionIdPrefixError: As :func:`resolve_transaction_id`.
    """
    transaction_id = resolve_stored_transaction_id(prefix, repository, operation=operation)
    return transaction_id, repository.load_by_ids((transaction_id,), operation=operation)


def normalise_transaction_id_prefix(prefix: str) -> str:
    """Validate and normalise an operator-supplied transaction-id prefix.

    This pure boundary lets a CLI reject malformed input before submitting a
    profile operation while keeping the accepted grammar owned here.
    """
    normalized = (prefix or "").strip().lower()
    if not normalized:
        raise TransactionIdPrefixError(
            translated_message="application.ledger.errors.transaction_id_prefix_empty",
        )
    if not HEX_ALPHABET.issuperset(normalized):
        raise TransactionIdPrefixError(
            translated_message="application.ledger.errors.transaction_id_prefix_non_hex",
            context={"prefix": repr(prefix)},
        )
    if len(normalized) > _FULL_ID_LENGTH:
        raise TransactionIdPrefixError(
            translated_message="application.ledger.errors.transaction_id_prefix_too_long",
            context={"prefix": repr(prefix), "max_length": _FULL_ID_LENGTH},
        )
    return normalized


def _resolve_normalised_transaction_id(prefix: str, normalized: str, transaction_ids: Iterable[str]) -> str:
    """Resolve a validated prefix against one iterable of canonical ids."""
    matches = sorted(tx_id for tx_id in transaction_ids if tx_id.startswith(normalized))
    if not matches:
        raise TransactionIdPrefixError(
            translated_message="application.ledger.errors.transaction_id_prefix_no_match",
            context={"prefix": repr(prefix)},
        )
    if len(matches) > 1:
        joined = ", ".join(matches)
        raise TransactionIdPrefixError(
            translated_message="application.ledger.errors.transaction_id_prefix_ambiguous",
            context={"prefix": repr(prefix), "count": len(matches), "matches": joined},
        )
    return matches[0]


def _lineage_handles(transaction: Transaction) -> tuple[str, ...]:
    """Return every id that addresses ``transaction`` across its edit lineage.

    Reuses the finalized-modelo guard's lineage walker
    (:func:`cadrumo.application.ledger.actions_common.transaction_modelo_source_ids`)
    so the read-side handle set and the write-side guard set are computed
    by one authority: the transaction's own current id plus every
    ``previous_transaction_id`` recorded in its
    :class:`cadrumo.domain.transactions.lineage_models.TransactionEditLineageEntry` chain.
    """
    return transaction_modelo_source_ids(transaction)


def _lineage_match_heirs(normalized: str, catalogue: TransactionCatalogue) -> set[str]:
    """Return current ids whose historical handles match ``normalized``."""
    current_ids = {transaction.transaction_id for transaction in catalogue.values()}
    heirs = {
        handle: transaction.transaction_id
        for transaction in catalogue.values()
        for handle in _lineage_handles(transaction)
        if handle != transaction.transaction_id and handle.startswith(normalized)
    }
    return {current for current in heirs.values() if current in current_ids}


def resolve_lineage_transaction_id(prefix: str, catalogue: TransactionCatalogue) -> str:
    """Resolve ``prefix`` to a live row, following edit lineage when needed.

    The resolution order is:

    1. Try :func:`resolve_transaction_id` against the live catalogue ids.
       A current id, a split parent left in the catalogue, an archived
       merged child, or an unambiguous prefix of any of them resolves
       here unchanged. This preserves the existing resolver's behaviour
       exactly for every handle that names a row still in the catalogue.
    2. When step 1 finds no live row, treat ``prefix`` as a *historical*
       handle and walk every live row's edit-lineage chain. An
       ``update`` that edits an id-affecting fact re-derives the
       content-addressed id and removes the old id from the catalogue,
       recording it as a ``previous_transaction_id`` on the heir's
       :class:`cadrumo.domain.transactions.lineage_models.TransactionEditLineageEntry`
       chain. If ``prefix`` (or an unambiguous prefix of it) names a
       superseded id in exactly one live row's lineage, that row's
       *current* id is returned.

    This is a read-side lookup convenience over the authoritative
    content-addressed id: the id is never frozen across an edit, and the
    content hash stays the single storage/audit authority. The lineage
    chain is the same substrate the finalized-modelo guard already walks,
    so no new storage is introduced.

    Args:
        prefix: A user-supplied prefix or full id. Lowercase hex.
        catalogue: The active bucket's loaded
            :class:`cadrumo.domain.transactions.models.TransactionCatalogue`.

    Returns:
        The unique full transaction id of the live row that ``prefix``
        addresses — directly, or through its edit lineage.

    Raises:
        TransactionIdPrefixError: When ``prefix`` is empty, non-hex, too
            long, names no live row and no lineage handle, or matches
            more than one live row or lineage row ambiguously.
    """
    live_ids = tuple(transaction.transaction_id for transaction in catalogue.values())
    try:
        return resolve_transaction_id(prefix, live_ids)
    except TransactionIdPrefixError as live_error:
        if live_error.translated_message != "application.ledger.errors.transaction_id_prefix_no_match":
            # Empty / non-hex / too-long / ambiguous-live: the prefix is
            # malformed or already ambiguous over live rows. Lineage
            # resolution cannot make it less ambiguous, so surface the
            # original refusal unchanged. Discriminate on the typed error key
            # rather than the rendered (now localised) message text.
            raise
        normalized = normalise_transaction_id_prefix(prefix)
        resolved = _lineage_match_heirs(normalized, catalogue)
        if not resolved:
            raise
        if len(resolved) > 1:
            joined = ", ".join(sorted(resolved))
            raise TransactionIdPrefixError(
                translated_message="application.ledger.errors.transaction_id_prefix_ambiguous",
                context={"prefix": repr(prefix), "count": len(resolved), "matches": joined},
            ) from live_error
        return next(iter(resolved))


def resolve_lineage_transaction(
    prefix: str, repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> tuple[str, TransactionCatalogue]:
    """Resolve ``prefix`` as :func:`resolve_lineage_transaction_id` does, reading as little as it can.

    A full-length id that names a live row resolves to that row whatever else
    the bucket holds: ids are unique, so it is the only live match, and step 1
    of the lineage resolver returns it before any lineage is walked. That row
    is read on its own. Any other handle -- a shorter prefix, a superseded id,
    an id that names nothing -- is resolved against the whole catalogue, so
    every refusal (no match, ambiguous prefix, malformed input) is the one the
    lineage resolver gives.

    Args:
        prefix: A user-supplied prefix or full id. Lowercase hex.
        repository: The active bucket's transaction catalogue port.
        operation: The pinned authority operation the caller holds.

    Returns:
        The resolved live id and a catalogue holding that row: the row alone
        when the full id was read directly, else the whole catalogue it was
        resolved against.

    Raises:
        TransactionIdPrefixError: As :func:`resolve_lineage_transaction_id`.
    """
    normalized = normalise_transaction_id_prefix(prefix)
    if len(normalized) == _FULL_ID_LENGTH:
        addressed = repository.load_by_ids((normalized,), operation=operation)
        if normalized in addressed:
            return normalized, addressed
    if isinstance(repository, TransactionRowWriterProtocol):
        resolved = _resolve_stored_lineage_transaction_id(prefix, normalized, repository, operation=operation)
        return resolved, repository.load_by_ids((resolved,), operation=operation)
    catalogue = every_transaction(repository, operation=operation)
    return resolve_lineage_transaction_id(prefix, catalogue), catalogue


def _resolve_stored_lineage_transaction_id(
    prefix: str, normalized: str, repository: TransactionRowWriterProtocol, *, operation: PinnedAuthorityOperation
) -> str:
    """Resolve as :func:`resolve_lineage_transaction_id` does, from the repository's id and lineage indexes."""
    try:
        return _resolve_normalised_transaction_id(
            prefix, normalized, repository.transaction_ids_with_prefix(normalized, operation=operation)
        )
    except TransactionIdPrefixError as live_error:
        if live_error.translated_message != "application.ledger.errors.transaction_id_prefix_no_match":
            raise
        heirs = repository.transaction_ids_superseding_prefix(normalized, operation=operation)
        if not heirs:
            raise
        heir, *others = heirs
        if others:
            raise TransactionIdPrefixError(
                translated_message="application.ledger.errors.transaction_id_prefix_ambiguous",
                context={"prefix": repr(prefix), "count": len(heirs), "matches": ", ".join(heirs)},
            ) from live_error
        return heir


__all__ = [
    "MINIMUM_DISPLAY_ID_WIDTH",
    "compute_display_id_width",
    "normalise_transaction_id_prefix",
    "open_stored_transaction",
    "resolve_lineage_transaction",
    "resolve_lineage_transaction_id",
    "resolve_stored_transaction_id",
    "resolve_transaction_id",
]
