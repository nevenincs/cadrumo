"""Ledger source import services for bucket-scoped transaction catalogues.

Provider rows arrive through the
:class:`~cadrumo.application.ledger.protocols.ParsedLedgerRowProtocol` port.
This module classifies them against what the stored ledger holds of their
keys, read by key whatever the ledger's size, persists imported
:class:`~cadrumo.domain.transactions.models.Transaction` instances,
records ``LEDGER_TRANSACTION_IMPORTED`` bucket events, and returns
:class:`~cadrumo.application.ledger.models.LedgerImportOperationResult` or
:class:`~cadrumo.application.ledger.models.LedgerSourceImportResult`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Final, NamedTuple

from pydantic import ValidationError

from ...core.decimal.grammar import DecimalSeparatorValue
from ...core.directory_scan import DirectoryEntryKind, scan_directory
from ...core.errors.hierarchy import InternalInvariantError
from ...core.errors.severity import BaseSeverity
from ...core.external_constants import (
    CSV_EXTENSIONS,
    DEFAULT_CURRENCY,
    OFX_EXTENSION,
    PDF_EXTENSION,
    QFX_EXTENSION,
    XLS_EXTENSION,
    XLSX_EXTENSION,
)
from ...core.hashing import canonical_json_bytes, sha256_file, sha256_hex
from ...core.i18n.render import tr as render_translation
from ...core.i18n.translatable import Translatable as tr
from ...core.iban import mask_iban, normalise_iban
from ...core.logging import get_logger
from ...core.optional_extras import OFX_EXTRA, OptionalExtra, optional_extra_available
from ...core.period import Period
from ...domain.buckets.event import BucketEvent, BucketEventObjectType, BucketEventType
from ...domain.buckets.event_repository import emit_bucket_events
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.currency.errors import ExchangeRateProviderError
from ...domain.currency.models import CurrencyNormalizationStatus, MonetaryAmount, NormalizedAmount
from ...domain.currency.service import CurrencyNormalizationService
from ...domain.transactions.errors import TransactionValidationError
from ...domain.transactions.import_fingerprints import (
    StoredImportKeys,
    derive_import_fingerprint,
    derive_movement_day_key,
)
from ...domain.transactions.models import BucketTransactionRef, Transaction, derive_transaction_id
from ...domain.transactions.own_accounts import (
    OwnAccountRegister,
    OwnBankAccount,
)
from ...domain.transactions.raw_transaction import RawTransaction
from ...domain.transactions.repository import ImportSummary
from ..transactions.diagnostics import (
    LedgerImportDiagnostic,
    LedgerImportDiagnosticKind,
    build_ledger_import_diagnostic,
)
from ..transactions.import_classification import classify_import_row
from ..transactions.import_diagnostics import import_ledger_with_diagnostics
from .actions_common import (
    build_ledger_bucket_event,
    commit_with_guarded_events,
    normalise_timestamp,
    require_registered_own_account,
    resolve_bucket_event_repository,
    resolve_transaction_repository,
)
from .fx_value_consistency import require_consistent_fx_value
from .import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportPorts,
    LedgerImportReaderUnavailableError,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerParsedRow,
)
from .models import (
    LedgerImportDiagnosticReport,
    LedgerImportLikelyDuplicate,
    LedgerImportOperationResult,
    LedgerImportPreviewOutcome,
    LedgerImportPreviewRow,
    LedgerImportRateProblem,
    LedgerImportRowWithoutRate,
    LedgerSourceImportCommand,
    LedgerSourceImportResult,
    LedgerSourceValidationReport,
    LedgerSourceVerificationReport,
)
from .protocols import (
    BucketEventHistoryCoCommitWriterProtocol,
    FinancialProviderProtocol,
    ParsedLedgerRowProtocol,
    ProviderValidationProtocol,
    TransactionCatalogueCoCommitWriterProtocol,
    TransactionInsertWriterProtocol,
)

#: Refusal message of a statement that names another own account than the chosen one.
OWN_ACCOUNT_MISMATCH_MESSAGE: Final[str] = "errors.transaction.ledger_import_own_account_mismatch"


class LedgerProviderID(StrEnum):
    """Canonical provider ID strings accepted by the ledger import dispatch.

    Each token names the parser it selects: ``auto`` is the only token that
    runs detection, and a format token never stands for another format. No
    token names a bank: ``pdf`` reads a PDF statement of any bank's layout.
    """

    AUTO = "auto"
    CSV = "csv"
    OFX = "ofx"
    QFX = "qfx"
    XLSX = "xlsx"
    XLS = "xls"
    PDF = "pdf"


_FORMAT_EXTRAS: Final[Mapping[LedgerProviderID, OptionalExtra]] = {
    LedgerProviderID.OFX: OFX_EXTRA,
    LedgerProviderID.QFX: OFX_EXTRA,
}
"""The formats whose parser ships in an optional extra; every other format's parser is in the core."""


_FORMAT_EXTENSIONS: Final[Mapping[LedgerProviderID, frozenset[str]]] = {
    LedgerProviderID.CSV: CSV_EXTENSIONS,
    LedgerProviderID.OFX: frozenset({OFX_EXTENSION}),
    LedgerProviderID.QFX: frozenset({QFX_EXTENSION}),
    LedgerProviderID.XLSX: frozenset({XLSX_EXTENSION}),
    LedgerProviderID.XLS: frozenset({XLS_EXTENSION}),
    LedgerProviderID.PDF: frozenset({PDF_EXTENSION}),
}
"""The file extensions each format token reads, dot-prefixed and lower-case; ``auto`` has none of its own."""


def installed_ledger_extensions() -> tuple[tuple[LedgerProviderID, str], ...]:
    """Return each installed format's file extensions, without the dot, as ``(format, extension)`` pairs.

    The pairs follow :func:`installed_ledger_providers` and, within a format,
    sort by extension, so a surface that lists them never names a file kind
    the import would refuse for want of its parser.
    """
    return tuple(
        (provider, extension.removeprefix("."))
        for provider in installed_ledger_providers()
        for extension in sorted(_FORMAT_EXTENSIONS.get(provider, ()))
    )


def installed_ledger_providers() -> tuple[LedgerProviderID, ...]:
    """Return the formats this installation parses, in the enum's order.

    A format whose parser lives in an optional extra is offered only where that
    extra is installed, so a surface never offers a format the import would
    refuse for want of its parser.
    """
    return tuple(
        provider
        for provider in LedgerProviderID
        if (extra := _FORMAT_EXTRAS.get(provider)) is None or optional_extra_available(extra)
    )


class _ImportRowPlan(NamedTuple):
    """Per-row outcome of evaluating an import batch against a catalogue.

    ``imported`` rows are new movements; ``skipped_refs`` rows already
    exist (a confident fingerprint match â€” re-import or cross-format
    re-export of a row already present); ``likely_duplicate_refs`` rows
    are imported but share an effective date and amount with a row already
    stored or earlier in the same batch, so the operator is warned;
    ``likely_duplicate_matches`` names what each of them matched.
    ``rows_without_rate`` names the imported rows that have no euro value.
    """

    imported: tuple[Transaction, ...]
    skipped_refs: tuple[BucketTransactionRef, ...]
    likely_duplicate_refs: tuple[BucketTransactionRef, ...]
    likely_duplicate_matches: tuple[LedgerImportLikelyDuplicate, ...]
    rows_without_rate: tuple[LedgerImportRowWithoutRate, ...]


