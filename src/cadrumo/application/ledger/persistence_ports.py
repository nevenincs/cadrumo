"""Application-owned persistence error vocabulary for ledger actions.

Persistence adapters translate their substrate-specific contention failures to
this error at the ledger boundary.  Ledger services consequently need no
knowledge of the secure-object implementation to preserve guarded retries.
"""

from __future__ import annotations

from pydantic import ValidationError

from ...core.errors.error_codes import get_registered_error_code
from ...core.errors.hierarchy import CadrumoError

#: The fault a write refusal names when its cause is an unregistered record or value fault.
RECORD_VALIDATION_FAULT = "RECORD_VALIDATION"
INVALID_VALUE_FAULT = "INVALID_VALUE"


class LedgerPersistenceConflictError(CadrumoError):
    """A revision-guarded ledger persistence operation lost a race."""


class LedgerWriteRefusedBeforeWriteError(CadrumoError):
    """A ledger row's governed rules refused it at the write boundary, before any byte was stored.

    The error names only its cause's registered fault, never a value of the refused row.
    """

    def __init__(self, cause: Exception) -> None:
        """Name ``cause``'s registered fault without carrying its message or values."""
        fault = _registered_fault(cause)
        super().__init__(context={"fault": fault})
        self.fault = fault


def _registered_fault(cause: Exception) -> str:
    if isinstance(cause, CadrumoError):
        return get_registered_error_code(cause).code
    if isinstance(cause, ValidationError):
        return RECORD_VALIDATION_FAULT
    return INVALID_VALUE_FAULT


__all__ = [
    "INVALID_VALUE_FAULT",
    "RECORD_VALIDATION_FAULT",
    "LedgerPersistenceConflictError",
    "LedgerWriteRefusedBeforeWriteError",
]
