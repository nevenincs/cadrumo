"""Application-owned capabilities for ledger source imports.

The ledger import action coordinates source parsing and persistence, but it
does not choose a provider implementation or know the secure-object namespace
used by the transaction catalogue.  Those choices are supplied by an outer
composition root through the two capabilities in :class:`LedgerImportPorts`.

The value records in this module are the small application boundary DTOs.  An
inbound adapter may use richer parser records internally, but it must translate
them to these records before handing control to the application action.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol, runtime_checkable

from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.raw_transaction import RawTransaction
from ..operator_actions.models import PreconditionVerdict
from .preconditions import LedgerPreconditionErrorMixin
from .protocols import FinancialProviderProtocol


@dataclass(frozen=True, slots=True)
class LedgerParsedRow:
    """Application view of one parsed source row.

    ``own_account_id`` is the taxpayer's own account the row is bound to at
    import, or ``None`` while the row is account-unassigned.
    """

    raw: RawTransaction
    direction: TransactionDirection
    own_account_id: str | None = None
    operation_date: date | None = None


@dataclass(frozen=True, slots=True)
class LedgerProviderValidation:
    """Application view of provider validation facts."""

    is_valid: bool
    warnings: tuple[str, ...] = ()
    detected_encoding: str | None = None
    detected_dialect: str | None = None
    unavailable_optional_extra: Mapping[str, str | bool] | None = None
    reader_unavailable_verdict: PreconditionVerdict | None = None
    columns_unrecognised: bool = False


class LedgerImportReaderUnavailableError(LedgerPreconditionErrorMixin, TransactionValidationError):
    """Refuse a source whose reading lane needs a model that could not be asked.

    The file is not the problem: the lane that reads it needs the local AI, and
    the runtime does not answer, its model is not installed, or this computer
    cannot run one. The carried verdict says which and, when setup can supply
    it, names the setup action. A subclass, so every caller that handles an
    import validation refusal keeps handling this one.

    ``columns_unrecognised`` states that the source is a table whose columns no
    built-in statement reader recognises, so the reading lane is the one that
    names columns with a model.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
        precondition_verdict: PreconditionVerdict | None = None,
        columns_unrecognised: bool = False,
    ) -> None:
        """Retain the verdict and whether the table's columns went unrecognised."""
        super().__init__(
            message, context=context, translated_message=translated_message, precondition_verdict=precondition_verdict
        )
        self.columns_unrecognised = columns_unrecognised


@runtime_checkable
class LedgerProviderResolverProtocol(Protocol):
    """Resolve one canonical provider ID to an application source port."""

    def resolve(self, *, provider_id: str, path: Path) -> FinancialProviderProtocol | None:
        """Return a source provider, or ``None`` when detection declines it.

        Implementations translate all provider-specific parser errors to the
        application transaction-validation error before they cross this port.
        """
        ...


@runtime_checkable
class TransactionCatalogueLocationProtocol(Protocol):
    """Render the application-facing location of a persisted catalogue."""

    def path_for(self, *, bucket_id: str) -> str:
        """Return the stable display/reference path for one bucket catalogue."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerImportPorts:
    """Required source and catalogue-location capabilities for ledger import."""

    provider_resolver: LedgerProviderResolverProtocol
    catalogue_location: TransactionCatalogueLocationProtocol


__all__ = [
    "LedgerImportPorts",
    "LedgerImportReaderUnavailableError",
    "LedgerParsedRow",
    "LedgerProviderResolverProtocol",
    "LedgerProviderValidation",
    "TransactionCatalogueLocationProtocol",
]