class _PreparedSourceImport(NamedTuple):
    """Validated source rows and the reports produced before persistence."""

    parsed_rows: tuple[ParsedLedgerRowProtocol, ...]
    validation: ProviderValidationProtocol
    source_verification: LedgerSourceVerificationReport
    statement_account: str | None = None
    """The canonical IBAN the whole statement names, held privately; never projected whole."""
    set_aside_rows: tuple[LedgerImportRowFinding, ...] = ()
    """The rows the statement prints that move no money, so they are named rather than imported."""
    mixed_decimal_separator: DecimalSeparatorValue | None = None
    """The separator every amount was read with, only when the statement prints both."""


@dataclass(frozen=True, slots=True, repr=False)
class ImportRowKeys:
    """The keys one parsed row is looked up, classified and recorded by, derived once per import."""

    transaction_id: str
    import_fingerprint: str
    day_key: str


def import_row_keys(parsed_rows: Iterable[ParsedLedgerRowProtocol]) -> tuple[ImportRowKeys, ...]:
    """Derive the transaction id, re-import fingerprint and day key of each parsed row, in order."""
    rows = tuple(parsed_rows)
    transaction_ids = [derive_transaction_id(parsed.raw, own_account_id=parsed.own_account_id) for parsed in rows]
    fingerprints = [
        derive_import_fingerprint(parsed.raw, direction=parsed.direction, own_account_id=parsed.own_account_id)
        for parsed in rows
    ]
    day_keys = [derive_movement_day_key(parsed.raw) for parsed in rows]
    return tuple(
        ImportRowKeys(transaction_id=transaction_id, import_fingerprint=fingerprint, day_key=day_key)
        for transaction_id, fingerprint, day_key in zip(transaction_ids, fingerprints, day_keys, strict=True)
    )


@dataclass(frozen=True, slots=True, repr=False)
class PreparedLedgerSourceImport:
    """One parsed statement held in memory until the caller authorizes commit.

    Parsed transaction facts are excluded from ``repr`` and are never a
    persistence format. The exact rows prepared from the source path are the
    rows later committed, even if that path changes in between.
    """

    command: LedgerSourceImportCommand = dataclass_field(repr=False)
    ports: LedgerImportPorts = dataclass_field(repr=False)
    source: _PreparedSourceImport = dataclass_field(repr=False)


def _source_jurisdiction_from_raw_fields(raw_fields: Mapping[str, str]) -> str | None:
    """Read canonical source-jurisdiction provenance from provider raw fields."""
    for header, value in raw_fields.items():
        normalized_header = " ".join(header.replace("\ufeff", "").replace("_", " ").replace("-", " ").lower().split())
        if normalized_header != "source jurisdiction":
            continue
        normalized_value = value.strip()
        return normalized_value or None
    return None


def apply_fx_conversion(
    raw: RawTransaction,
    currency_normalizer: CurrencyNormalizationService | None,
) -> tuple[Decimal | None, Decimal | None, str | None, str | None]:
    """Return ``(fx_rate, value_in_eur, rate_source, rate_date_iso)`` for a raw row.

    EUR-native rows and non-EUR rows with no normalizer / a missing rate yield
    all ``None``, preserving the coupling invariant on
    :class:`~cadrumo.domain.transactions.models.Transaction`.
    """
    if raw.currency == DEFAULT_CURRENCY or currency_normalizer is None:
        return (None, None, None, None)
    return _fx_fields(_normalized_amount(raw, currency_normalizer))


def _rate_date(raw: RawTransaction) -> date:
    return raw.value_date or raw.booked_date


def _normalized_amount(raw: RawTransaction, currency_normalizer: CurrencyNormalizationService) -> NormalizedAmount:
    return currency_normalizer.normalize(MonetaryAmount(amount=raw.amount, currency=raw.currency), _rate_date(raw))


def _fx_fields(result: NormalizedAmount) -> tuple[Decimal | None, Decimal | None, str | None, str | None]:
    """The stored conversion fields of ``result``, all ``None`` without a rate."""
    if result.status is not CurrencyNormalizationStatus.NORMALIZED or result.rate is None or result.eur_amount is None:
        return (None, None, None, None)
    # value_in_eur is the non-negative EUR magnitude; flow is carried solely by
    # direction (Transaction.value_in_eur rejects negatives).
    rate_date_iso = result.rate_date.isoformat() if result.rate_date is not None else None
    return (result.rate, abs(result.eur_amount), result.rate_source, rate_date_iso)


class _BatchConversion:
    """Converts one batch's foreign rows, reading their rates together and naming the rows left without a rate.

    A statement can span years and currencies, so the first conversion lets the
    rate authority read every rate the batch needs at once. With ``name_unreachable``, a rate
    authority that does not answer leaves its rows unconverted and named, and
    is asked no more for that currency; otherwise its failure raises, so an
    import never stores a row unconverted for want of an answer.
    """

    def __init__(
        self,
        parsed_rows: Iterable[ParsedLedgerRowProtocol],
        currency_normalizer: CurrencyNormalizationService | None,
        *,
        name_unreachable: bool,
    ) -> None:
        self._normalizer = currency_normalizer
        self._name_unreachable = name_unreachable
        self._unreachable: set[str] = set()
        self._unread: set[tuple[str, date]] = {
            (parsed.raw.currency, _rate_date(parsed.raw))
            for parsed in parsed_rows
            if parsed.raw.currency != DEFAULT_CURRENCY
        }
        self.without_rate: list[LedgerImportRowWithoutRate] = []

    def fields_of(self, raw: RawTransaction) -> tuple[Decimal | None, Decimal | None, str | None, str | None]:
        """The row's stored conversion fields, naming the row when it has none for want of a rate."""
        if raw.currency == DEFAULT_CURRENCY or self._normalizer is None:
            return (None, None, None, None)
        result = self._conversion_of(raw, self._normalizer)
        if result is None:
            self._name(raw, LedgerImportRateProblem.PROVIDER_UNREACHABLE)
            return (None, None, None, None)
        if result.status is CurrencyNormalizationStatus.UNSUPPORTED_CURRENCY:
            self._name(raw, LedgerImportRateProblem.UNSUPPORTED_CURRENCY)
        elif result.status is CurrencyNormalizationStatus.MISSING_RATE:
            self._name(raw, LedgerImportRateProblem.NO_PUBLISHED_RATE)
        return _fx_fields(result)

    def _conversion_of(self, raw: RawTransaction, normalizer: CurrencyNormalizationService) -> NormalizedAmount | None:
        """Convert the row, or ``None`` when the rate authority does not answer and its rows are to be named."""
        if raw.currency in self._unreachable:
            return None
        try:
            if self._unread:
                normalizer.read_ahead(sorted(self._unread))
                self._unread.clear()
            return _normalized_amount(raw, normalizer)
        except ExchangeRateProviderError:
            if not self._name_unreachable:
                raise
            _logger.warning("ledger import preview read no exchange rate currency=%s", raw.currency)
            self._unreachable.add(raw.currency)
            return None

    def _name(self, raw: RawTransaction, problem: LedgerImportRateProblem) -> None:
        self.without_rate.append(
            LedgerImportRowWithoutRate(row=raw.provenance.source_row_index, currency=raw.currency, problem=problem)
        )


def _imported_transaction(fields: Mapping[str, object]) -> Transaction:
    """Build one imported row and hold its euro value to its amount at its rate."""
    transaction = Transaction.model_validate(fields)
    require_consistent_fx_value(transaction)
    return transaction


