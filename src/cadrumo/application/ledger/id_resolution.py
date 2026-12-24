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
- :func:`resolve_lineage_transaction` extends that resolver with a
  read-side lineage lookup over a repository's id and lineage indexes:
  when a prefix names no *live* row but it (or an unambiguous prefix of
  it) names a superseded id in some live row's edit-lineage chain, the
  resolver returns that current row's id, so an old handle written down
  before an edit keeps answering. It reads only the one row resolved.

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

from ...core.errors.hierarchy import InternalInvariantError
from ...core.hashing import HEX_ALPHABET
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.errors import TransactionIdPrefixError
from ...domain.transactions.models import TransactionCatalogue
from ...domain.transactions.protocols import TransactionCatalogueRepositoryProtocol
from .protocols import TransactionRowWriterProtocol
from .validation_messages import ledger_refusal_sentence

MINIMUM_DISPLAY_ID_WIDTH = 8
_FULL_ID_LENGTH = 64
_SUPERSEDED_LOCALE_KEY = "application.ledger.errors.transaction_id_superseded"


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

    The repository's id index answers it, reading no transaction. An id an edit
    replaced is refused with the id the row now carries: a caller that changes a
    row states the version it means, so a replaced one is never followed for it.

    Raises:
        TransactionIdPrefixError: As :func:`resolve_transaction_id`, or when
            ``prefix`` names only an id that an edit replaced.
        InternalInvariantError: When the repository keeps no id index.
    """
    normalized = normalise_transaction_id_prefix(prefix)
    if not isinstance(repository, TransactionRowWriterProtocol):
        raise InternalInvariantError("resolving a transaction id needs the ledger's id index")
    try:
        return _resolve_normalised_transaction_id(
            prefix, normalized, repository.transaction_ids_with_prefix(normalized, operation=operation)
        )
    except TransactionIdPrefixError as live_error:
        heir = _superseding_transaction_id(prefix, normalized, repository, live_error, operation=operation)
        raise TransactionIdPrefixError(
            translated_message=_SUPERSEDED_LOCALE_KEY,
            context={"prefix": repr(prefix), "transaction_id": heir},
        ) from live_error


def names_replaced_transaction(error: Exception) -> bool:
    """Whether ``error`` refuses an id an edit replaced, so it carries the id the movement has now."""
    return isinstance(error, TransactionIdPrefixError) and error.translated_message == _SUPERSEDED_LOCALE_KEY


def replaced_transaction_messages(
    transaction_id: str, repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> tuple[str, ...]:
    """Say which id a movement no stored row answers to carries now, or nothing when no edit replaced it.

    A batch answers each row on its own, so a row naming a replaced id says so in its
    messages where a single change is refused with the same sentence.
    """
    try:
        resolve_stored_transaction_id(transaction_id, repository, operation=operation)
    except TransactionIdPrefixError as error:
        if names_replaced_transaction(error):
            return (ledger_refusal_sentence(error, fallback=type(error).__name__),)
    return ()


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


def resolve_lineage_transaction(
    prefix: str, repository: TransactionCatalogueRepositoryProtocol, *, operation: PinnedAuthorityOperation
) -> tuple[str, TransactionCatalogue]:
    """Resolve ``prefix`` to a live row, following edit lineage when needed, reading as little as it can.

    A full-length id that names a live row resolves to that row whatever else
    the bucket holds: ids are unique, so it is the only live match. That row is
    read on its own. Any other handle -- a shorter prefix, a superseded id, an
    id that names nothing -- is first matched against the live ids; when it
    names no live row, it is matched against the superseded ids recorded in
    each live row's edit lineage, and the one heir it names is returned. A
    malformed or ambiguous live prefix keeps its own refusal.

    Args:
        prefix: A user-supplied prefix or full id. Lowercase hex.
        repository: The active bucket's transaction catalogue port.
        operation: The pinned authority operation the caller holds.

    Returns:
        The resolved live id and a catalogue holding that row alone.

    Raises:
        TransactionIdPrefixError: When ``prefix`` is empty, non-hex, too long,
            names no live row and no lineage handle, or matches more than one
            live row or lineage row.
        InternalInvariantError: When a handle other than a live full id meets a
            repository without the id and lineage indexes.
    """
    normalized = normalise_transaction_id_prefix(prefix)
    if len(normalized) == _FULL_ID_LENGTH:
        addressed = repository.load_by_ids((normalized,), operation=operation)
        if normalized in addressed:
            return normalized, addressed
    if not isinstance(repository, TransactionRowWriterProtocol):
        raise InternalInvariantError("resolving a transaction handle needs the ledger's id and lineage indexes")
    resolved = _resolve_stored_lineage_transaction_id(prefix, normalized, repository, operation=operation)
    return resolved, repository.load_by_ids((resolved,), operation=operation)


def _resolve_stored_lineage_transaction_id(
    prefix: str, normalized: str, repository: TransactionRowWriterProtocol, *, operation: PinnedAuthorityOperation
) -> str:
    """Resolve ``prefix`` from the repository's id and lineage indexes, live ids first."""
    try:
        return _resolve_normalised_transaction_id(
            prefix, normalized, repository.transaction_ids_with_prefix(normalized, operation=operation)
        )
    except TransactionIdPrefixError as live_error:
        return _superseding_transaction_id(prefix, normalized, repository, live_error, operation=operation)


def _superseding_transaction_id(
    prefix: str,
    normalized: str,
    repository: TransactionRowWriterProtocol,
    live_error: TransactionIdPrefixError,
    *,
    operation: PinnedAuthorityOperation,
) -> str:
    """Return the one live id that replaced the id ``normalized`` names, or keep the live refusal when none did."""
    if live_error.translated_message != "application.ledger.errors.transaction_id_prefix_no_match":
        raise live_error
    heirs = repository.transaction_ids_superseding_prefix(normalized, operation=operation)
    if not heirs:
        raise live_error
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
    "names_replaced_transaction",
    "normalise_transaction_id_prefix",
    "open_stored_transaction",
    "replaced_transaction_messages",
    "resolve_lineage_transaction",
    "resolve_stored_transaction_id",
    "resolve_transaction_id",
]
