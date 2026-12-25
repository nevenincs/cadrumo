"""Exact-profile operation for importing local ledger statement files."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import ClassVar, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, NonNegativeInt, PositiveInt, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.model_runs import ModelRunRefusalCode

from ...core.async_cleanup import await_cancellation_complete
from ...core.decimal.grammar import DecimalSeparatorValue
from ...core.errors.error_codes import get_registered_error_code
from ...core.errors.severity import BaseSeverity
from ...core.hashing import sha256_hex
from ...core.hex import Hex64Str
from ...core.i18n.render import tr as render_translation
from ...core.i18n.translatable import Translatable as tr
from ...core.identity.digest import ContentDigest
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.optional_extras import MissingOptionalExtraError
from ...core.parsing.codes import IsoCurrencyCodeText
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.governed_fact_scope import validating_governed_facts
from ...domain.currency.service import CurrencyNormalizationService
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.models import BucketTransactionRef
from ...domain.transactions.own_accounts import (
    OwnAccountHolding,
    OwnAccountId,
    OwnAccountRegister,
    OwnAccountRegisterValidationError,
)
from ..operations.access_resolution import OperationAccessContext, ResolvedOperationAccess
from ..operations.capabilities import RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES
from ..operations.error_detail import served_words_language
from ..operations.execution_actor import OperationExecutionCallerReader, execution_actor_label
from ..operations.models import OperationRequest, OperationTerminalReceipt
from ..operations.next_step import OperationNextStepV1
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_operation_profile
from ..operations.public_period import PublicPeriod
from ..operations.refusal_evidence import OperationRefusalEvidence
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.secret_submission import LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..operator_actions.projection import PreconditionVerdictSnapshot
from ..transactions.diagnostics import LedgerImportDiagnosticKind
from ..user_profile.access_errors import ProfileAccessRefusedError
from .actions_common import require_registered_own_account
from .actions_import import (
    OWN_ACCOUNT_MISMATCH_MESSAGE,
    LedgerProviderID,
    PreparedLedgerSourceImport,
    aggregate_ledger_import_results,
    bind_prepared_import_to_own_account,
    describe_statement_account,
    persist_prepared_ledger_source_import,
    plan_ledger_import_sources,
    prepare_ledger_source_import,
)
from .import_finding_words import (
    mixed_number_format_words,
    paged_refusal_remedy,
    refusal_finding_words,
    row_limit_remedy,
    rows_without_rate_words,
)
from .import_ports import (
    LedgerImportFilesRefusedError,
    LedgerImportInvalidRowsError,
    LedgerImportOwnAccountRequiredError,
    LedgerImportPorts,
    LedgerImportReaderUnavailableError,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
    ProtectedStatementProvider,
    invalid_row_count,
)
from .models import (
    LedgerImportDuplicateRule,
    LedgerImportPreviewRow,
    LedgerImportRateProblem,
    LedgerSourceImportCommand,
    LedgerSourceImportResult,
)
from .own_account_operation import LEDGER_OWN_ACCOUNT_LABEL_MAX, LedgerOwnAccountRequest, apply_own_account_request
from .own_account_ports import OwnAccountRepositoryProtocol
from .persistence_ports import LedgerWriteRefusedBeforeWriteError
from .protocols import (
    BucketEventHistoryCoCommitWriterProtocol,
    FinancialProviderProtocol,
    TransactionCatalogueCoCommitWriterProtocol,
)
from .read_access import resolve_ledger_request_access
from .reading_model_refusal import model_run_refusal_code, reader_refusal_next_step

_FILE_NAME_MAX_LENGTH = 255

LEDGER_IMPORT_OPERATION_DEFINITION_ID = "ledger.import"
MAX_LEDGER_IMPORT_FILES = 128
MAX_LEDGER_IMPORT_REFUSALS = 2 * MAX_LEDGER_IMPORT_FILES
"""Every requested entry and every planned file can each be refused once."""
MAX_LEDGER_IMPORT_OWN_ACCOUNT_CHOICES = 256
"""The registered accounts a refusal for naming no own account lists."""
MAX_LEDGER_IMPORT_ROWS = 30_000
"""The rows one import reads, across its files.

The bound is what one import can do, not what its answer can say: the public
result names at most ``MAX_LEDGER_IMPORT_LISTED_ROWS`` rows whatever the import
holds. Each file's rows are parsed, checked against the stored import keys and
committed in one transaction of the profile store, whose write funnel splits its
SQL statements below the SQLite variable limit. Time and memory grow with the
rows, about 1.2 ms and 32 KiB each when measured, so at this bound one write
took some 36 seconds and 1.2 GB: under half the time a window follows an
operation before it calls the outcome unknown. It holds several
years of a busy account's movements. A file that would take the import past the
bound is refused whole with ``result_limit`` before anything is written, with
words that state the bound and ask for the file in parts."""
MAX_LEDGER_IMPORT_LISTED_ROWS = 256
"""The rows a public import result names in each per-row list.

Transaction references, preview rows, set-aside rows and per-row diagnostics
name the first rows in plan and file order; the counts state every row. The
rows of a written import are read page by page through the ledger list by the
result's ``import_batch_id``."""
MAX_LEDGER_IMPORT_ROW_FINDINGS = 200
"""The invalid-row findings one refused file carries; its counts still state every invalid row."""
MAX_LEDGER_IMPORT_RATE_WORDS = 64
"""The sentences an import serves on rows without a euro value, one per currency and cause."""
MAX_LEDGER_IMPORT_DIAGNOSTICS = MAX_LEDGER_IMPORT_LISTED_ROWS + (2 * MAX_LEDGER_IMPORT_FILES) + 1
"""The listed per-row diagnostics, each file's own, and the one that names rows already stored."""
MAX_LEDGER_IMPORT_EVENTS = 4 * MAX_LEDGER_IMPORT_LISTED_ROWS

type LedgerImportDiagnosticMessage = Literal[
    "transactions.import.message_185962",
    "transactions.import.all_rows_already_in_ledger",
    "transactions.import.some_rows_already_in_ledger",
    "transactions.import.batch_id_collision",
    "transactions.import.message_053465",
    "transactions.import.message_829073",
    "transactions.import.verified",
    "transactions.import.unreadable",
]
# One canonical diagnostic per row already stored. The public result names the
# fact once, for the whole import, and says whether it holds for every row.
_STORED_DUPLICATE_MESSAGE = str(tr("transactions.import.message_082074"))
_ALL_ROWS_STORED_MESSAGE = str(tr("transactions.import.all_rows_already_in_ledger"))
_SOME_ROWS_STORED_MESSAGE = str(tr("transactions.import.some_rows_already_in_ledger"))
_DIAGNOSTIC_MESSAGE_KEYS: dict[str, LedgerImportDiagnosticMessage] = {
    "transactions.import.message_185962": "transactions.import.message_185962",
    "transactions.import.all_rows_already_in_ledger": "transactions.import.all_rows_already_in_ledger",
    "transactions.import.some_rows_already_in_ledger": "transactions.import.some_rows_already_in_ledger",
    "transactions.import.batch_id_collision": "transactions.import.batch_id_collision",
    "transactions.import.message_053465": "transactions.import.message_053465",
    "transactions.import.message_829073": "transactions.import.message_829073",
    "transactions.import.verified": "transactions.import.verified",
    "transactions.import.unreadable": "transactions.import.unreadable",
}


@dataclass(frozen=True, slots=True)
class LedgerImportOperationPorts:
    """The exact-profile services needed by the source-import action."""

    import_ports: LedgerImportPorts
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol
    currency_normalizer: CurrencyNormalizationService
    operation: PinnedAuthorityOperation
    own_accounts: OwnAccountRepositoryProtocol


class LedgerImportOperationPortsFactory(Protocol):
    """Compose import adapters and persistence ports for one profile worker."""

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerImportOperationPorts:
        """Return the source and persistence ports bound to ``bucket_id``."""
        ...