_logger = get_logger(__name__)


#: The ledger fields a refused row's failing field names, by the statement
#: field the person can check on that row.
_ROW_FIELD_OF_LEDGER_FIELD: Final[Mapping[str, LedgerImportRowField]] = {
    "amount": LedgerImportRowField.AMOUNT,
    "fx_rate": LedgerImportRowField.AMOUNT,
    "value_in_eur": LedgerImportRowField.AMOUNT,
    "rate_date": LedgerImportRowField.AMOUNT,
    "rate_source": LedgerImportRowField.AMOUNT,
    "currency": LedgerImportRowField.CURRENCY,
    "booked_date": LedgerImportRowField.BOOKED_DATE,
    "value_date": LedgerImportRowField.VALUE_DATE,
    "operation_date": LedgerImportRowField.OPERATION_DATE,
    "direction": LedgerImportRowField.DIRECTION,
    "description": LedgerImportRowField.DESCRIPTION,
    "counterparty": LedgerImportRowField.DESCRIPTION,
}

#: Refusals that are about the row's euro value at its exchange rate.
_FX_REFUSAL_KEYS: Final = frozenset({"application.ledger.errors.fx_value_inconsistent"})


def _refused_row_finding(raw: RawTransaction, error: Exception) -> LedgerImportRowFinding:
    """Name the source row the ledger refused, with the field it failed on when the refusal names one.

    No value from the row is kept: the row is named by its position, and the
    refusal's kind is logged for diagnosis without its message.
    """
    field = _refused_row_field(error)
    _logger.warning(
        "ledger import row refused row=%d field=%s error=%s key=%s",
        raw.provenance.source_row_index,
        field.value if field is not None else "-",
        type(error).__name__,
        getattr(error, "translated_message", None) or "-",
    )
    return LedgerImportRowFinding(
        row=raw.provenance.source_row_index, field=field, problem=LedgerImportRowProblem.INVALID
    )


def _refused_row_field(error: Exception) -> LedgerImportRowField | None:
    if isinstance(error, ValidationError):
        for item in error.errors():
            for part in reversed(item.get("loc", ())):
                field = _ROW_FIELD_OF_LEDGER_FIELD.get(str(part))
                if field is not None:
                    return field
        return None
    if getattr(error, "translated_message", None) in _FX_REFUSAL_KEYS:
        return LedgerImportRowField.AMOUNT
    return None


def evaluate_import_rows(
    *,
    bucket_id: str,
    stored: StoredImportKeys,
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    currency_normalizer: CurrencyNormalizationService | None = None,
    occurred_at: datetime | None = None,
    row_keys: Sequence[ImportRowKeys] | None = None,
    name_unreachable_rates: bool = False,
) -> _ImportRowPlan:
    """Classify every parsed row as imported / skipped / likely-duplicate.

    Each :class:`~cadrumo.application.ledger.protocols.ParsedLedgerRowProtocol`
    carries the magnitude :class:`~cadrumo.domain.transactions.raw_transaction.RawTransaction`
    and the authoritative ``direction`` the provider derived from the source
    sign at the parse boundary; this classifier never re-derives flow from a
    sign. Deduplication keys on
    :func:`~cadrumo.domain.transactions.import_fingerprints.derive_import_fingerprint` - a direction-
    and currency-qualified identity that is stable across both later edits of a
    transaction and a re-export of the same movement in a different file format.
    The import/skip verdict itself comes from
    :func:`~cadrumo.application.transactions.import_classification.classify_import_row`, which the
    ``--verify`` diagnostics path consumes too, so the persisting path, the
    ``--dry-run`` preview and the verify report all agree on what a row is.

    ``stored`` is what the stored ledger holds of the batch's keys, from
    :func:`stored_import_keys_of_batch`. ``row_keys`` are the rows' keys from
    :func:`import_row_keys` when the caller derived them already.

    An imported row with no published rate is named in ``rows_without_rate``.
    A rate authority that does not answer raises, unless
    ``name_unreachable_rates`` asks for its rows to be named the same way, as a
    preview does.
    """
    keys = import_row_keys(parsed_rows) if row_keys is None else row_keys
    # A row the ledger already holds is skipped before any conversion, so its
    # rate is not read ahead: a statement read again asks the rate authority
    # only for the rows that can still import.
    conversion = _BatchConversion(
        (
            parsed
            for parsed, row in zip(parsed_rows, keys, strict=True)
            if row.import_fingerprint not in stored.fingerprints and row.transaction_id not in stored.transaction_ids
        ),
        currency_normalizer,
        name_unreachable=name_unreachable_rates,
    )
    imported: list[Transaction] = []
    skipped_refs: list[BucketTransactionRef] = []
    likely_duplicate_refs: list[BucketTransactionRef] = []
    likely_duplicate_matches: list[LedgerImportLikelyDuplicate] = []
    batch_transaction_ids: set[str] = set()
    batch_fingerprints: set[str] = set()
    batch_day_keys: dict[str, Transaction] = {}
    refused: list[LedgerImportRowFinding] = []
    for parsed, row in zip(parsed_rows, keys, strict=True):
        raw = parsed.raw
        fingerprint = row.import_fingerprint
        transaction_id = row.transaction_id
        # Re-import dedup keys on the persisted catalogue only: a fingerprint
        # already stored is the same movement seen before (re-importing the same
        # statement, or the same movement re-exported in another file format), so
        # it is skipped. An intra-batch fingerprint collision is NOT a re-import:
        # the provider synthesises a distinct, row-index-bearing transaction id
        # per source row (``synthesize_transaction_id``), so two same-signature
        # rows in ONE statement are two genuine movements (e.g. two identical
        # same-day retainers/subscriptions) carrying collision-free ids — both
        # must import, or the return silently under-declares. The only intra-batch
        # skip is a true content-id collision: two rows resolving to the SAME
        # transaction id cannot both persist (the catalogue keys on that id; the
        # later would overwrite the earlier), so the later is skipped to keep the
        # count honest. That reasoning now lives in `classify_import_row`, which
        # the ``--verify`` diagnostics path consumes too; it used to hold only
        # here, and the diagnostics path reasoned the opposite way.
        verdict = classify_import_row(
            fingerprint=fingerprint,
            transaction_id=transaction_id,
            stored_fingerprints=stored.fingerprints,
            stored_transaction_ids=stored.transaction_ids,
            batch_fingerprints=batch_fingerprints,
            batch_transaction_ids=batch_transaction_ids,
        )
        batch_fingerprints.add(fingerprint)
        if not verdict.imports:
            skipped_refs.append(BucketTransactionRef(bucket_id=bucket_id, transaction_id=transaction_id))
            continue
        fx_rate, value_in_eur, rate_source, rate_date = conversion.fields_of(raw)
        stamped_at = occurred_at if occurred_at is not None else raw.provenance.ingested_at
        try:
            transaction = _imported_transaction(
                {
                    # Derived from this raw row and own account above; the model
                    # still checks it against them instead of deriving it again.
                    "transaction_id": transaction_id,
                    "raw": raw,
                    "own_account_id": parsed.own_account_id,
                    "direction": parsed.direction,
                    # Only a column that states the devengo itself; never a bank date.
                    "operation_date": parsed.operation_date,
                    "import_fingerprint": fingerprint,
                    "fx_rate": fx_rate,
                    "value_in_eur": value_in_eur,
                    "rate_source": rate_source,
                    "rate_date": rate_date,
                    "source_jurisdiction": _source_jurisdiction_from_raw_fields(raw.raw_fields),
                    "group_label": None,
                    # D6: an imported row is freshly created at import time.
                    "created_at": stamped_at,
                    "modified_at": stamped_at,
                },
            )
        except (TransactionValidationError, ValidationError) as exc:
            # The row read as a movement, but the ledger does not hold it as
            # one: it is named, and the statement is refused once every row
            # has been tried, so all such rows are named together.
            refused.append(_refused_row_finding(raw, exc))
            continue
        batch_transaction_ids.add(transaction_id)
        imported.append(transaction)
        # Two same-day, same-amount rows in one statement both import, but the
        # later one is surfaced: a bank export that repeats a line is otherwise
        # indistinguishable from two genuine movements.
        day_key = row.day_key
        earlier = batch_day_keys.setdefault(day_key, transaction)
        stored_match = stored.day_keys.get(day_key)
        if stored_match is not None or earlier is not transaction:
            likely_duplicate_refs.append(
                BucketTransactionRef(bucket_id=bucket_id, transaction_id=transaction.transaction_id),
            )
            likely_duplicate_matches.append(
                LedgerImportLikelyDuplicate(
                    transaction_id=transaction.transaction_id,
                    row=raw.provenance.source_row_index,
                    matched_transaction_id=stored_match or earlier.transaction_id,
                    matched_row=None if stored_match is not None else earlier.raw.provenance.source_row_index,
                )
            )
    if refused:
        raise LedgerImportInvalidRowsError(
            f"{len(refused)} statement row(s) are not movements the ledger holds",
            findings=tuple(refused),
            valid_row_count=len(imported),
        )
    return _ImportRowPlan(
        imported=tuple(imported),
        skipped_refs=tuple(skipped_refs),
        likely_duplicate_refs=tuple(likely_duplicate_refs),
        likely_duplicate_matches=tuple(likely_duplicate_matches),
        rows_without_rate=tuple(conversion.without_rate),
    )


