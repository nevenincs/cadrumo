"""Classify a failed secure-storage read for the diagnostics report.

The diagnostics report must tell three failures apart, and only the storage
layer knows its exception types:

- the profile store is closed to the reading process: no unlocked session
  serves it, its session ended, or the runtime is not ready for it. Nothing
  was read, so nothing about the stored content is known;
- a stored record was read and does not decode or does not fit its contract;
- anything else, which is neither of the two.

Both predicates walk the ``__cause__`` and ``__context__`` edges, because the
storage error is often wrapped by the caller that met it.
"""

from __future__ import annotations

from collections.abc import Iterator

from pydantic import ValidationError

from .errors import (
    ClassificationError,
    DecryptionError,
    EnvelopeVersionError,
    SecureObjectRowIdentityError,
    SessionExpiredError,
    StorageSessionUnavailableError,
)
from .master_key.active_session import NoActiveBucketSessionError

_STORE_CLOSED_ERRORS: tuple[type[BaseException], ...] = (
    NoActiveBucketSessionError,
    SessionExpiredError,
    StorageSessionUnavailableError,
)

_STORED_RECORD_CORRUPT_ERRORS: tuple[type[BaseException], ...] = (
    DecryptionError,
    ClassificationError,
    EnvelopeVersionError,
    SecureObjectRowIdentityError,
    ValidationError,
)


def _error_chain(error: BaseException) -> Iterator[BaseException]:
    """Yield ``error`` and every exception reachable through its cause and context, once each."""
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend(link for link in (current.__cause__, current.__context__) if link is not None)


def store_closed_to_process(error: BaseException) -> bool:
    """Return whether ``error`` means no open session serves the profile store for this process."""
    return any(isinstance(current, _STORE_CLOSED_ERRORS) for current in _error_chain(error))


def stored_record_corrupt(error: BaseException) -> bool:
    """Return whether ``error`` shows a stored record that was read and does not decode or fit its contract.

    A closed store is never corrupt: when the chain also shows the store
    closed, the record was not read, so this returns false.
    """
    if store_closed_to_process(error):
        return False
    return any(isinstance(current, _STORED_RECORD_CORRUPT_ERRORS) for current in _error_chain(error))


__all__ = ["store_closed_to_process", "stored_record_corrupt"]