class LedgerImportAccountRegistration(BaseModel):
    """The operator's own words for the account a statement names, when the import registers it.

    The account number is never asked again: it is the one the statement names.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    label: str = Field(min_length=1, max_length=LEDGER_OWN_ACCOUNT_LABEL_MAX)
    holding: OwnAccountHolding


class LedgerImportRequest(BaseModel):
    """Sensitive local file references and import options for one profile.

    Each entry of ``files`` is a statement file or a directory. The operation
    plans a directory into its importable files itself, in a deterministic
    order, so every caller that names the same directory imports the same
    files. The planned files of all entries together are held to
    ``MAX_LEDGER_IMPORT_FILES``.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    files: tuple[Path, ...] = Field(min_length=1, max_length=MAX_LEDGER_IMPORT_FILES)
    provider: LedgerProviderID
    dry_run: bool = False
    verify: bool = False
    verify_source: Path | None = None
    period: PublicPeriod | None = None
    own_account_id: OwnAccountId | None = None
    expected_source_sha256: tuple[ContentDigest, ...] | None = None
    """The digest a preview reported for each file, in ``files`` order; a file whose
    parsed bytes now differ is refused rather than imported. A digest names one
    file's bytes, so an entry that is a directory is refused when paired with one."""
    register_statement_account: LedgerImportAccountRegistration | None = None
    """Register the account the one named file's statement names as an own account, then
    bind the file's rows to it. It takes one file, with no own account chosen: the account
    is the statement's, not the operator's choice. A dry run registers nothing and binds the
    rows to the identity the register would give the account, so its preview is the import
    the same request writes. A statement that names a registered account is bound to it and
    registers nothing."""

    @model_validator(mode="after")
    def _one_digest_per_file(self) -> LedgerImportRequest:
        if self.expected_source_sha256 is not None and len(self.expected_source_sha256) != len(self.files):
            raise ValueError("ledger import expects exactly one source digest per file")
        return self

    @model_validator(mode="after")
    def _registration_is_for_one_written_file(self) -> LedgerImportRequest:
        if self.register_statement_account is None:
            return self
        if self.own_account_id is not None:
            raise ValueError("a statement account is registered only when no own account is chosen")
        if len(self.files) != 1:
            raise ValueError("a statement account is registered from exactly one file")
        return self

    @model_validator(mode="after")
    def _absolute_paths(self) -> LedgerImportRequest:
        # A relative path would resolve against the runtime's working directory, not the caller's.
        named = self.files if self.verify_source is None else (*self.files, self.verify_source)
        if not all(path.is_absolute() for path in named):
            raise ValueError("ledger import paths must be absolute")
        return self


class LedgerImportStreamRequest(BaseModel):
    """Protected intake metadata. The statement travels in the one-use document frame."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    own_account_id: OwnAccountId | None = None
    source_sha256: ContentDigest | None = None
    dry_run: bool = True

    provider: ProtectedStatementProvider = ProtectedStatementProvider.CSV
    verify: ClassVar[bool] = False
    verify_source: ClassVar[None] = None
    period: ClassVar[None] = None
    register_statement_account: ClassVar[None] = None

    @model_validator(mode="after")
    def _require_apply_digest(self) -> LedgerImportStreamRequest:
        if not self.dry_run and self.source_sha256 is None:
            raise ValueError("applying a streamed statement requires its preview digest")
        return self


type _ImportRequest = LedgerImportRequest | LedgerImportStreamRequest


class LedgerImportFileRefusal(BaseModel):
    """Safe file-level refusal identity without parser context or file contents."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_name: str = Field(min_length=1, max_length=_FILE_NAME_MAX_LENGTH)
    reason_code: Literal[
        "transaction_validation",
        "own_account_mismatch",
        "result_limit",
        "source_changed",
        "empty_directory",
        "file_limit",
        "reader_unavailable",
        "format_not_installed",
        "statement_account_missing",
        "invalid_rows",
    ]
    """``empty_directory`` names a requested directory holding no importable file.
    ``file_limit`` names each requested entry of a request whose planned files
    exceed the registered count, of which none is read. ``reader_unavailable``
    names a file whose only reading lane needs a model that could not be asked.
    ``format_not_installed`` names a file of a format whose parser ships in an
    optional extra this installation lacks. ``statement_account_missing`` names
    a file whose statement names no valid account, when its account was to be
    registered from it. ``invalid_rows`` names a file some of whose rows are
    not valid movements, or a statement refused as a whole for a named
    problem; the file is not imported while any row is invalid. ``result_limit``
    names a file that would take the import past ``MAX_LEDGER_IMPORT_ROWS``; none
    of its rows is imported."""
    precondition_verdict: PreconditionVerdictSnapshot | None = None
    """Present exactly for ``reader_unavailable``: the reader probe's verdict,
    naming the local AI setup when setting it up lets the file be read. One
    file of a folder can need it while the others import, so it rides on the
    file rather than refusing the operation."""
    next_step: OperationNextStepV1 | None = None
    """Only for ``reader_unavailable``: the step that lets the file be read, where
    the verdict states one, worded in the worker's language. A role with no
    picked reading model leads to choosing one."""
    reader_setup: ModelRunRefusalCode | None = None
    """Only for ``reader_unavailable``: the setup state of the model the file's reader needs, as the
    agent service stated it, so a surface offers setup rather than a dead end."""
    reader_setup_words: str | None = None
    """Only for ``reader_unavailable``: what sets the reader up, and that the bank's CSV export of the
    same statement imports with no model, worded in the worker's language."""
    columns_unrecognised: bool = False
    """Only for ``reader_unavailable``: the file is a table whose columns no
    built-in statement reader recognises, so only a model could name them. The
    file is said to be unrecognised first; the model is then a way to read it."""
    row_findings: tuple[LedgerImportRowFinding, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_ROW_FINDINGS)
    """Only for ``invalid_rows``: the first invalid rows in file order, each with its field and problem."""
    statement_problems: tuple[LedgerImportStatementProblem, ...] = Field(
        default=(), max_length=len(LedgerImportStatementProblem)
    )
    """Only for ``invalid_rows``: what refuses the statement as a whole, apart from any one row."""
    finding_words: tuple[str, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_ROW_FINDINGS + len(LedgerImportStatementProblem) + 2
    )
    """Only for ``invalid_rows``: each statement problem, a mix of number formats, each named row and how
    many more rows are invalid, worded in the worker's language, so a window shows them as served."""
    mixed_decimal_separator: DecimalSeparatorValue | None = None
    """Only for ``invalid_rows``: the decimal separator every amount was read with, when the statement
    writes some amounts with the other one."""
    remedy_words: str | None = None
    """How to bring the file's movements in, worded in the worker's language: for ``invalid_rows`` of a
    paged statement, which cannot be corrected, and always for ``result_limit``, stating the row bound
    and asking for the file in parts."""
    invalid_row_count: NonNegativeInt = 0
    """Only for ``invalid_rows``: how many rows are invalid, of which ``row_findings`` names the first."""
    valid_row_count: NonNegativeInt = 0
    """Only for ``invalid_rows``: how many rows were read as movements and import once every row is valid."""

    @model_validator(mode="after")
    def _verdict_only_for_reader(self) -> LedgerImportFileRefusal:
        if (self.reason_code == "reader_unavailable") != (self.precondition_verdict is not None):
            raise ValueError("a ledger import file refusal carries a verdict exactly when its reader was unavailable")
        if self.next_step is not None and self.reason_code != "reader_unavailable":
            raise ValueError("a ledger import file refusal serves a step only when its reader was unavailable")
        if (
            self.reader_setup is not None or self.reader_setup_words is not None
        ) and self.reason_code != "reader_unavailable":
            raise ValueError("a ledger import file refusal states a reader setup only when its reader was unavailable")
        if self.columns_unrecognised and self.reason_code != "reader_unavailable":
            raise ValueError("a ledger import file refusal names unread columns only when its reader was unavailable")
        if (self.reason_code == "invalid_rows") != bool(self.row_findings or self.statement_problems):
            raise ValueError(
                "a ledger import file refusal names rows or problems exactly when its statement was invalid"
            )
        counted = bool(
            self.invalid_row_count or self.valid_row_count or self.finding_words or self.mixed_decimal_separator
        )
        if self.reason_code != "invalid_rows" and counted:
            raise ValueError("a ledger import file refusal counts and words rows only when some row was invalid")
        if self.remedy_words is not None and self.reason_code not in {"invalid_rows", "result_limit"}:
            raise ValueError("a ledger import file refusal states a remedy only for invalid rows or the row bound")
        if self.reason_code == "result_limit" and self.remedy_words is None:
            raise ValueError("a ledger import file refusal for the row bound states the bound")
        if self.invalid_row_count < invalid_row_count(self.row_findings):
            raise ValueError("a ledger import file refusal counts at least the invalid rows it names")
        return self