def _prepare_source_import(
    command: LedgerSourceImportCommand,
    *,
    ports: LedgerImportPorts,
    own_accounts: OwnAccountRegister,
    operation: PinnedAuthorityOperation,
    source_provider: FinancialProviderProtocol | None = None,
) -> _PreparedSourceImport:
    """Validate, resolve, and ingest one source before touching a repository."""
    if source_provider is None:
        _require_readable_source(command.path)
        provider = resolve_financial_provider(command.provider, command.path, ports=ports, operation=operation)
        _require_readable_source(command.path)
    else:
        provider = source_provider
    validation = _validate_import_source(provider, command.path, operation=operation)
    source_verification = _build_source_verification(source=command.source, verify=command.verify)
    ingested = tuple(provider.ingest(command.path, operation=operation))
    statement_account = _statement_account(provider, command.path, ingested)
    parsed_rows = _bind_own_accounts(
        _rows_in_period(ingested, command.period),
        own_accounts=own_accounts,
        own_account_id=command.own_account_id,
        statement_account=statement_account,
    )
    return _PreparedSourceImport(
        parsed_rows=parsed_rows,
        validation=validation,
        source_verification=source_verification,
        statement_account=statement_account,
        set_aside_rows=provider.set_aside_rows(),
        mixed_decimal_separator=provider.mixed_decimal_separator(),
    )


def _statement_account(
    provider: FinancialProviderProtocol,
    path: Path,
    ingested: tuple[ParsedLedgerRowProtocol, ...],
) -> str | None:
    """The account the statement names, read from the bytes the rows were parsed from."""
    digests = {row.raw.provenance.source_sha256 for row in ingested}
    if len(digests) != 1:
        return None
    return provider.statement_account(path, source_sha256=digests.pop())


#: Raw field in which a provider records the statement's own account identifier.
#: OFX ``ACCTID`` is the only identifier a supported format carries today.
_ACCOUNT_IDENTIFIER_FIELD: Final[str] = "ACCTID"


def _account_matches(account: OwnBankAccount, identifier: str) -> bool:
    """Whether a statement's account identifier names ``account``.

    The identifier matches the full IBAN, or the domestic account number an
    IBAN carries after its country code and check digits. An account
    registered without an IBAN is named by no statement identifier.
    """
    if not account.has_iban:
        return False
    canonical = normalise_iban(identifier)
    return canonical in {account.iban, account.iban[4:]}


def _bind_own_accounts(
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    *,
    own_accounts: OwnAccountRegister,
    own_account_id: str | None,
    statement_account: str | None = None,
) -> tuple[ParsedLedgerRowProtocol, ...]:
    """Bind each row to the operator's chosen own account, or to the one its statement names.

    A row's identifier is its own ``ACCTID``, else the account its whole
    statement names. With a chosen account, a row whose statement carries an
    account identifier must name that account. Without one, a row binds only
    when its identifier names exactly one registered account; every other row
    stays unassigned.

    Raises:
        TransactionValidationError: When the chosen account is not registered,
            or a statement names a different account than the chosen one.
    """
    chosen = None if own_account_id is None else require_registered_own_account(own_accounts, own_account_id)
    bound: list[ParsedLedgerRowProtocol] = []
    for parsed in parsed_rows:
        identifier = parsed.raw.raw_fields.get(_ACCOUNT_IDENTIFIER_FIELD, "").strip() or (statement_account or "")
        if chosen is not None:
            if identifier and not _account_matches(chosen, identifier):
                raise TransactionValidationError(
                    translated_message=OWN_ACCOUNT_MISMATCH_MESSAGE,
                    context={"own_account_id": chosen.own_account_id},
                )
            account_id: str | None = chosen.own_account_id
        else:
            matches = [
                account for account in own_accounts.accounts if identifier and _account_matches(account, identifier)
            ]
            account_id = matches[0].own_account_id if len(matches) == 1 else None
        bound.append(
            LedgerParsedRow(
                raw=parsed.raw,
                direction=parsed.direction,
                own_account_id=account_id,
                operation_date=parsed.operation_date,
            )
        )
    return tuple(bound)


@dataclass(frozen=True, slots=True)
class StatementAccountFact:
    """What one statement's named account is to the own-account register, with no full IBAN.

    ``own_account_id`` is the registered account the statement names. A statement
    naming a valid IBAN that no registered account has is ``registrable``.
    """

    masked_iban: str
    own_account_id: str | None
    registrable: bool


def describe_statement_account(
    prepared: PreparedLedgerSourceImport,
    own_accounts: OwnAccountRegister,
) -> StatementAccountFact | None:
    """Describe the account the prepared statement names, or ``None`` when it names none."""
    statement_account = prepared.source.statement_account
    if statement_account is None:
        return None
    matches = [account for account in own_accounts.accounts if _account_matches(account, statement_account)]
    if len(matches) == 1:
        return StatementAccountFact(
            masked_iban=matches[0].masked_iban, own_account_id=matches[0].own_account_id, registrable=False
        )
    return StatementAccountFact(masked_iban=mask_iban(statement_account), own_account_id=None, registrable=not matches)


def bind_prepared_import_to_own_account(
    prepared: PreparedLedgerSourceImport,
    own_account_id: str,
) -> PreparedLedgerSourceImport:
    """Return ``prepared`` with every row bound to ``own_account_id``, keeping the parsed bytes."""
    rows = tuple(
        LedgerParsedRow(
            raw=parsed.raw,
            direction=parsed.direction,
            own_account_id=own_account_id,
            operation_date=parsed.operation_date,
        )
        for parsed in prepared.source.parsed_rows
    )
    return replace(prepared, source=prepared.source._replace(parsed_rows=rows))


