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

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from pydantic import BaseModel, PositiveInt

from ...core.decimal.grammar import DecimalSeparatorValue
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.transactions.enums import TransactionDirection
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.own_accounts import OwnBankAccount
from ...domain.transactions.raw_transaction import RawTransaction
from ..operator_actions.models import PreconditionVerdict
from .preconditions import LedgerPreconditionErrorMixin

if TYPE_CHECKING:
    from .protocols import FinancialProviderProtocol


class ProtectedStatementProvider(StrEnum):
    """Statement formats with supported protected-byte readers."""

    CSV = "csv"
    PDF = "pdf"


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
    statement_problem: LedgerImportStatementProblem | None = None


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


class LedgerImportRowField(StrEnum):
    """The statement field a refused row could not supply."""

    BOOKED_DATE = "booked_date"
    VALUE_DATE = "value_date"
    OPERATION_DATE = "operation_date"
    AMOUNT = "amount"
    DIRECTION = "direction"
    CURRENCY = "currency"
    DESCRIPTION = "description"


class LedgerImportRowProblem(StrEnum):
    """Why a statement row is not a movement the ledger can hold."""

    MISSING = "missing"
    """The row leaves a field blank that every movement needs."""
    UNREADABLE = "unreadable"
    """The row prints a value the field's format does not read."""
    ZERO_AMOUNT = "zero_amount"
    """The row's amount is zero, so it moves no money."""
    INVALID = "invalid"
    """The row's values do not form a movement, for a reason no one field names."""
    UNCONFIRMED = "unconfirmed"
    """The row prints no value for the field, and no printed balance confirms the one read."""
    UNACCOUNTED = "unaccounted"
    """The row prints a date and an amount that no movement read from the statement accounts for."""


class LedgerImportStatementProblem(StrEnum):
    """Why a statement as a whole cannot be imported, apart from any one row."""

    DATE_ORDER_CONFLICT = "date_order_conflict"
    """The statement prints dates in both day-month and month-day order."""
    BALANCES_CONTRADICTED = "balances_contradicted"
    """The printed balances do not follow from the movements read."""
    NO_MOVEMENT = "no_movement"
    """No movement read for the statement is printed on it."""
    PAGES_UNREAD = "pages_unread"
    """Some page carries no text and could not be transcribed, so the statement would import incomplete."""
    COLUMNS_UNRECOGNISED = "columns_unrecognised"
    """The table's header names no date, amount and description columns."""
    NO_DATA_ROWS = "no_data_rows"
    """The table holds no row below its header."""
    TABLE_UNREADABLE = "table_unreadable"
    """The file is not a readable delimited table."""


TABLE_STATEMENT_PROBLEMS: frozenset[LedgerImportStatementProblem] = frozenset(
    {
        LedgerImportStatementProblem.COLUMNS_UNRECOGNISED,
        LedgerImportStatementProblem.NO_DATA_ROWS,
        LedgerImportStatementProblem.TABLE_UNREADABLE,
    }
)
"""Problems of a table as a whole, which the person can correct in the file and import again."""


class LedgerImportRowFinding(BaseModel):
    """One statement row that is not a valid movement: where it is, which field, and why.

    ``row`` is the row's one-based position in the file as a spreadsheet or
    text editor numbers it, header rows included. In a paged document such as a
    PDF statement ``page`` names the page and ``row`` the line's one-based
    position among that page's printed lines. ``field`` is ``None`` only for
    :attr:`LedgerImportRowProblem.INVALID` and
    :attr:`LedgerImportRowProblem.UNACCOUNTED`. No value from the row is kept.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    page: PositiveInt | None = None
    row: PositiveInt
    field: LedgerImportRowField | None
    problem: LedgerImportRowProblem


def invalid_row_count(findings: tuple[LedgerImportRowFinding, ...]) -> int:
    """How many distinct rows ``findings`` name; one row can carry several findings."""
    return len({(finding.page, finding.row) for finding in findings})


class LedgerImportInvalidRowsError(TransactionValidationError):
    """Refuse a statement some of whose rows are not valid movements, naming every one.

    The file is refused whole while any row is invalid, so nothing it holds is
    imported in part; ``findings`` lists every invalid row in file order and
    ``valid_row_count`` how many rows were read as movements.
    ``statement_problems`` names what refuses the statement as a whole, apart
    from any one row; a statement can be refused for those alone.
    ``mixed_decimal_separator`` is the separator the amounts were read with when
    the statement prints both, which is why the rows written the other way are
    invalid.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        findings: tuple[LedgerImportRowFinding, ...],
        valid_row_count: int,
        statement_problems: tuple[LedgerImportStatementProblem, ...] = (),
        mixed_decimal_separator: DecimalSeparatorValue | None = None,
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
    ) -> None:
        """Retain the findings, the statement problems and the count of rows that were read."""
        super().__init__(message, context=context, translated_message=translated_message)
        self.findings = findings
        self.valid_row_count = valid_row_count
        self.statement_problems = statement_problems
        self.mixed_decimal_separator = mixed_decimal_separator


class LedgerImportFilesRefusedError(TransactionValidationError):
    """Refuse an import every one of whose files was refused, so it read nothing into the ledger.

    The refusal's detail names each file and why, as a partly refused import does.
    """


class LedgerImportOwnAccountRequiredError(TransactionValidationError):
    """Refuse an import that names no own account while the profile registers some.

    Rows imported with no account would be stored unlinked from the account they
    moved through; the refusal's detail lists the registered accounts to choose from.
    """

    def __init__(
        self,
        message: str | None = None,
        *,
        accounts: tuple[OwnBankAccount, ...],
        context: Mapping[str, object] | None = None,
        translated_message: str | None = None,
    ) -> None:
        """Retain the registered accounts the import can name."""
        super().__init__(message, context=context, translated_message=translated_message)
        self.accounts = accounts


@runtime_checkable
class LedgerProviderResolverProtocol(Protocol):
    """Resolve one canonical provider ID to an application source port."""

    def resolve(
        self, *, provider_id: str, path: Path, operation: PinnedAuthorityOperation
    ) -> FinancialProviderProtocol | None:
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
    protected_statement_provider: (
        Callable[[ProtectedStatementProvider, bytearray], FinancialProviderProtocol] | None
    ) = None


__all__ = [
    "TABLE_STATEMENT_PROBLEMS",
    "LedgerImportFilesRefusedError",
    "LedgerImportInvalidRowsError",
    "LedgerImportOwnAccountRequiredError",
    "LedgerImportPorts",
    "LedgerImportReaderUnavailableError",
    "LedgerImportRowField",
    "LedgerImportRowFinding",
    "LedgerImportRowProblem",
    "LedgerImportStatementProblem",
    "LedgerParsedRow",
    "LedgerProviderResolverProtocol",
    "LedgerProviderValidation",
    "TransactionCatalogueLocationProtocol",
    "invalid_row_count",
]