class LedgerImportValidationProjection(BaseModel):
    """Bounded validation facts, with provider warning prose withheld."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    valid: bool
    warning_count: NonNegativeInt
    encoding: str | None = Field(default=None, max_length=32)


class LedgerImportSourceProjection(BaseModel):
    """Safe source verification facts without a caller-controlled path."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    requested: bool
    sha256: ContentDigest | None = None


class LedgerImportSourceDigest(BaseModel):
    """The SHA-256 of the bytes parsed from one planned file, by its position in the plan.

    The plan is the request's entries in order, each directory replaced by its
    importable files, so for a request that names files alone it is the request.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    sha256: ContentDigest


class LedgerImportStatementAccount(BaseModel):
    """The account one planned file's statement names, by mask only.

    ``own_account_id`` is the registered own account the statement names;
    ``registrable`` says the statement names a valid account that no registered
    account has. The full account number never leaves the secure request.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    masked_iban: str = Field(min_length=1, max_length=64)
    own_account_id: OwnAccountId | None = None
    registrable: bool

    @model_validator(mode="after")
    def _registrable_names_no_registered_account(self) -> LedgerImportStatementAccount:
        if self.registrable and self.own_account_id is not None:
            raise ValueError("a statement account that names a registered account is not registrable")
        return self


class LedgerImportSkippedRow(BaseModel):
    """One statement row an import set aside because it moves no money, by its file's position in the plan.

    A zero-amount row is not a movement: it is neither imported nor a reason to
    refuse its statement. ``row`` is its one-based position in the file, header
    rows included. No value from the row is kept.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    row: PositiveInt
    problem: Literal[LedgerImportRowProblem.ZERO_AMOUNT] = LedgerImportRowProblem.ZERO_AMOUNT


class LedgerImportMixedNumberFormat(BaseModel):
    """One read file that writes some amounts with a decimal comma and others with a decimal point.

    ``decimal_separator`` is the one every amount was read with, so an amount
    written the other way may have been read wrongly. ``words`` says so in the
    worker's language.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    file_name: str = Field(min_length=1, max_length=_FILE_NAME_MAX_LENGTH)
    decimal_separator: DecimalSeparatorValue
    words: str = Field(min_length=1, max_length=1024)


class LedgerImportUnconvertedRow(BaseModel):
    """One imported foreign-currency row with no euro value, by its file's position in the plan, and why.

    ``row`` is its one-based position in the file, header rows included. The
    row is imported in its own currency and stays out of every return until it
    has a euro value.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    row: PositiveInt
    currency: IsoCurrencyCodeText
    problem: LedgerImportRateProblem


class LedgerImportLikelyDuplicateMatch(BaseModel):
    """One imported row that may repeat a movement: the movement it matched, and the rule that matched them.

    ``row`` is the row's one-based position in its file, header rows included.
    ``matched_row`` is the position of the matched row when it is an earlier
    row of the same file; without one, ``matched_transaction_id`` names a
    movement the ledger already held. The ``same_date_and_amount`` rule
    compares the effective date and the amount alone, so the two can differ in
    direction, currency, account and concept.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    row: PositiveInt
    transaction_id: Hex64Str
    matched_transaction_id: Hex64Str
    matched_row: PositiveInt | None = None
    rule: LedgerImportDuplicateRule


class LedgerImportOwnAccountChoice(BaseModel):
    """One registered own account an import can name, without its account number."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    own_account_id: OwnAccountId
    label: str = Field(min_length=1, max_length=LEDGER_OWN_ACCOUNT_LABEL_MAX)
    holding: OwnAccountHolding


class LedgerImportPreviewFile(BaseModel):
    """The rows a dry run parsed from one planned file, by its position in the plan.

    These are the values the same import writes, so a misread column shows
    before anything is saved.
    """

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_index: NonNegativeInt
    rows: tuple[LedgerImportPreviewRow, ...] = Field(min_length=1, max_length=MAX_LEDGER_IMPORT_LISTED_ROWS)


class LedgerImportDiagnosticProjection(BaseModel):
    """Allowlisted diagnostic category, translation key, and optional ids."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: LedgerImportDiagnosticKind
    severity: BaseSeverity
    message: LedgerImportDiagnosticMessage
    affected_transaction_ids: tuple[str, ...] = Field(default=(), max_length=1)