def _rows_in_period(
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    period: Period | None,
) -> tuple[ParsedLedgerRowProtocol, ...]:
    """Keep the rows whose effective date falls in ``period``, or all rows without one.

    The effective date is the value date, else the booking date, the same
    date every other ledger period scope reads.

    Raises:
        TransactionValidationError: When ``period`` has no calendar date span.
    """
    if period is None:
        return parsed_rows
    if not period.has_date_span():
        raise TransactionValidationError(
            translated_message="errors.transaction.ledger_import_period_without_span",
            context={"period": str(period)},
        )
    return tuple(parsed for parsed in parsed_rows if period.contains(parsed.raw.value_date or parsed.raw.booked_date))


def _row_inserts(repository: TransactionCatalogueCoCommitWriterProtocol) -> TransactionInsertWriterProtocol:
    """Return ``repository`` as the row-insert port an import reads its keys from and writes through."""
    if not isinstance(repository, TransactionInsertWriterProtocol):
        raise InternalInvariantError("a ledger import requires row-insert persistence")
    return repository


def stored_import_keys_of_batch(
    repository: TransactionInsertWriterProtocol | None,
    row_keys: Sequence[ImportRowKeys],
    *,
    operation: PinnedAuthorityOperation,
) -> StoredImportKeys:
    """Return what the stored ledger holds of the batch's ids, fingerprints and day keys, read by key.

    ``row_keys`` are the batch's keys from :func:`import_row_keys`. Without a
    repository nothing is stored. The cost is that of the batch, not of the
    ledger it is read against.
    """
    if repository is None:
        return StoredImportKeys(transaction_ids=frozenset(), fingerprints=frozenset(), day_keys={})
    return repository.stored_import_keys(
        [row.transaction_id for row in row_keys],
        [row.import_fingerprint for row in row_keys],
        [row.day_key for row in row_keys],
        operation=operation,
    )


def _source_import_diagnostics(
    *,
    command: LedgerSourceImportCommand,
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    row_keys: Sequence[ImportRowKeys],
    stored: StoredImportKeys,
    source_verification: LedgerSourceVerificationReport,
) -> tuple[tuple[LedgerImportDiagnostic, ...], tuple[LedgerImportDiagnosticReport, ...]]:
    """Run optional verification from staged facts and return raw/report rows."""
    if not command.verify:
        return (), ()
    result = import_ledger_with_diagnostics(
        command.path,
        tuple(parsed.raw for parsed in parsed_rows),
        stored,
        # ``original_source_path`` probes and reopens a caller-controlled path.
        # Source verification was already completed during preparation; never
        # repeat that read inside the commit fence.
        original_source_path=None,
        import_fingerprints=tuple(row.import_fingerprint for row in row_keys),
        own_account_ids=tuple(parsed.own_account_id for parsed in parsed_rows),
    )
    raw_diagnostics = list(result.diagnostics)
    if source_verification.path is not None and source_verification.sha256 is not None:
        raw_diagnostics.append(
            build_ledger_import_diagnostic(
                kind=LedgerImportDiagnosticKind.ORIGINAL_FILE,
                severity=BaseSeverity.INFO,
                message=tr("transactions.import.verified"),
                source_path=Path(source_verification.path),
            ),
        )
    raw_diagnostics = tuple(raw_diagnostics)
    return raw_diagnostics, tuple(_diagnostic_report(diagnostic) for diagnostic in raw_diagnostics)


def _build_dry_run_source_result(
    *,
    command: LedgerSourceImportCommand,
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    row_keys: Sequence[ImportRowKeys],
    stored: StoredImportKeys,
    currency_normalizer: CurrencyNormalizationService | None,
    validation: ProviderValidationProtocol,
    source_verification: LedgerSourceVerificationReport,
    diagnostics: tuple[LedgerImportDiagnosticReport, ...],
) -> LedgerSourceImportResult:
    """Project the real deduplication outcome without persisting any row."""
    dry_run_plan = evaluate_import_rows(
        bucket_id=command.bucket_id or "preview",
        stored=stored,
        parsed_rows=parsed_rows,
        currency_normalizer=currency_normalizer,
        row_keys=row_keys,
        name_unreachable_rates=True,
    )
    return LedgerSourceImportResult(
        rows=len(parsed_rows),
        imported=len(dry_run_plan.imported),
        skipped=len(dry_run_plan.skipped_refs),
        likely_duplicates=len(dry_run_plan.likely_duplicate_refs),
        dry_run=True,
        verify=command.verify,
        period=command.period,
        bucket_id=command.bucket_id,
        likely_duplicate_transaction_refs=dry_run_plan.likely_duplicate_refs,
        likely_duplicate_matches=dry_run_plan.likely_duplicate_matches,
        rows_without_rate=dry_run_plan.rows_without_rate,
        validations=(_validation_report(validation),),
        sources=(source_verification,),
        diagnostics=diagnostics,
        preview_rows=_preview_rows(parsed_rows, row_keys, dry_run_plan),
    )


def _preview_rows(
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...], row_keys: Sequence[ImportRowKeys], plan: _ImportRowPlan
) -> tuple[LedgerImportPreviewRow, ...]:
    """The parsed rows in source order, each with the outcome the plan gives it.

    The plan names its rows by transaction id. Two rows can share one id only
    as an intra-batch collision, where the first imports and the later is
    skipped, so each imported id is spent by the first row that carries it.
    """
    unspent = {transaction.transaction_id for transaction in plan.imported}
    flagged = {reference.transaction_id for reference in plan.likely_duplicate_refs}
    rows: list[LedgerImportPreviewRow] = []
    for parsed, row in zip(parsed_rows, row_keys, strict=True):
        raw = parsed.raw
        transaction_id = row.transaction_id
        outcome: LedgerImportPreviewOutcome = "already_in_ledger"
        if transaction_id in unspent:
            unspent.discard(transaction_id)
            outcome = "likely_duplicate" if transaction_id in flagged else "new"
        rows.append(
            LedgerImportPreviewRow(
                booked_date=raw.booked_date,
                value_date=raw.value_date,
                amount=format(raw.amount, "f"),
                currency=raw.currency,
                direction=parsed.direction,
                description=raw.description,
                counterparty=raw.counterparty,
                outcome=outcome,
            )
        )
    return tuple(rows)