class LedgerImportResultProjection(BaseModel):
    """Allowlisted aggregate for the CLI; backend paths and prose stay private."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    rows: NonNegativeInt
    """The movements the read files hold; a row that moves no money is counted in ``zero_amount_row_count`` alone."""
    imported: NonNegativeInt
    skipped: NonNegativeInt
    """The movements not imported because the ledger already holds them."""
    likely_duplicates: NonNegativeInt
    dry_run: bool
    verify: bool
    period: PublicPeriod | None = None
    bucket_id: str
    import_batch_id: Hex64Str | None = None
    bucket_event_ids: tuple[str, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_EVENTS)
    """The events of the listed rows; every row's events are in the bucket history under ``import_batch_id``."""
    imported_transaction_refs: tuple[BucketTransactionRef, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS
    )
    """The first imported rows, of the ``imported`` the import counts."""
    skipped_transaction_refs: tuple[BucketTransactionRef, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS
    )
    """The first rows skipped as already stored, of the ``skipped`` the import counts."""
    likely_duplicate_transaction_refs: tuple[BucketTransactionRef, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS
    )
    """The first likely duplicates, of the ``likely_duplicates`` the import counts."""
    likely_duplicate_matches: tuple[LedgerImportLikelyDuplicateMatch, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS
    )
    """What each of those likely duplicates matched and by which rule, in the same order."""
    validations: tuple[LedgerImportValidationProjection, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    sources: tuple[LedgerImportSourceProjection, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    diagnostics: tuple[LedgerImportDiagnosticProjection, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_DIAGNOSTICS
    )
    refused_files: tuple[LedgerImportFileRefusal, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_REFUSALS)
    source_digests: tuple[LedgerImportSourceDigest, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    statement_accounts: tuple[LedgerImportStatementAccount, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    registered_own_account_id: OwnAccountId | None = None
    """The own account this import added to the register from its statement, when it did."""
    preview_files: tuple[LedgerImportPreviewFile, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    """A dry run's first parsed rows, per file in plan and source order; empty for an import that writes."""
    zero_amount_rows: tuple[LedgerImportSkippedRow, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS)
    """The first rows a read file prints that move no money, set aside rather than imported, in plan and file order."""
    zero_amount_row_count: NonNegativeInt = 0
    """How many rows the read files set aside for moving no money, of which ``zero_amount_rows`` names the first."""
    rows_without_rate: tuple[LedgerImportUnconvertedRow, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_LISTED_ROWS
    )
    """The first imported foreign-currency rows that have no euro value, in plan and file order."""
    rows_without_rate_count: NonNegativeInt = 0
    """How many imported rows have no euro value, of which ``rows_without_rate`` names the first."""
    rows_without_rate_words: tuple[str, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_RATE_WORDS)
    """What leaves those rows without a euro value: one sentence per currency and cause, with its row count."""
    mixed_number_formats: tuple[LedgerImportMixedNumberFormat, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_FILES
    )
    """The read files whose amounts are written in both number formats, in plan order."""
    own_account_choices: tuple[LedgerImportOwnAccountChoice, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_OWN_ACCOUNT_CHOICES
    )
    """Only on a refusal for naming no own account: the registered accounts the import can name."""

    @property
    def settled_effect(self) -> OperationEffect:
        """The mutation effect a receipt must carry.

        A dry run writes nothing, and an import of no row that registered no account writes nothing.
        """
        wrote = self.imported > 0 or self.registered_own_account_id is not None
        return OperationEffect.UPDATED if not self.dry_run and wrote else OperationEffect.NONE

    @model_validator(mode="after")
    def _exact_profile(self) -> LedgerImportResultProjection:
        if self.bucket_id != str(self.profile_id):
            raise ValueError("ledger import result does not belong to its exact profile")
        if any(
            reference.bucket_id != self.bucket_id
            for reference in (
                *self.imported_transaction_refs,
                *self.skipped_transaction_refs,
                *self.likely_duplicate_transaction_refs,
            )
        ):
            raise ValueError("ledger import transaction references do not belong to their exact profile")
        if self.preview_files and not self.dry_run:
            raise ValueError("only a ledger import dry run previews its rows")
        if sum(len(item.rows) for item in self.preview_files) > MAX_LEDGER_IMPORT_LISTED_ROWS:
            raise ValueError("ledger import preview exceeds the listed row bound")
        if self.zero_amount_row_count < len(self.zero_amount_rows):
            raise ValueError("ledger import counts at least the set-aside rows it names")
        if self.rows_without_rate_count < len(self.rows_without_rate):
            raise ValueError("ledger import counts at least the unconverted rows it names")
        return self


@dataclass(frozen=True, slots=True)
class _LedgerImportResultFacts:
    """Typed, allowlisted facts extracted from canonical source results."""

    rows: int
    imported: int
    skipped: int
    likely_duplicates: int
    bucket_id: str
    import_batch_id: str | None
    bucket_event_ids: tuple[str, ...]
    imported_transaction_refs: tuple[BucketTransactionRef, ...]
    skipped_transaction_refs: tuple[BucketTransactionRef, ...]
    likely_duplicate_transaction_refs: tuple[BucketTransactionRef, ...]
    validations: tuple[LedgerImportValidationProjection, ...]
    sources: tuple[LedgerImportSourceProjection, ...]
    diagnostics: tuple[LedgerImportDiagnosticProjection, ...]


class _LedgerImportExecutionFile(BaseModel):
    """Private stored result for one successfully parsed statement."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    file_name: str = Field(min_length=1, max_length=_FILE_NAME_MAX_LENGTH)
    file_index: NonNegativeInt
    source_sha256: ContentDigest | None = None
    result: LedgerSourceImportResult = Field(repr=False)
    skipped_rows: tuple[LedgerImportRowFinding, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_ROWS)
    mixed_number_format: LedgerImportMixedNumberFormat | None = None


class LedgerImportExecutionResult(BaseModel):
    """Private secure-operand result; only its allowlisted projection is public."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    dry_run: bool
    verify: bool
    period: PublicPeriod | None = None
    files: tuple[_LedgerImportExecutionFile, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    refused_files: tuple[LedgerImportFileRefusal, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_REFUSALS)
    statement_accounts: tuple[LedgerImportStatementAccount, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_FILES)
    registered_own_account_id: OwnAccountId | None = None
    rows_without_rate_words: tuple[str, ...] = Field(default=(), max_length=MAX_LEDGER_IMPORT_RATE_WORDS)
    own_account_choices: tuple[LedgerImportOwnAccountChoice, ...] = Field(
        default=(), max_length=MAX_LEDGER_IMPORT_OWN_ACCOUNT_CHOICES
    )


def _safe_file_name(path: Path) -> str:
    name = path.name or "(unnamed)"
    bounded = "".join("_" if ord(character) < 32 or ord(character) == 127 else character for character in name)
    return bounded[:_FILE_NAME_MAX_LENGTH] or "(unnamed)"


def _safe_encoding(value: str | None) -> str | None:
    if value is None or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", value) is None:
        return None
    return value


def _project_result_facts(
    result: LedgerSourceImportResult,
    *,
    bucket_id: str,
) -> _LedgerImportResultFacts:
    """Copy the explicitly public portions of one canonical backend result, naming the first rows."""
    diagnostics: list[LedgerImportDiagnosticProjection] = []
    stored_duplicates = 0
    stored_duplicates_at: int | None = None
    listed_row_diagnostics = 0
    for report in result.diagnostics:
        if report.message == _STORED_DUPLICATE_MESSAGE:
            stored_duplicates += 1
            if stored_duplicates_at is None:
                stored_duplicates_at = len(diagnostics)
            continue
        if report.affected_transaction_ids:
            if listed_row_diagnostics == MAX_LEDGER_IMPORT_LISTED_ROWS:
                continue
            listed_row_diagnostics += 1
        try:
            message = _DIAGNOSTIC_MESSAGE_KEYS[report.message]
            kind = LedgerImportDiagnosticKind(report.kind)
            severity = BaseSeverity(report.severity)
        except (KeyError, ValueError):
            # A new canonical diagnostic value must be deliberately enrolled
            # in this safe public vocabulary before it can cross the boundary.
            raise ValueError("unregistered ledger import diagnostic projection value") from None
        diagnostics.append(
            LedgerImportDiagnosticProjection(
                kind=kind,
                severity=severity,
                message=message,
                affected_transaction_ids=report.affected_transaction_ids,
            ),
        )
    if stored_duplicates_at is not None:
        diagnostics.insert(
            stored_duplicates_at,
            LedgerImportDiagnosticProjection(
                kind=LedgerImportDiagnosticKind.DUPLICATE,
                severity=BaseSeverity.INFO,
                message=_DIAGNOSTIC_MESSAGE_KEYS[
                    _ALL_ROWS_STORED_MESSAGE if stored_duplicates == result.rows else _SOME_ROWS_STORED_MESSAGE
                ],
            ),
        )
    return _LedgerImportResultFacts(
        rows=result.rows,
        imported=result.imported,
        skipped=result.skipped,
        likely_duplicates=result.likely_duplicates,
        bucket_id=bucket_id,
        import_batch_id=result.import_batch_id,
        bucket_event_ids=result.bucket_event_ids[:MAX_LEDGER_IMPORT_EVENTS],
        imported_transaction_refs=result.imported_transaction_refs[:MAX_LEDGER_IMPORT_LISTED_ROWS],
        skipped_transaction_refs=result.skipped_transaction_refs[:MAX_LEDGER_IMPORT_LISTED_ROWS],
        likely_duplicate_transaction_refs=result.likely_duplicate_transaction_refs[:MAX_LEDGER_IMPORT_LISTED_ROWS],
        validations=tuple(
            LedgerImportValidationProjection(
                valid=report.valid,
                warning_count=len(report.warnings),
                encoding=_safe_encoding(report.encoding),
            )
            for report in result.validations
        ),
        sources=tuple(
            LedgerImportSourceProjection(requested=report.requested, sha256=report.sha256) for report in result.sources
        ),
        diagnostics=tuple(diagnostics),
    )


def _aggregate_import_file_results(
    execution: LedgerImportExecutionResult,
) -> LedgerSourceImportResult | None:
    """Return no result, the single source result, or its canonical aggregate."""
    backend_results = tuple(item.result for item in execution.files)
    if not backend_results:
        return None
    if len(backend_results) == 1:
        return backend_results[0]
    return aggregate_ledger_import_results(backend_results)


def _expected_import_effect(
    execution: LedgerImportExecutionResult,
    aggregate: LedgerSourceImportResult | None,
) -> OperationEffect:
    """Derive the public effect from persisted import facts, not the request alone."""
    if execution.dry_run:
        return OperationEffect.NONE
    if execution.registered_own_account_id is not None or (aggregate is not None and aggregate.imported > 0):
        return OperationEffect.UPDATED
    return OperationEffect.NONE


def _empty_import_result_facts(bucket_id: str) -> _LedgerImportResultFacts:
    """Represent an all-refused or empty result without inventing a source row."""
    return _LedgerImportResultFacts(
        rows=0,
        imported=0,
        skipped=0,
        likely_duplicates=0,
        bucket_id=bucket_id,
        import_batch_id=None,
        bucket_event_ids=(),
        imported_transaction_refs=(),
        skipped_transaction_refs=(),
        likely_duplicate_transaction_refs=(),
        validations=(),
        sources=(),
        diagnostics=(),
    )


def _project_import_result_facts(
    aggregate: LedgerSourceImportResult | None,
    *,
    bucket_id: str,
) -> _LedgerImportResultFacts:
    """Apply the safe source-result allowlist or its truthful empty state."""
    if aggregate is None:
        return _empty_import_result_facts(bucket_id)
    return _project_result_facts(aggregate, bucket_id=bucket_id)


def _import_receipt_settles(receipt: OperationTerminalReceipt) -> bool:
    """A success, or a refusal of an import that wrote nothing, carrying its result as detail."""
    if receipt.condition is OperationTerminalCondition.SUCCEEDED:
        return True
    return (
        receipt.condition is OperationTerminalCondition.REFUSED
        and receipt.refusal_ref in _import_refusal_codes()
        and receipt.refusal_detail_ref is not None
        and receipt.effect is OperationEffect.NONE
    )


def project_ledger_import_result(
    result: BaseModel,
    terminal_receipt: OperationTerminalReceipt,
    /,
) -> LedgerImportResultProjection:
    """Project one settled private import without paths or provider prose."""
    if not isinstance(result, LedgerImportExecutionResult):
        raise ValueError("unexpected ledger import execution result")
    if (
        not _import_receipt_settles(terminal_receipt)
        or terminal_receipt.identity.definition_id != LEDGER_IMPORT_OPERATION_DEFINITION_ID
        or terminal_receipt.identity.subject_ref != profile_operation_subject(str(result.profile_id))
    ):
        raise ValueError("ledger import terminal receipt does not match its exact operation")
    bucket_id = str(result.profile_id)
    aggregate = _aggregate_import_file_results(result)
    expected_effect = _expected_import_effect(result, aggregate)
    if terminal_receipt.effect is not expected_effect:
        raise ValueError("ledger import effect does not match its settled import result")
    facts = _project_import_result_facts(aggregate, bucket_id=bucket_id)
    return LedgerImportResultProjection(
        profile_id=result.profile_id,
        rows=facts.rows,
        imported=facts.imported,
        skipped=facts.skipped,
        likely_duplicates=facts.likely_duplicates,
        dry_run=result.dry_run,
        verify=result.verify,
        period=result.period,
        refused_files=result.refused_files,
        source_digests=tuple(
            LedgerImportSourceDigest(file_index=item.file_index, sha256=item.source_sha256)
            for item in result.files
            if item.source_sha256 is not None
        ),
        statement_accounts=result.statement_accounts,
        registered_own_account_id=result.registered_own_account_id,
        zero_amount_rows=tuple(
            LedgerImportSkippedRow(file_index=item.file_index, row=finding.row)
            for item in result.files
            for finding in item.skipped_rows
        )[:MAX_LEDGER_IMPORT_LISTED_ROWS],
        zero_amount_row_count=sum(len(item.skipped_rows) for item in result.files),
        rows_without_rate=tuple(
            LedgerImportUnconvertedRow(
                file_index=item.file_index, row=row.row, currency=row.currency, problem=row.problem
            )
            for item in result.files
            for row in item.result.rows_without_rate
        )[:MAX_LEDGER_IMPORT_LISTED_ROWS],
        rows_without_rate_count=sum(len(item.result.rows_without_rate) for item in result.files),
        rows_without_rate_words=result.rows_without_rate_words,
        mixed_number_formats=tuple(
            item.mixed_number_format for item in result.files if item.mixed_number_format is not None
        ),
        own_account_choices=result.own_account_choices,
        preview_files=_listed_preview_files(result),
        bucket_id=facts.bucket_id,
        import_batch_id=facts.import_batch_id,
        bucket_event_ids=facts.bucket_event_ids,
        imported_transaction_refs=facts.imported_transaction_refs,
        skipped_transaction_refs=facts.skipped_transaction_refs,
        likely_duplicate_transaction_refs=facts.likely_duplicate_transaction_refs,
        likely_duplicate_matches=_listed_duplicate_matches(result),
        validations=facts.validations,
        sources=facts.sources,
        diagnostics=facts.diagnostics,
    )


def _listed_duplicate_matches(execution: LedgerImportExecutionResult) -> tuple[LedgerImportLikelyDuplicateMatch, ...]:
    """What the first ``MAX_LEDGER_IMPORT_LISTED_ROWS`` likely duplicates matched, in plan and file order."""
    matches = ((item.file_index, match) for item in execution.files for match in item.result.likely_duplicate_matches)
    return tuple(
        LedgerImportLikelyDuplicateMatch(
            file_index=file_index,
            row=match.row,
            transaction_id=match.transaction_id,
            matched_transaction_id=match.matched_transaction_id,
            matched_row=match.matched_row,
            rule=match.rule,
        )
        for file_index, match in islice(matches, MAX_LEDGER_IMPORT_LISTED_ROWS)
    )


def _listed_preview_files(execution: LedgerImportExecutionResult) -> tuple[LedgerImportPreviewFile, ...]:
    """A dry run's first ``MAX_LEDGER_IMPORT_LISTED_ROWS`` parsed rows, per file in plan order."""
    if not execution.dry_run:
        return ()
    listed: list[LedgerImportPreviewFile] = []
    room = MAX_LEDGER_IMPORT_LISTED_ROWS
    for item in execution.files:
        rows = item.result.preview_rows[:room]
        if not rows:
            continue
        listed.append(LedgerImportPreviewFile(file_index=item.file_index, rows=rows))
        room -= len(rows)
    return tuple(listed)


def _prepare_import_file(
    path: Path,
    *,
    bucket_id: str,
    actor: str,
    payload: _ImportRequest,
    ports: LedgerImportOperationPorts,
    own_accounts: OwnAccountRegister,
    remaining_row_capacity: int,
    expected_sha256: str | None,
    source_provider: FinancialProviderProtocol | None = None,
) -> PreparedLedgerSourceImport | LedgerImportFileRefusal:
    """Stage one source, or return its safe refusal before persistence."""
    command = LedgerSourceImportCommand(
        bucket_id=bucket_id,
        path=path,
        provider=payload.provider.value,
        dry_run=payload.dry_run,
        verify=payload.verify,
        source=payload.verify_source,
        period=payload.period.to_period() if payload.period is not None else None,
        own_account_id=payload.own_account_id,
        actor=actor,
        source_command=(
            "aeat app ledger import-stream"
            if isinstance(payload, LedgerImportStreamRequest)
            else "aeat app ledger import"
        ),
    )
    try:
        if source_provider is None:
            prepared = prepare_ledger_source_import(
                command,
                ports=ports.import_ports,
                operation=ports.operation,
                own_accounts=own_accounts,
            )
        else:
            prepared = prepare_ledger_source_import(
                command,
                ports=ports.import_ports,
                operation=ports.operation,
                own_accounts=own_accounts,
                source_provider=source_provider,
            )
    except LedgerImportReaderUnavailableError as exc:
        verdict = exc.terminal_precondition_verdict
        if verdict is None:
            return LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="transaction_validation")
        refusal_code = model_run_refusal_code(verdict)
        wording = reader_refusal_next_step(refusal_code)
        setup = _reader_setup(refusal_code)
        language = served_words_language()
        return LedgerImportFileRefusal(
            file_name=_safe_file_name(path),
            reason_code="reader_unavailable",
            precondition_verdict=PreconditionVerdictSnapshot.from_verdict(verdict),
            next_step=None if wording is None else wording(language),
            reader_setup=setup,
            reader_setup_words=_reader_setup_words(setup, locale=language.value),
            columns_unrecognised=exc.columns_unrecognised,
        )
    except MissingOptionalExtraError:
        return LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="format_not_installed")
    except LedgerImportInvalidRowsError as exc:
        return _invalid_rows_refusal(path, exc)
    except TransactionValidationError as exc:
        return LedgerImportFileRefusal(
            file_name=_safe_file_name(path),
            reason_code=(
                "own_account_mismatch"
                if exc.translated_message == OWN_ACCOUNT_MISMATCH_MESSAGE
                else "transaction_validation"
            ),
        )
    if len(prepared.source.parsed_rows) > remaining_row_capacity:
        return LedgerImportFileRefusal(
            file_name=_safe_file_name(path),
            reason_code="result_limit",
            remedy_words=row_limit_remedy(MAX_LEDGER_IMPORT_ROWS, locale=served_words_language().value),
        )
    if expected_sha256 is not None and parsed_source_sha256(prepared) != expected_sha256:
        return LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="source_changed")
    if payload.register_statement_account is not None and prepared.source.statement_account is None:
        return LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="statement_account_missing")
    return prepared


_READER_SETUP_WORDS_LOCALE_KEYS: dict[ModelRunRefusalCode, str] = {
    ModelRunRefusalCode.SERVICE_UNAVAILABLE: "transactions.import.reader_setup.start_local_ai",
    ModelRunRefusalCode.LANE_UNAVAILABLE: "transactions.import.reader_setup.start_local_ai",
    ModelRunRefusalCode.MODEL_NOT_INSTALLED: "transactions.import.reader_setup.download_model",
    ModelRunRefusalCode.NOT_SIGNED_IN: "transactions.import.reader_setup.sign_in",
    ModelRunRefusalCode.NO_SELECTION: "transactions.import.reader_setup.choose_model",
    ModelRunRefusalCode.MODEL_CANNOT_READ_IMAGES: "transactions.import.reader_setup.choose_model",
    ModelRunRefusalCode.MODEL_DOES_NOT_FIT: "transactions.import.reader_setup.choose_model",
}
_READER_SETUP_FALLBACK_LOCALE_KEY = "transactions.import.reader_setup.unavailable"


def _reader_setup(refusal_code: str | None) -> ModelRunRefusalCode | None:
    """The agent service's stated setup state of the reading model, or ``None`` when it stated none it defines."""
    try:
        return None if refusal_code is None else ModelRunRefusalCode(refusal_code)
    except ValueError:
        return None


def _reader_setup_words(setup: ModelRunRefusalCode | None, *, locale: str) -> str:
    """Say how to set up the reading model for ``setup``, offering the CSV export as the alternative."""
    if setup is None:
        return render_translation(_READER_SETUP_FALLBACK_LOCALE_KEY, locale=locale)
    setup_key = _READER_SETUP_WORDS_LOCALE_KEYS.get(setup, _READER_SETUP_FALLBACK_LOCALE_KEY)
    return render_translation(setup_key, locale=locale)


def _invalid_rows_refusal(path: Path, error: LedgerImportInvalidRowsError) -> LedgerImportFileRefusal:
    """Refuse a statement whole, naming each row the reader or the ledger did not take, in served words."""
    named = error.findings[:MAX_LEDGER_IMPORT_ROW_FINDINGS]
    counted = invalid_row_count(error.findings)
    return LedgerImportFileRefusal(
        file_name=_safe_file_name(path),
        reason_code="invalid_rows",
        row_findings=named,
        statement_problems=error.statement_problems,
        mixed_decimal_separator=error.mixed_decimal_separator,
        invalid_row_count=counted,
        valid_row_count=error.valid_row_count,
        finding_words=refusal_finding_words(
            named,
            error.statement_problems,
            counted_invalid_rows=counted,
            mixed_decimal_separator=error.mixed_decimal_separator,
            locale=served_words_language().value,
        ),
        remedy_words=paged_refusal_remedy(named, error.statement_problems, locale=served_words_language().value),
    )


def _mixed_number_format(
    index: int, path: Path, separator: DecimalSeparatorValue | None
) -> LedgerImportMixedNumberFormat | None:
    """Name a read file that writes its amounts in both number formats, in served words."""
    if separator is None:
        return None
    return LedgerImportMixedNumberFormat(
        file_index=index,
        file_name=_safe_file_name(path),
        decimal_separator=separator,
        words=mixed_number_format_words(separator, locale=served_words_language().value),
    )


def parsed_source_sha256(prepared: PreparedLedgerSourceImport) -> str | None:
    """The digest of the bytes the rows were parsed from, or ``None`` when no row carries one."""
    digests = {row.raw.provenance.source_sha256 for row in prepared.source.parsed_rows}
    return digests.pop() if len(digests) == 1 else None


type _StagedImport = tuple[int, Path, PreparedLedgerSourceImport]
"""One parsed statement with its position in the plan and its path."""

type _PlannedFile = tuple[Path, str | None]
"""One file to read, with the digest the request expects of it, if any."""


def _plan_requested_files(
    payload: LedgerImportRequest,
) -> tuple[tuple[_PlannedFile, ...], list[LedgerImportFileRefusal]]:
    """Expand each requested entry into the files to read, in request order.

    A directory is planned by the one function every frontend's import uses,
    so the files chosen and their order do not depend on who submitted. An
    over-long plan is refused whole: reading a part of it would import a
    selection the caller never named.
    """
    planned: list[_PlannedFile] = []
    refusals: list[LedgerImportFileRefusal] = []
    for position, entry in enumerate(payload.files):
        expected = None if payload.expected_source_sha256 is None else payload.expected_source_sha256[position]
        try:
            files = plan_ledger_import_sources(entry, payload.provider)
        except TransactionValidationError:
            refusals.append(LedgerImportFileRefusal(file_name=_safe_file_name(entry), reason_code="empty_directory"))
            continue
        if expected is not None and files != (entry,):
            refusals.append(LedgerImportFileRefusal(file_name=_safe_file_name(entry), reason_code="source_changed"))
            continue
        planned.extend((path, expected) for path in files)
    if len(planned) > MAX_LEDGER_IMPORT_FILES:
        return (), [
            LedgerImportFileRefusal(file_name=_safe_file_name(entry), reason_code="file_limit")
            for entry in payload.files
        ]
    return tuple(planned), refusals


def _compose_staged_imports(
    *,
    bucket_id: str,
    actor: str,
    payload: _ImportRequest,
    operation: PinnedAuthorityOperation,
    ports_factory: LedgerImportOperationPortsFactory,
    content: bytearray | None = None,
) -> tuple[
    LedgerImportOperationPorts,
    list[_StagedImport],
    list[LedgerImportFileRefusal],
]:
    """Compose exact-profile ports and stage admissible source files in plan order."""
    ports = ports_factory(bucket_id=bucket_id, operation=operation)
    if ports.transaction_repository.bucket_id != bucket_id or ports.operation is not operation:
        raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
    if isinstance(payload, LedgerImportStreamRequest):
        if content is None:
            raise ValueError("protected statement content was not admitted")
        return _stage_protected_statement(payload, ports, bucket_id=bucket_id, actor=actor, content=content)
    planned, refusals = _plan_requested_files(payload)
    if payload.register_statement_account is not None and len(planned) > 1:
        # One account is registered from one statement; a folder is not one statement.
        refusals.extend(
            LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="transaction_validation")
            for path, _ in planned
        )
        planned = ()
    own_accounts = ports.own_accounts.load()
    if payload.own_account_id is not None:
        require_registered_own_account(own_accounts, payload.own_account_id)
    staged: list[_StagedImport] = []
    staged_rows = 0
    for index, (path, expected_sha256) in enumerate(planned):
        outcome = _prepare_import_file(
            path,
            bucket_id=bucket_id,
            actor=actor,
            payload=payload,
            ports=ports,
            own_accounts=own_accounts,
            remaining_row_capacity=MAX_LEDGER_IMPORT_ROWS - staged_rows,
            expected_sha256=expected_sha256,
        )
        if isinstance(outcome, LedgerImportFileRefusal):
            refusals.append(outcome)
            continue
        staged_rows += len(outcome.source.parsed_rows)
        staged.append((index, path, outcome))
    if _leaves_rows_unlinked(payload, own_accounts, staged):
        # A row the import names no account for, and whose statement names no
        # registered one, would be stored unlinked from the account it moved
        # through while accounts are registered: the import names its account.
        raise LedgerImportOwnAccountRequiredError(
            translated_message="errors.refused.refused_ledger_import_own_account_required",
            accounts=tuple(own_accounts.accounts),
        )
    return ports, staged, refusals


def _leaves_rows_unlinked(
    payload: LedgerImportRequest, own_accounts: OwnAccountRegister, staged: list[_StagedImport]
) -> bool:
    """Whether an import naming no own account would store a row unlinked while accounts are registered."""
    if payload.own_account_id is not None or payload.register_statement_account is not None:
        return False
    if not own_accounts.accounts:
        return False
    return any(row.own_account_id is None for _, _, prepared in staged for row in prepared.source.parsed_rows)


def _stage_protected_statement(
    payload: LedgerImportStreamRequest,
    ports: LedgerImportOperationPorts,
    *,
    bucket_id: str,
    actor: str,
    content: bytearray,
) -> tuple[LedgerImportOperationPorts, list[_StagedImport], list[LedgerImportFileRefusal]]:
    """Pin the original bytes before constructing the explicitly chosen reader."""
    path = Path(f"protected-statement.{payload.provider.value}")
    digest = sha256_hex(content)
    if payload.source_sha256 is not None and payload.source_sha256 != digest:
        return ports, [], [LedgerImportFileRefusal(file_name=path.name, reason_code="source_changed")]
    provider_factory = ports.import_ports.protected_statement_provider
    if provider_factory is None:
        raise ValueError("protected statement reader is unavailable")
    outcome = _prepare_import_file(
        path,
        bucket_id=bucket_id,
        actor=actor,
        payload=payload,
        ports=ports,
        own_accounts=ports.own_accounts.load(),
        remaining_row_capacity=MAX_LEDGER_IMPORT_ROWS,
        expected_sha256=None,
        source_provider=provider_factory(payload.provider, content),
    )
    if isinstance(outcome, LedgerImportFileRefusal):
        return ports, [], [outcome]
    if parsed_source_sha256(outcome) != digest:
        return ports, [], [LedgerImportFileRefusal(file_name=path.name, reason_code="transaction_validation")]
    return ports, [(0, path, outcome)], []


def _register_statement_account(
    prepared: PreparedLedgerSourceImport,
    *,
    payload: LedgerImportRequest,
    bucket_id: str,
    ports: LedgerImportOperationPorts,
) -> tuple[PreparedLedgerSourceImport, OwnAccountId | None] | None:
    """Bind ``prepared`` to the account its statement names, registering the account when it has none.

    Returns the prepared import with its rows bound and the id of an account this call added, or
    ``None`` when the account could not be registered, in which case nothing was written. A dry
    run writes nothing: it binds the rows to the identity the register would assign next, which
    is part of every row's transaction id and duplicate fingerprint, so the preview counts what
    registering would import rather than what importing with no account would.
    """
    registration = payload.register_statement_account
    statement_account = prepared.source.statement_account
    if registration is None or statement_account is None:
        return prepared, None
    register = ports.own_accounts.load()
    fact = describe_statement_account(prepared, register)
    if fact is not None and fact.own_account_id is not None:
        # Registered since staging, by this operator elsewhere: the statement names that account.
        return bind_prepared_import_to_own_account(prepared, fact.own_account_id), None
    if payload.dry_run:
        return bind_prepared_import_to_own_account(prepared, register.next_account_id()), None
    # The account is held in the one currency its statement's rows move; a statement
    # in several currencies, or none, does not say which.
    currencies = {row.raw.currency for row in prepared.source.parsed_rows}
    if len(currencies) != 1:
        return None
    try:
        with validating_governed_facts(ports.operation):
            added = apply_own_account_request(
                LedgerOwnAccountRequest(
                    profile_id=payload.profile_id,
                    action="add",
                    label=registration.label,
                    holding=registration.holding,
                    iban=statement_account,
                    currency=next(iter(currencies)),
                ),
                bucket_id=bucket_id,
                repository=ports.own_accounts,
                authority=ports.operation,
            )
    except OwnAccountRegisterValidationError:
        return None
    if added.own_account_id is None:
        return None
    return bind_prepared_import_to_own_account(prepared, added.own_account_id), added.own_account_id


def _statement_account_facts(
    staged: list[_StagedImport],
    *,
    ports: LedgerImportOperationPorts,
) -> tuple[LedgerImportStatementAccount, ...]:
    """The account each staged statement names, against the register as it now stands."""
    register = ports.own_accounts.load()
    facts = ((index, describe_statement_account(prepared, register)) for index, _, prepared in staged)
    return tuple(
        LedgerImportStatementAccount(
            file_index=index,
            masked_iban=fact.masked_iban,
            own_account_id=fact.own_account_id,
            registrable=fact.registrable,
        )
        for index, fact in facts
        if fact is not None
    )


def _persist_staged_imports(
    *,
    bucket_id: str,
    payload: _ImportRequest,
    ports: LedgerImportOperationPorts,
    staged: list[_StagedImport],
    refusals: list[LedgerImportFileRefusal],
    operation: PinnedAuthorityOperation,
) -> LedgerImportExecutionResult:
    """Persist staged imports in order and append persistence refusals afterward."""
    files: list[_LedgerImportExecutionFile] = []
    registered_own_account_id: OwnAccountId | None = None
    persisted: list[_StagedImport] = []
    for index, path, prepared in staged:
        if isinstance(payload, LedgerImportRequest) and payload.register_statement_account is not None:
            registered = _register_statement_account(prepared, payload=payload, bucket_id=bucket_id, ports=ports)
            if registered is None:
                refusals.append(
                    LedgerImportFileRefusal(file_name=_safe_file_name(path), reason_code="transaction_validation"),
                )
                continue
            prepared, registered_own_account_id = registered
        persisted.append((index, path, prepared))
        try:
            result = persist_prepared_ledger_source_import(
                prepared,
                transaction_repository=ports.transaction_repository,
                bucket_event_repository=ports.bucket_event_repository,
                currency_normalizer=ports.currency_normalizer,
                operation=operation,
            )
        except LedgerImportInvalidRowsError as exc:
            # A row read as a movement but the ledger does not hold it as one.
            refusals.append(_invalid_rows_refusal(path, exc))
            continue
        except (TransactionValidationError, LedgerWriteRefusedBeforeWriteError):
            refusals.append(
                LedgerImportFileRefusal(
                    file_name=_safe_file_name(path),
                    reason_code="transaction_validation",
                ),
            )
            continue
        files.append(
            _LedgerImportExecutionFile(
                file_name=_safe_file_name(path),
                file_index=index,
                source_sha256=parsed_source_sha256(prepared),
                skipped_rows=prepared.source.set_aside_rows,
                mixed_number_format=_mixed_number_format(index, path, prepared.source.mixed_decimal_separator),
                result=(
                    result.model_copy(update={"preview_rows": ()})
                    if isinstance(payload, LedgerImportStreamRequest)
                    else result
                ),
            )
        )
    return LedgerImportExecutionResult(
        profile_id=payload.profile_id,
        dry_run=payload.dry_run,
        verify=payload.verify,
        period=payload.period,
        files=tuple(files),
        refused_files=tuple(refusals),
        statement_accounts=_statement_account_facts(persisted, ports=ports)
        if isinstance(payload, LedgerImportRequest)
        else (),
        registered_own_account_id=registered_own_account_id,
        rows_without_rate_words=rows_without_rate_words(
            (row for item in files for row in item.result.rows_without_rate),
            locale=served_words_language().value,
        )[:MAX_LEDGER_IMPORT_RATE_WORDS],
    )


def _nothing_importable(payload: _ImportRequest, execution: LedgerImportExecutionResult) -> bool:
    """Whether a named-file import read no row it could import and registered no account.

    Either every file was refused, or the files that were read held only rows set
    aside for moving no money. A file whose rows are all stored already still read
    rows, so re-importing it is not refused.
    """
    if not isinstance(payload, LedgerImportRequest) or execution.registered_own_account_id is not None:
        return False
    if not execution.files:
        return bool(execution.refused_files)
    return all(item.result.rows == 0 for item in execution.files) and any(item.skipped_rows for item in execution.files)


async def _refuse_import(
    context: OperationExecutorContext,
    execution: LedgerImportExecutionResult,
    error_type: type[LedgerImportFilesRefusedError | LedgerImportOwnAccountRequiredError],
) -> OperationRefusalEvidence:
    """Settle the import refused with nothing written, its result kept as the refusal's detail."""
    detail_ref = await context.operands.put(execution, written_at=now())
    await context.events.effect(OperationEffect.NONE)
    return OperationRefusalEvidence(refusal_code=get_registered_error_code(error_type).code, detail_ref=detail_ref)


def _import_refusal_codes() -> frozenset[str]:
    """The refusals a named-file import settles with its result as detail."""
    return frozenset(
        get_registered_error_code(error_type).code
        for error_type in (LedgerImportFilesRefusedError, LedgerImportOwnAccountRequiredError)
    )


async def _publish_staged_imports(
    context: OperationExecutorContext,
    *,
    bucket_id: str,
    payload: _ImportRequest,
    ports: LedgerImportOperationPorts,
    staged: list[_StagedImport],
    refusals: list[LedgerImportFileRefusal],
) -> str | OperationRefusalEvidence:
    """Publish a dry-run result, or refuse an import with nothing to import, without entering COMMIT."""
    execution = await asyncio.to_thread(
        _persist_staged_imports,
        bucket_id=bucket_id,
        payload=payload,
        ports=ports,
        staged=staged,
        refusals=refusals,
        operation=context.authority_operation,
    )
    if _nothing_importable(payload, execution):
        return await _refuse_import(context, execution, LedgerImportFilesRefusedError)
    reference = await context.operands.put(execution, written_at=now())
    await context.events.effect(OperationEffect.NONE)
    return reference


async def _commit_staged_imports(
    context: OperationExecutorContext,
    *,
    bucket_id: str,
    payload: _ImportRequest,
    ports: LedgerImportOperationPorts,
    staged: list[_StagedImport],
    refusals: list[LedgerImportFileRefusal],
) -> str | OperationRefusalEvidence:
    """Settle the irreversible import with UNKNOWN then its measured final effect."""
    async with context.cancellation.irreversible_section():
        await context.events.effect(OperationEffect.UNKNOWN)
        execution = await asyncio.to_thread(
            _persist_staged_imports,
            bucket_id=bucket_id,
            payload=payload,
            ports=ports,
            staged=staged,
            refusals=refusals,
            operation=context.authority_operation,
        )
        if _nothing_importable(payload, execution):
            # Nothing was written: no file imported a row and no account was registered.
            return await _refuse_import(context, execution, LedgerImportFilesRefusedError)
        effect = (
            OperationEffect.UPDATED
            if execution.registered_own_account_id is not None
            or any(item.result.imported > 0 for item in execution.files)
            else OperationEffect.NONE
        )
        reference = await context.operands.put(execution, written_at=now())
        await context.events.effect(effect)
        return reference


class LedgerImportExecutor:
    """Stage source bytes first, then persist pinned parsed rows under COMMIT."""

    def __init__(
        self,
        ports: LedgerImportOperationPortsFactory,
        *,
        execution_caller_reader: OperationExecutionCallerReader | None = None,
    ) -> None:
        """Retain the explicit profile-aware composition capability."""
        self._ports = ports
        self._execution_caller_reader = execution_caller_reader

    async def execute(
        self, request: OperationRequest[_ImportRequest], context: OperationExecutorContext
    ) -> str | OperationRefusalEvidence:
        """Parse before the fresh local-write guard and publish a private result."""
        payload = request.payload
        bucket_id = str(payload.profile_id)
        streamed = isinstance(payload, LedgerImportStreamRequest)
        definition_id = (
            LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID if streamed else LEDGER_IMPORT_OPERATION_DEFINITION_ID
        )
        if request.definition_id != definition_id:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(definition_id)
        actor = execution_actor_label(self._execution_caller_reader, context, supplied=bucket_id)
        if streamed:
            async with context.ephemeral_secret.consume_document() as content:
                ports, staged, refusals = await await_cancellation_complete(
                    self._stage(payload, context, actor=actor, content=content),
                    task_name="ledger-import-stream-read",
                )
        else:
            try:
                ports, staged, refusals = await self._stage(payload, context, actor=actor)
            except LedgerImportOwnAccountRequiredError as exc:
                refused = LedgerImportExecutionResult(
                    profile_id=payload.profile_id,
                    dry_run=payload.dry_run,
                    verify=payload.verify,
                    period=payload.period,
                    own_account_choices=tuple(
                        LedgerImportOwnAccountChoice(
                            own_account_id=account.own_account_id, label=account.label, holding=account.holding
                        )
                        for account in exc.accounts[:MAX_LEDGER_IMPORT_OWN_ACCOUNT_CHOICES]
                    ),
                )
                return await _refuse_import(context, refused, LedgerImportOwnAccountRequiredError)
        if payload.dry_run or not staged:
            return await await_cancellation_complete(
                _publish_staged_imports(
                    context,
                    bucket_id=bucket_id,
                    payload=payload,
                    ports=ports,
                    staged=staged,
                    refusals=refusals,
                ),
                task_name="ledger-import-preview" if payload.dry_run else "ledger-import-refusals",
            )
        return await await_cancellation_complete(
            _commit_staged_imports(
                context,
                bucket_id=bucket_id,
                payload=payload,
                ports=ports,
                staged=staged,
                refusals=refusals,
            ),
            task_name="ledger-import-publication",
        )

    async def _stage(
        self,
        payload: _ImportRequest,
        context: OperationExecutorContext,
        *,
        actor: str,
        content: bytearray | None = None,
    ) -> tuple[LedgerImportOperationPorts, list[_StagedImport], list[LedgerImportFileRefusal]]:
        return await asyncio.to_thread(
            _compose_staged_imports,
            bucket_id=str(payload.profile_id),
            actor=actor,
            payload=payload,
            operation=context.authority_operation,
            ports_factory=self._ports,
            content=content,
        )


def build_ledger_import_definition(
    ports: LedgerImportOperationPortsFactory,
    *,
    execution_caller_reader: OperationExecutionCallerReader | None = None,
) -> OperationDefinition:
    """Declare a durable, exact-profile local import with honest effects."""
    return build_single_phase_definition(
        person_act=OperationPersonAct.NONE,
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        request_type=LedgerImportRequest,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=LedgerImportExecutionResult,
        executor_type=LedgerImportExecutor,
        build=lambda: LedgerImportExecutor(ports, execution_caller_reader=execution_caller_reader),
        capabilities=RECORDED_IDEMPOTENT_SECURE_INPUT_UPDATE_CAPABILITIES,
        refusal_detail_codes=_import_refusal_codes(),
    )


def resolve_ledger_import_access(
    request: OperationRequest[BaseModel], context: OperationAccessContext, /
) -> ResolvedOperationAccess:
    """Require whole-profile read access and COMMIT only for a persisted import."""
    return resolve_ledger_request_access(
        request,
        context,
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        request_type=LedgerImportRequest,
        commits=lambda payload: not payload.dry_run,
    )


def build_ledger_import_registration(
    definition: OperationDefinition,
) -> OperationPublicDefinitionRegistrationV1:
    """Bind the private request and its allowlisted public result projection."""
    return OperationPublicDefinitionRegistrationV1.compose_request_result(
        definition=definition,
        public_result_type=LedgerImportResultProjection,
        result_projector=project_ledger_import_result,
        access_resolver=resolve_ledger_import_access,
    )


__all__ = [
    "LEDGER_IMPORT_OPERATION_DEFINITION_ID",
    "LedgerImportAccountRegistration",
    "LedgerImportDiagnosticProjection",
    "LedgerImportExecutor",
    "LedgerImportFileRefusal",
    "LedgerImportOperationPorts",
    "LedgerImportOperationPortsFactory",
    "LedgerImportPreviewFile",
    "LedgerImportRequest",
    "LedgerImportResultProjection",
    "LedgerImportSourceProjection",
    "LedgerImportStatementAccount",
    "LedgerImportStreamRequest",
    "LedgerImportValidationProjection",
    "build_ledger_import_definition",
    "build_ledger_import_registration",
    "project_ledger_import_result",
    "resolve_ledger_import_access",
]