def _persist_source_import(
    *,
    command: LedgerSourceImportCommand,
    bucket_id: str,
    ports: LedgerImportPorts,
    parsed_rows: tuple[ParsedLedgerRowProtocol, ...],
    row_keys: Sequence[ImportRowKeys],
    repository: TransactionCatalogueCoCommitWriterProtocol,
    event_repository: BucketEventHistoryCoCommitWriterProtocol,
    currency_normalizer: CurrencyNormalizationService | None,
    raw_diagnostics: tuple[LedgerImportDiagnostic, ...],
    validation: ProviderValidationProtocol,
    source_verification: LedgerSourceVerificationReport,
    diagnostics: tuple[LedgerImportDiagnosticReport, ...],
    stored: StoredImportKeys,
    operation: PinnedAuthorityOperation,
) -> LedgerSourceImportResult:
    """Persist imported rows, then append verification diagnostics as events."""
    result = import_ledger_transactions(
        bucket_id=bucket_id,
        parsed_rows=parsed_rows,
        ports=ports,
        transaction_repository=repository,
        bucket_event_repository=event_repository,
        actor=command.actor,
        source_command=command.source_command,
        currency_normalizer=currency_normalizer,
        stored=stored,
        row_keys=row_keys,
        operation=operation,
    )
    summary = result.summary
    diagnostic_events = _diagnostic_events(
        bucket_id=bucket_id,
        import_batch_id=result.import_batch_id,
        diagnostics=raw_diagnostics,
        transaction_ids=tuple(row.transaction_id for row in row_keys),
        actor=command.actor,
        source_command=command.source_command,
    )
    if diagnostic_events:
        emit_bucket_events(repository=event_repository, events=diagnostic_events)
    return LedgerSourceImportResult(
        rows=len(parsed_rows),
        imported=summary.imported,
        skipped=summary.skipped,
        likely_duplicates=len(summary.likely_duplicate_refs),
        dry_run=False,
        verify=command.verify,
        period=command.period,
        bucket_id=summary.bucket_id,
        import_batch_id=result.import_batch_id,
        bucket_event_ids=result.bucket_event_ids + tuple(event.event_id for event in diagnostic_events),
        imported_transaction_refs=summary.imported_refs,
        skipped_transaction_refs=summary.skipped_refs,
        likely_duplicate_transaction_refs=summary.likely_duplicate_refs,
        likely_duplicate_matches=result.likely_duplicate_matches,
        rows_without_rate=result.rows_without_rate,
        validations=(_validation_report(validation),),
        sources=(source_verification,),
        diagnostics=diagnostics,
    )


def import_ledger_transactions(
    *,
    bucket_id: str,
    parsed_rows: Iterable[ParsedLedgerRowProtocol],
    ports: LedgerImportPorts,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol,
    actor: str = "operator",
    source_command: str = "aeat app ledger import",
    occurred_at: datetime | None = None,
    currency_normalizer: CurrencyNormalizationService | None = None,
    stored: StoredImportKeys | None = None,
    row_keys: Sequence[ImportRowKeys] | None = None,
    operation: PinnedAuthorityOperation,
) -> LedgerImportOperationResult:
    """Import provider rows into one bucket catalogue and emit events.

    Each :class:`~cadrumo.application.ledger.protocols.ParsedLedgerRowProtocol`
    carries the magnitude :class:`~cadrumo.domain.transactions.raw_transaction.RawTransaction`
    plus the authoritative ``direction`` the provider derived at the parse
    boundary, so the import path never re-derives flow from a sign.

    ``stored`` is what the stored ledger held of the rows' keys when the caller
    diagnosed the source against it; otherwise it is read here. ``row_keys``
    are the rows' keys from :func:`import_row_keys` when the caller derived
    them already; otherwise they are derived here. Neither reads
    the ledger: the keys are looked up, and the new rows and their events are
    added in one transaction under an absent-row guard, so the cost is that of
    the rows imported. A row of the batch stored meanwhile refuses the whole
    batch rather than being overwritten.

    Returns a :class:`~cadrumo.application.ledger.models.LedgerImportOperationResult`
    summarising the imported, skipped, and likely-duplicate transactions. An
    import of no row names no batch: nothing in the ledger would carry its id.

    """
    now = normalise_timestamp(occurred_at)
    repository = _row_inserts(resolve_transaction_repository(bucket_id=bucket_id, repository=transaction_repository))
    event_repository = resolve_bucket_event_repository(bucket_id=bucket_id, repository=bucket_event_repository)
    rows = tuple(parsed_rows)
    keys = import_row_keys(rows) if row_keys is None else row_keys
    if stored is None:
        stored = stored_import_keys_of_batch(repository, keys, operation=operation)
    plan = evaluate_import_rows(
        bucket_id=bucket_id,
        stored=stored,
        parsed_rows=rows,
        currency_normalizer=currency_normalizer,
        occurred_at=now,
        row_keys=keys,
    )
    imported_transactions = list(plan.imported)
    imported_refs = [
        BucketTransactionRef(bucket_id=bucket_id, transaction_id=transaction.transaction_id)
        for transaction in imported_transactions
    ]
    skipped_refs = list(plan.skipped_refs)
    summary = ImportSummary(
        imported=len(imported_refs),
        skipped=len(skipped_refs),
        bucket_id=bucket_id,
        imported_refs=tuple(imported_refs),
        skipped_refs=tuple(skipped_refs),
        likely_duplicate_refs=plan.likely_duplicate_refs,
        catalogue_path=ports.catalogue_location.path_for(bucket_id=bucket_id),
    )
    if not rows:
        return LedgerImportOperationResult(summary=summary)
    import_batch_id = _import_batch_id(
        bucket_id=bucket_id,
        source_command=source_command,
        imported_transaction_ids=tuple(row.transaction_id for row in keys),
    )
    if not imported_transactions:
        return LedgerImportOperationResult(summary=summary, import_batch_id=import_batch_id)
    events = tuple(
        build_ledger_bucket_event(
            bucket_id=bucket_id,
            event_type=BucketEventType.LEDGER_TRANSACTION_IMPORTED,
            occurred_at=now,
            actor=actor,
            object_type=BucketEventObjectType.LEDGER_TRANSACTION,
            object_id=transaction.transaction_id,
            payload={
                "source_command": source_command,
                "import_batch_id": import_batch_id,
                "provider_name": transaction.raw.provenance.provider_name,
                "source_format": transaction.raw.provenance.source_format.value,
                "source_row_index": str(transaction.raw.provenance.source_row_index),
                "imported_count": str(len(imported_transactions)),
                "skipped_count": str(len(skipped_refs)),
            },
        )
        for transaction in imported_transactions
    )
    commit_with_guarded_events(
        event_repository=event_repository,
        events=events,
        # The batch was planned against the stored fingerprints read before it;
        # a movement another writer stored since then refuses it at the write.
        commit=lambda event_write: repository.insert_with_secure_object_writes(
            tuple(imported_transactions),
            (event_write,),
            absent_import_fingerprints=tuple(
                dict.fromkeys(
                    transaction.import_fingerprint
                    for transaction in imported_transactions
                    if transaction.import_fingerprint is not None
                )
            ),
            # Each imported row was stamped above with the fingerprint derived
            # from the raw movement, direction and own account it was built from.
            derived_import_fingerprints={
                transaction.transaction_id: transaction.import_fingerprint
                for transaction in imported_transactions
                if transaction.import_fingerprint is not None
            },
            operation=operation,
        ),
    )
    return LedgerImportOperationResult(
        summary=summary,
        likely_duplicate_matches=plan.likely_duplicate_matches,
        rows_without_rate=plan.rows_without_rate,
        import_batch_id=import_batch_id,
        bucket_event_ids=tuple(event.event_id for event in events),
    )


def prepare_ledger_source_import(
    command: LedgerSourceImportCommand,
    *,
    ports: LedgerImportPorts,
    operation: PinnedAuthorityOperation,
    own_accounts: OwnAccountRegister | None = None,
    source_provider: FinancialProviderProtocol | None = None,
) -> PreparedLedgerSourceImport:
    """Read, validate, and parse one source without loading or changing a ledger.

    Callers that need an authorization fence can prepare every source first,
    then pass each returned value to :func:`persist_prepared_ledger_source_import`
    inside a fresh fence. The immutable parsed rows remain pinned to these exact
    source bytes, so persistence never has to reopen an untrusted path.
    ``own_accounts`` is the profile's own-account register the rows bind
    against; without one every row stays account-unassigned.
    A supplied ``source_provider`` owns in-memory input and uses the path
    only as a provenance label.
    """
    return PreparedLedgerSourceImport(
        command=command,
        ports=ports,
        source=_prepare_source_import(
            command,
            ports=ports,
            own_accounts=own_accounts or OwnAccountRegister(),
            operation=operation,
            source_provider=source_provider,
        ),
    )


def persist_prepared_ledger_source_import(
    staged: PreparedLedgerSourceImport,
    *,
    transaction_repository: TransactionCatalogueCoCommitWriterProtocol | None = None,
    bucket_event_repository: BucketEventHistoryCoCommitWriterProtocol | None = None,
    currency_normalizer: CurrencyNormalizationService | None = None,
    operation: PinnedAuthorityOperation,
) -> LedgerSourceImportResult:
    """Evaluate and persist a previously parsed source without reopening it."""
    command = staged.command
    prepared = staged.source
    repository = (
        resolve_transaction_repository(bucket_id=command.bucket_id, repository=transaction_repository)
        if command.bucket_id is not None
        else transaction_repository
    )
    row_keys = import_row_keys(prepared.parsed_rows)
    stored = stored_import_keys_of_batch(
        None if repository is None else _row_inserts(repository), row_keys, operation=operation
    )
    raw_diagnostics, diagnostics = _source_import_diagnostics(
        command=command,
        parsed_rows=prepared.parsed_rows,
        row_keys=row_keys,
        stored=stored,
        source_verification=prepared.source_verification,
    )
    if command.dry_run:
        return _build_dry_run_source_result(
            command=command,
            parsed_rows=prepared.parsed_rows,
            row_keys=row_keys,
            stored=stored,
            currency_normalizer=currency_normalizer,
            validation=prepared.validation,
            source_verification=prepared.source_verification,
            diagnostics=diagnostics,
        )
    if command.bucket_id is None or repository is None:
        raise TransactionValidationError(
            translated_message="errors.transaction.ledger_import_requires_bucket",
        )
    event_repository = resolve_bucket_event_repository(bucket_id=command.bucket_id, repository=bucket_event_repository)
    return _persist_source_import(
        command=command,
        bucket_id=command.bucket_id,
        ports=staged.ports,
        parsed_rows=prepared.parsed_rows,
        row_keys=row_keys,
        repository=repository,
        event_repository=event_repository,
        currency_normalizer=currency_normalizer,
        raw_diagnostics=raw_diagnostics,
        validation=prepared.validation,
        source_verification=prepared.source_verification,
        diagnostics=diagnostics,
        # The keys this source was diagnosed against are the ones it is planned
        # against; reading them again could make the persisted plan differ from
        # the one the diagnosis reported.
        stored=stored,
        operation=operation,
    )


def resolve_financial_provider(
    provider: str,
    path: Path,
    *,
    ports: LedgerImportPorts,
    operation: PinnedAuthorityOperation,
) -> FinancialProviderProtocol:
    """Resolve the financial provider for an import from its name and file path."""
    try:
        provider_id = LedgerProviderID(provider.strip().lower())
    except ValueError as exc:
        known = ", ".join(p.value for p in LedgerProviderID)
        raise TransactionValidationError(
            translated_message="errors.transaction.unknown_ledger_provider",
            context={"provider": provider, "providers": known},
        ) from exc
    resolved = ports.provider_resolver.resolve(provider_id=provider_id.value, path=path, operation=operation)
    if resolved is None:
        raise _unsupported_import_source(path)
    return resolved


def _require_readable_source(path: Path) -> None:
    """Refuse a missing or non-regular import source with a typed refusal.

    Naming the path in the refusal lets the operator correct the argument
    without reading a Python traceback, and short-circuiting before
    provider resolution keeps the ``--provider auto`` detection probe loop
    from opening a non-existent path through every candidate provider.
    """
    if not path.exists() or not path.is_file():
        raise TransactionValidationError(
            translated_message="errors.financial.source_file_not_found",
            context={"path": str(path)},
        )


def _validate_import_source(
    provider: FinancialProviderProtocol, path: Path, *, operation: PinnedAuthorityOperation
) -> ProviderValidationProtocol:
    validation = provider.validate_source(path, operation=operation)
    if not validation.is_valid:
        reason = "; ".join(validation.warnings) or render_translation("errors.transaction.import_source_invalid")
        verdict = validation.reader_unavailable_verdict
        if verdict is not None:
            # The file was never read: the lane that reads it needs a model
            # that could not be asked, and the verdict names what sets it up.
            raise LedgerImportReaderUnavailableError(
                translated_message="errors.transaction.ledger_import_failed",
                context={"reason": reason},
                precondition_verdict=verdict,
                columns_unrecognised=validation.columns_unrecognised,
            )
        if validation.statement_problem is not None:
            # The file is refused for a problem of the table as a whole, which
            # the refusal names, so it never reads as a file of no rows at all.
            raise LedgerImportInvalidRowsError(
                reason, findings=(), valid_row_count=0, statement_problems=(validation.statement_problem,)
            )
        raise TransactionValidationError(
            translated_message="errors.transaction.ledger_import_failed",
            context={"reason": reason},
        )
    return validation


def _build_source_verification(*, source: Path | None, verify: bool) -> LedgerSourceVerificationReport:
    if not verify:
        return LedgerSourceVerificationReport(requested=False)
    if source is None:
        return LedgerSourceVerificationReport(requested=True)
    resolved = source.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise TransactionValidationError(
            translated_message="errors.financial.source_file_not_found",
            context={"path": str(source)},
        )
    return LedgerSourceVerificationReport(requested=True, path=str(resolved), sha256=sha256_file(resolved))


def _unsupported_import_source(path: Path) -> TransactionValidationError:
    """Build the shared translated refusal for sources no provider recognises."""
    return TransactionValidationError(
        translated_message="errors.transaction.ledger_import_failed",
        context={
            "reason": f"{render_translation('errors.transaction.import_source_invalid')}: {path}",
            "path": str(path),
        },
    )


def _validation_report(validation: ProviderValidationProtocol) -> LedgerSourceValidationReport:
    return LedgerSourceValidationReport(
        valid=validation.is_valid,
        warnings=tuple(validation.warnings),
        encoding=validation.detected_encoding,
        dialect=validation.detected_dialect,
    )


def _diagnostic_report(diagnostic: LedgerImportDiagnostic) -> LedgerImportDiagnosticReport:
    return LedgerImportDiagnosticReport(
        kind=diagnostic.kind.value,
        severity=diagnostic.severity.value,
        message=str(diagnostic.message),
        source_path=str(diagnostic.source_path) if diagnostic.source_path is not None else None,
        source_locator=diagnostic.source_locator,
        affected_transaction_ids=diagnostic.affected_transaction_ids,
    )


def _diagnostic_events(
    *,
    bucket_id: str,
    import_batch_id: str | None,
    diagnostics: tuple[LedgerImportDiagnostic, ...],
    transaction_ids: tuple[str, ...],
    actor: str,
    source_command: str,
) -> tuple[BucketEvent, ...]:
    if import_batch_id is None:
        return ()
    now = normalise_timestamp(None)
    events: list[BucketEvent] = []
    for diagnostic in diagnostics:
        object_ids = diagnostic.affected_transaction_ids or transaction_ids or (import_batch_id,)
        for object_id in object_ids:
            object_type = (
                BucketEventObjectType.LEDGER_TRANSACTION
                if object_id != import_batch_id
                else BucketEventObjectType.LEDGER_IMPORT_BATCH
            )
            events.append(
                build_ledger_bucket_event(
                    bucket_id=bucket_id,
                    event_type=BucketEventType.LEDGER_IMPORT_DIAGNOSTIC_RECORDED,
                    occurred_at=now,
                    actor=actor,
                    object_type=object_type,
                    object_id=object_id,
                    payload={
                        "source_command": source_command,
                        "import_batch_id": import_batch_id,
                        "diagnostic_kind": diagnostic.kind.value,
                        "diagnostic_severity": diagnostic.severity.value,
                        "message": str(diagnostic.message),
                    },
                ),
            )
    return tuple(events)


def _import_batch_id(
    *,
    bucket_id: str,
    source_command: str,
    imported_transaction_ids: tuple[str, ...],
) -> str:
    return sha256_hex(
        canonical_json_bytes(
            {
                "bucket_id": bucket_id,
                "source_command": source_command,
                "imported_transaction_ids": imported_transaction_ids,
            },
        ),
    )


def _require_one_import_context(results: Sequence[LedgerSourceImportResult]) -> LedgerSourceImportResult:
    """Return the first result after proving all files describe one invocation."""
    if not results:
        raise TransactionValidationError("cannot aggregate an empty set of import results")
    first = results[0]
    for field in ("dry_run", "verify", "period", "bucket_id"):
        values = {getattr(result, field) for result in results}
        if len(values) > 1:
            raise TransactionValidationError(
                f"import results disagree on {field!r}, so they are not one import: {sorted(map(str, values))}"
            )
    return first


def aggregate_ledger_import_results(
    results: Sequence[LedgerSourceImportResult],
) -> LedgerSourceImportResult:
    """Fold the per-file results of a directory import into one result.

    :func:`persist_prepared_ledger_source_import` produces one result per file, so a directory
    import holds several and the operator is owed a single answer. Summing them
    is a statement about what an import IS -- which counts add, which references
    concatenate, and which fields may not differ between files -- so it belongs
    beside the function that produces them rather than beside the command that
    happens to call it more than once.

    The invocation-wide fields are ASSERTED rather than assumed. ``dry_run``,
    ``verify``, ``period`` and ``bucket_id`` describe the invocation. Each
    source file has its own content-derived ``import_batch_id`` in persisted
    events; a folder with distinct batch ids has no single batch id to report.

    Args:
        results: The per-file results, in the order the files were read.

    Returns:
        One result whose counts are sums and whose reference tuples are the
        concatenation, in file order -- including every file's validation and
        source-verification report, which the fold previously dropped after the
        first.

    Raises:
        TransactionValidationError: If ``results`` is empty, or if the results
            disagree on a field that describes the invocation.
    """
    first = _require_one_import_context(results)

    def _concat[T](select: Callable[[LedgerSourceImportResult], tuple[T, ...]]) -> tuple[T, ...]:
        # Selected by accessor rather than by field NAME: a stringly-typed
        # getattr erased every element type to `object` at each call below, so
        # a renamed or retyped field would have folded silently instead of
        # failing here.
        return tuple(entry for result in results for entry in select(result))

    return LedgerSourceImportResult(
        rows=sum(result.rows for result in results),
        imported=sum(result.imported for result in results),
        skipped=sum(result.skipped for result in results),
        likely_duplicates=sum(result.likely_duplicates for result in results),
        dry_run=first.dry_run,
        verify=first.verify,
        period=first.period,
        bucket_id=first.bucket_id,
        import_batch_id=(
            first.import_batch_id
            if all(result.import_batch_id == first.import_batch_id for result in results)
            else None
        ),
        bucket_event_ids=_concat(lambda result: result.bucket_event_ids),
        imported_transaction_refs=_concat(lambda result: result.imported_transaction_refs),
        skipped_transaction_refs=_concat(lambda result: result.skipped_transaction_refs),
        likely_duplicate_transaction_refs=_concat(lambda result: result.likely_duplicate_transaction_refs),
        likely_duplicate_matches=_concat(lambda result: result.likely_duplicate_matches),
        rows_without_rate=_concat(lambda result: result.rows_without_rate),
        validations=_concat(lambda result: result.validations),
        sources=_concat(lambda result: result.sources),
        diagnostics=_concat(lambda result: result.diagnostics),
        preview_rows=_concat(lambda result: result.preview_rows),
    )


#: The file kinds this product can read as a bank statement. It is a statement
#: about ingestion capability, not about one surface's argument parsing, so a
#: second frontend importing a folder selects exactly the same files.
IMPORTABLE_SOURCE_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".csv", ".tsv", XLSX_EXTENSION, XLS_EXTENSION, OFX_EXTENSION, QFX_EXTENSION},
)
"""The extensions ``auto`` picks out of a folder: the tabular and OFX exports.

A PDF beside them is left out because under ``auto`` it may be an invoice or a
note rather than a statement; naming ``pdf`` reads a folder's PDFs.
"""


def ledger_provider_reads(provider: LedgerProviderID, path: Path) -> bool:
    """Whether ``provider`` reads the file at ``path``, judged by its extension.

    The one admission a folder scan applies: a format token reads the
    extensions its format declares, and ``auto`` reads the exports it picks
    out of a folder.
    """
    accepted = _FORMAT_EXTENSIONS.get(provider, IMPORTABLE_SOURCE_EXTENSIONS)
    return path.suffix.lower() in accepted


def plan_ledger_import_sources(path: Path, provider: LedgerProviderID) -> tuple[Path, ...]:
    """Resolve one import target into the ordered files to read.

    A file is itself; a directory is its children that ``provider`` reads, by
    :func:`ledger_provider_reads`. The filter is what keeps a stray note from
    being handed to a statement parser, and refusing an empty directory
    matters because the alternative is an import that reports success having
    read nothing.

    Order is :func:`scan_directory`'s deterministic sort. That is load-bearing
    rather than incidental: several files fold into one aggregated result, and
    a filesystem-dependent order would make the same folder import differently
    on two machines.

    Args:
        path: The file or directory the operator named.
        provider: The format the import reads.

    Returns:
        The files to import, in the order they will be read.

    Raises:
        TransactionValidationError: When ``path`` is a directory holding no
            file ``provider`` reads.
    """
    if not path.is_dir():
        return (path,)
    files = tuple(
        child
        for child in scan_directory(path, select=DirectoryEntryKind.FILES)
        if ledger_provider_reads(provider, child)
    )
    if not files:
        raise TransactionValidationError(
            f"no importable statement file in directory {str(path)!r}",
            context={
                "path": str(path),
                "accepted_extensions": ", ".join(
                    sorted(_FORMAT_EXTENSIONS.get(provider, IMPORTABLE_SOURCE_EXTENSIONS))
                ),
            },
        )
    return files


__all__ = [
    "IMPORTABLE_SOURCE_EXTENSIONS",
    "LedgerProviderID",
    "PreparedLedgerSourceImport",
    "StatementAccountFact",
    "aggregate_ledger_import_results",
    "bind_prepared_import_to_own_account",
    "describe_statement_account",
    "import_ledger_transactions",
    "installed_ledger_extensions",
    "installed_ledger_providers",
    "ledger_provider_reads",
    "persist_prepared_ledger_source_import",
    "plan_ledger_import_sources",
    "prepare_ledger_source_import",
]
