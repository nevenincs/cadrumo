"""Focused exact-profile and bounded-staging tests for ledger import."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import override
from uuid import UUID

import pytest
from pydantic import ValidationError

from cadrumo_client.contracts.model_runs import ModelRunRefusalCode
from cadrumo_client.contracts.projection_pages import (
    ProjectionPageRequest,
    encode_projection_document,
    project_encoded_page,
)

from ....core.config import override_settings
from ....core.decimal.grammar import DecimalSeparator
from ....core.errors.severity import BaseSeverity
from ....core.external_constants import OutputLanguage
from ....core.i18n.render import lookup_translation, tr
from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....core.operator_action_enums import ActionEvidenceProvenance, NoRecoveryOutcome
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.tests.authored_editions import filing_year_envelope
from ....domain.calculations.registry.tests.published_authority import published_supported_filing_years
from ....domain.currency.service import CurrencyNormalizationService
from ....domain.transactions.enums import TransactionDirection
from ....domain.transactions.models import BucketTransactionRef, TransactionCatalogue
from ....domain.transactions.own_accounts import OwnAccountHolding, OwnAccountRegister, OwnBankAccountDetails
from ...operations.execution_actor import OperationExecutionCaller
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operator_actions.preconditions import no_action_precondition_verdict
from ...tests.operation_host_fakes import RecordingEvents, executor_context
from ...transactions.diagnostics import LedgerImportDiagnosticKind
from ...user_profile.access_contracts import SessionKind
from ..actions_import import LedgerProviderID
from ..import_operation import (
    LEDGER_IMPORT_OPERATION_DEFINITION_ID,
    MAX_LEDGER_IMPORT_EVENTS,
    MAX_LEDGER_IMPORT_FILES,
    MAX_LEDGER_IMPORT_LISTED_ROWS,
    MAX_LEDGER_IMPORT_ROWS,
    LedgerImportExecutionResult,
    LedgerImportExecutor,
    LedgerImportOperationPorts,
    LedgerImportOwnAccountChoice,
    LedgerImportRequest,
    LedgerImportResultProjection,
    project_ledger_import_result,
)
from ..import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportPorts,
    LedgerImportReaderUnavailableError,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
)
from ..models import (
    LedgerImportDiagnosticReport,
    LedgerImportLikelyDuplicate,
    LedgerImportPreviewRow,
    LedgerImportRateProblem,
    LedgerImportRowWithoutRate,
    LedgerSourceImportResult,
    LedgerSourceValidationReport,
    LedgerSourceVerificationReport,
)
from .unused_repository_ports import ProfileOnlyCatalogueRepository, UnusedBucketEventRepository

_HORIZON = filing_year_envelope().horizon

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
# The ports are doubles keyed on file name; the request still names each file as the runtime requires.
_SOURCES = Path(__file__).resolve().parent / "statements"


@pytest.mark.parametrize(
    ("statement", "verify_source"),
    [(Path("one.csv"), None), (_SOURCES / "one.csv", Path("ledger.csv"))],
)
def test_import_request_refuses_a_path_the_runtime_would_place_itself(
    statement: Path, verify_source: Path | None
) -> None:
    with pytest.raises(ValueError, match="ledger import paths must be absolute"):
        LedgerImportRequest(
            profile_id=_PROFILE, files=(statement,), provider=LedgerProviderID.CSV, verify_source=verify_source
        )


class _Cancellation:
    def __init__(self) -> None:
        self.active = False
        self.entries = 0

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        self.entries += 1
        self.active = True
        try:
            yield
        finally:
            self.active = False


class _Resolver:
    def resolve(self, *, provider_id: str, path: Path, operation: PinnedAuthorityOperation) -> None:
        del operation
        raise AssertionError(f"prepare was replaced for {provider_id}:{path}")


class _Location:
    def path_for(self, *, bucket_id: str) -> str:
        return f"fake://{bucket_id}"


class _NoOwnAccounts:
    """A profile that has registered no own bank account."""

    def load(self) -> OwnAccountRegister:
        return OwnAccountRegister()

    def mutate(self, change: Callable[[OwnAccountRegister], OwnAccountRegister]) -> OwnAccountRegister:
        raise AssertionError("ledger import never writes the own-account register")


class _RegisteredOwnAccounts:
    """A profile that has registered the given own accounts."""

    def __init__(self, register: OwnAccountRegister) -> None:
        self._register = register

    def load(self) -> OwnAccountRegister:
        return self._register

    def mutate(self, change: Callable[[OwnAccountRegister], OwnAccountRegister]) -> OwnAccountRegister:
        raise AssertionError("ledger import never writes the own-account register")


class _PortsFactory:
    def __init__(
        self,
        operation: PinnedAuthorityOperation,
        transaction_repository: ProfileOnlyCatalogueRepository[TransactionCatalogue],
        own_accounts: _NoOwnAccounts | _RegisteredOwnAccounts | None = None,
    ) -> None:
        self.operation = operation
        self.transaction_repository = transaction_repository
        self.own_accounts = _NoOwnAccounts() if own_accounts is None else own_accounts

    def __call__(self, *, bucket_id: str, operation: PinnedAuthorityOperation) -> LedgerImportOperationPorts:
        assert bucket_id == str(_PROFILE)
        assert operation is self.operation
        return LedgerImportOperationPorts(
            import_ports=LedgerImportPorts(provider_resolver=_Resolver(), catalogue_location=_Location()),
            transaction_repository=self.transaction_repository,
            bucket_event_repository=UnusedBucketEventRepository(),
            currency_normalizer=CurrencyNormalizationService(),
            operation=operation,
            own_accounts=self.own_accounts,
        )


def _source_result(*, bucket_id: str, rows: int) -> LedgerSourceImportResult:
    return LedgerSourceImportResult(
        rows=rows,
        imported=rows,
        skipped=0,
        likely_duplicates=0,
        dry_run=False,
        verify=False,
        bucket_id=bucket_id,
        validations=(LedgerSourceValidationReport(valid=True),),
        sources=(LedgerSourceVerificationReport(requested=False),),
    )


def _parsed_rows(count: int, digest: str) -> tuple[SimpleNamespace, ...]:
    """Parsed rows carrying the digest of the bytes they were read from, as provider rows do."""
    return (SimpleNamespace(raw=SimpleNamespace(provenance=SimpleNamespace(source_sha256=digest))),) * count


class _StoringOperands:
    """Secure-operand port that keeps every stored execution result for inspection."""

    def __init__(self, stored: list[LedgerImportExecutionResult]) -> None:
        self._stored = stored

    async def put(self, result: LedgerImportExecutionResult, *, written_at):
        del written_at
        self._stored.append(result)
        return "secure-result-reference"


def _install_import_pipeline(monkeypatch: pytest.MonkeyPatch, *, prepare, persist) -> None:
    """Pin the active profile and substitute the staging and persistence seams of the import executor."""
    from .. import import_operation as operation_module

    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(operation_module, "prepare_ledger_source_import", prepare)
    monkeypatch.setattr(operation_module, "persist_prepared_ledger_source_import", persist)


def test_import_request_rejects_more_than_the_registered_file_limit() -> None:
    with pytest.raises(ValidationError):
        LedgerImportRequest(
            profile_id=_PROFILE,
            files=tuple(_SOURCES / f"{index}.csv" for index in range(MAX_LEDGER_IMPORT_FILES + 1)),
            provider=LedgerProviderID.CSV,
        )


def test_over_budget_file_is_refused_before_persist_and_later_small_file_fits(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """Row limits are applied during staging, before any source reaches persistence."""
    counts = {"first.csv": MAX_LEDGER_IMPORT_ROWS - 1, "over.csv": 2, "later.csv": 1}
    prepared_paths: list[str] = []
    persisted_paths: list[str] = []
    cancellation = _Cancellation()
    events = RecordingEvents()
    stored: list[LedgerImportExecutionResult] = []
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        assert not cancellation.active
        name = command.path.name
        prepared_paths.append(name)
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=None,
                set_aside_rows=(),
                parsed_rows=_parsed_rows(counts[name], "a" * 64),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del bucket_event_repository, currency_normalizer
        assert cancellation.active
        assert transaction_repository is repository
        name = staged.command.path.name
        persisted_paths.append(name)
        return _source_result(bucket_id=str(_PROFILE), rows=counts[name])

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=persist)
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=cancellation,
        events=events,
        operands=_StoringOperands(stored),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(
            profile_id=_PROFILE,
            files=tuple(_SOURCES / name for name in counts),
            provider=LedgerProviderID.CSV,
        ),
    )

    reference = asyncio.run(LedgerImportExecutor(_PortsFactory(operation, repository)).execute(request, context))

    assert reference == "secure-result-reference"
    assert prepared_paths == ["first.csv", "over.csv", "later.csv"]
    assert persisted_paths == ["first.csv", "later.csv"]
    assert cancellation.entries == 1
    assert not cancellation.active
    assert events.phases == [LEDGER_IMPORT_OPERATION_DEFINITION_ID]
    assert events.effects == [OperationEffect.UNKNOWN, OperationEffect.UPDATED]
    execution = stored[0]
    assert [item.file_name for item in execution.files] == ["first.csv", "later.csv"]
    assert [(item.file_name, item.reason_code) for item in execution.refused_files] == [
        ("over.csv", "result_limit"),
    ]


@pytest.mark.parametrize(("rows", "imports"), [(MAX_LEDGER_IMPORT_ROWS, True), (MAX_LEDGER_IMPORT_ROWS + 1, False)])
def test_a_file_at_the_row_bound_imports_and_one_row_more_is_refused_with_the_bound_in_words(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation, *, rows: int, imports: bool
) -> None:
    """One file of exactly the bound imports; one row more is refused whole before persistence, saying the bound."""
    persisted: list[str] = []
    stored: list[LedgerImportExecutionResult] = []
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=None,
                set_aside_rows=(),
                parsed_rows=_parsed_rows(rows, "a" * 64),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del transaction_repository, bucket_event_repository, currency_normalizer, operation
        persisted.append(staged.command.path.name)
        return _source_result(bucket_id=str(_PROFILE), rows=rows)

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=persist)
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=_Cancellation(),
        events=RecordingEvents(),
        operands=_DigestOperands(stored),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(profile_id=_PROFILE, files=(_SOURCES / "year.csv",), provider=LedgerProviderID.CSV),
    )

    outcome = asyncio.run(LedgerImportExecutor(_PortsFactory(operation, repository)).execute(request, context))

    (execution,) = stored
    if imports:
        assert outcome == "d" * 64
        assert persisted == ["year.csv"]
        assert execution.refused_files == ()
        return
    assert isinstance(outcome, OperationRefusalEvidence)
    assert persisted == []
    (refusal,) = execution.refused_files
    assert (refusal.file_name, refusal.reason_code) == ("year.csv", "result_limit")
    assert refusal.remedy_words == tr("transactions.import.row_limit_remedy", limit=MAX_LEDGER_IMPORT_ROWS)
    assert str(MAX_LEDGER_IMPORT_ROWS) in refusal.remedy_words


def test_a_file_whose_parsed_bytes_differ_from_the_preview_digest_is_refused_before_persist(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """Apply imports only the bytes a preview reported; a changed file is refused, never written."""
    digests = {"kept.csv": "b" * 64, "changed.csv": "c" * 64}
    persisted_paths: list[str] = []
    stored: list[LedgerImportExecutionResult] = []
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=None,
                set_aside_rows=(),
                parsed_rows=_parsed_rows(2, digests[command.path.name]),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del transaction_repository, bucket_event_repository, currency_normalizer
        persisted_paths.append(staged.command.path.name)
        return _source_result(bucket_id=str(_PROFILE), rows=2)

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=persist)
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=_Cancellation(),
        events=RecordingEvents(),
        operands=_StoringOperands(stored),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(
            profile_id=_PROFILE,
            files=(_SOURCES / "kept.csv", _SOURCES / "changed.csv"),
            provider=LedgerProviderID.CSV,
            # The preview saw "changed.csv" with other bytes than it holds now.
            expected_source_sha256=("b" * 64, "d" * 64),
        ),
    )

    asyncio.run(LedgerImportExecutor(_PortsFactory(operation, repository)).execute(request, context))

    assert persisted_paths == ["kept.csv"]
    execution = stored[0]
    assert [(item.file_name, item.file_index, item.source_sha256) for item in execution.files] == [
        ("kept.csv", 0, "b" * 64),
    ]
    assert [(item.file_name, item.reason_code) for item in execution.refused_files] == [
        ("changed.csv", "source_changed"),
    ]


def test_import_request_requires_one_expected_digest_per_file() -> None:
    with pytest.raises(ValidationError):
        LedgerImportRequest(
            profile_id=_PROFILE,
            files=(_SOURCES / "one.csv", _SOURCES / "two.csv"),
            provider=LedgerProviderID.CSV,
            expected_source_sha256=("a" * 64,),
        )


_SESSION_CLIENT = UUID("5aa00000-0000-4000-8000-0000000000dd")


@pytest.mark.parametrize(
    ("frontend", "recorded"),
    [
        (OperationFrontendProjection.EXTERNAL_CLIENT, f"automation:external-client.attended.{_SESSION_CLIENT}"),
        (OperationFrontendProjection.CLI, str(_PROFILE)),
        (OperationFrontendProjection.TUI, str(_PROFILE)),
        (None, str(_PROFILE)),
    ],
    ids=["external_client", "cli", "tui", "no-session-host"],
)
def test_each_source_is_staged_under_the_session_label_for_automation_and_the_profile_otherwise(
    monkeypatch: pytest.MonkeyPatch,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection | None,
    recorded: str,
) -> None:
    """The import request carries no label, so the staged command names the session or the profile."""
    actors: list[str] = []
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        actors.append(command.actor)
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=None,
                set_aside_rows=(),
                parsed_rows=_parsed_rows(1, "a" * 64),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del staged, transaction_repository, bucket_event_repository, currency_normalizer
        return _source_result(bucket_id=str(_PROFILE), rows=1)

    def session_host(identity: OperationIdentity) -> OperationExecutionCaller:
        assert frontend is not None and identity.definition_id == LEDGER_IMPORT_OPERATION_DEFINITION_ID
        return OperationExecutionCaller(frontend=frontend, session_kind=SessionKind.ATTENDED, client_id=_SESSION_CLIENT)

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=persist)
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=_Cancellation(),
        events=RecordingEvents(),
        operands=_StoringOperands([]),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(
            profile_id=_PROFILE, files=(_SOURCES / "first.csv", _SOURCES / "second.csv"), provider=LedgerProviderID.CSV
        ),
    )
    executor = LedgerImportExecutor(
        _PortsFactory(operation, repository), execution_caller_reader=None if frontend is None else session_host
    )

    assert asyncio.run(executor.execute(request, context)) == "secure-result-reference"

    assert actors == [recorded, recorded]


def _stored_duplicate(transaction_id: str) -> LedgerImportDiagnosticReport:
    """The canonical record of one row the ledger already holds, as the import writes it per row."""
    return LedgerImportDiagnosticReport(
        kind="duplicate",
        severity="info",
        message="transactions.import.message_082074",
        affected_transaction_ids=(transaction_id,),
    )


def _imported_once(operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch, *, rows: int, stored: int):
    """Preview one statement of ``rows`` rows of which ``stored`` are already in the ledger, and project it."""
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))
    results: list[LedgerImportExecutionResult] = []

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=None,
                set_aside_rows=(),
                parsed_rows=_parsed_rows(rows, "a" * 64),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del staged, transaction_repository, bucket_event_repository, currency_normalizer
        return LedgerSourceImportResult(
            rows=rows,
            imported=rows - stored,
            skipped=stored,
            likely_duplicates=0,
            dry_run=True,
            verify=False,
            bucket_id=str(_PROFILE),
            validations=(LedgerSourceValidationReport(valid=True),),
            sources=(LedgerSourceVerificationReport(requested=False),),
            diagnostics=tuple(_stored_duplicate(f"tx-{index}") for index in range(stored)),
        )

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=persist)
    subject = profile_operation_subject(str(_PROFILE))
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=_Cancellation(),
        events=RecordingEvents(),
        operands=_StoringOperands(results),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=subject,
        payload=LedgerImportRequest(
            profile_id=_PROFILE, files=(_SOURCES / "statement.csv",), provider=LedgerProviderID.CSV, dry_run=True
        ),
    )
    asyncio.run(LedgerImportExecutor(_PortsFactory(operation, repository)).execute(request, context))
    receipt = OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64, definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID, subject_ref=subject
        ),
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=datetime(_HORIZON, 11, 8, 12, 0, tzinfo=UTC),
        result_ref="secure-result-reference",
    )
    return project_ledger_import_result(results[0], receipt)


def test_a_preview_whose_every_row_is_stored_names_that_once(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """DISCRIMINATING: 39 stored rows are one notice that every row is stored, not 39 notices that some are."""
    projected = _imported_once(operation, monkeypatch, rows=39, stored=39)

    assert projected.skipped == 39
    assert [(item.kind, item.message, item.affected_transaction_ids) for item in projected.diagnostics] == [
        ("duplicate", "transactions.import.all_rows_already_in_ledger", ()),
    ]


def test_a_preview_with_some_rows_stored_names_that_once(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    projected = _imported_once(operation, monkeypatch, rows=39, stored=3)

    assert [item.message for item in projected.diagnostics] == ["transactions.import.some_rows_already_in_ledger"]


def test_a_preview_with_no_row_stored_names_none(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    projected = _imported_once(operation, monkeypatch, rows=39, stored=0)

    assert projected.diagnostics == ()


def _settled_receipt(effect: OperationEffect) -> OperationTerminalReceipt:
    return OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=effect,
        settled_at=datetime.now(tz=UTC),
        result_ref="secure-result-reference",
    )


def _execution_at_the_row_bound(*, dry_run: bool) -> LedgerImportExecutionResult:
    """One file of ``MAX_LEDGER_IMPORT_ROWS`` rows, every per-row list full, the remittance at its 140 characters."""
    rows = MAX_LEDGER_IMPORT_ROWS
    support = published_supported_filing_years()
    assert support is not None
    booked = date(min(support.years), 1, 1)
    refs = tuple(BucketTransactionRef(bucket_id=str(_PROFILE), transaction_id=f"{index:064x}") for index in range(rows))
    repeated = tuple(
        LedgerImportDiagnosticReport(
            kind=LedgerImportDiagnosticKind.DUPLICATE.value,
            severity=BaseSeverity.WARNING.value,
            message="transactions.import.message_053465",
            affected_transaction_ids=(ref.transaction_id,),
        )
        for ref in refs
    )
    gap = LedgerImportDiagnosticReport(
        kind=LedgerImportDiagnosticKind.GAP.value,
        severity=BaseSeverity.WARNING.value,
        message="transactions.import.message_829073",
    )
    preview = LedgerImportPreviewRow(
        booked_date=booked,
        value_date=booked + timedelta(days=1),
        amount="123456.78",
        currency="EUR",
        direction=next(iter(TransactionDirection)),
        description="d" * 140,
        counterparty="c" * 70,
        outcome="likely_duplicate",
    )
    result = LedgerSourceImportResult(
        rows=rows,
        imported=rows,
        skipped=0,
        likely_duplicates=rows,
        dry_run=dry_run,
        verify=False,
        bucket_id=str(_PROFILE),
        import_batch_id=None if dry_run else "a" * 64,
        bucket_event_ids=() if dry_run else tuple(f"{index:064x}" for index in range(4 * rows)),
        imported_transaction_refs=refs,
        likely_duplicate_transaction_refs=refs,
        likely_duplicate_matches=tuple(
            LedgerImportLikelyDuplicate(
                transaction_id=ref.transaction_id, row=index + 2, matched_transaction_id="f" * 64
            )
            for index, ref in enumerate(refs)
        ),
        validations=(LedgerSourceValidationReport(valid=True),),
        sources=(LedgerSourceVerificationReport(requested=False),),
        rows_without_rate=tuple(
            LedgerImportRowWithoutRate(row=index + 2, currency="USD", problem=LedgerImportRateProblem.NO_PUBLISHED_RATE)
            for index in range(rows)
        ),
        diagnostics=(*repeated, gap),
        preview_rows=(preview,) * rows if dry_run else (),
    )
    set_aside = tuple(
        LedgerImportRowFinding(
            row=index + 2, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.ZERO_AMOUNT
        )
        for index in range(rows)
    )
    return LedgerImportExecutionResult.model_validate(
        {
            "profile_id": _PROFILE,
            "dry_run": dry_run,
            "verify": False,
            "files": ({"file_name": "year.csv", "file_index": 0, "result": result, "skipped_rows": set_aside},),
        }
    )


@pytest.mark.parametrize("dry_run", [False, True])
def test_an_import_at_the_row_bound_counts_every_row_and_names_only_the_first(*, dry_run: bool) -> None:
    """The answer of an import is bounded whatever its rows: counts are whole, per-row lists name the first rows."""
    projected = project_ledger_import_result(
        _execution_at_the_row_bound(dry_run=dry_run),
        _settled_receipt(OperationEffect.NONE if dry_run else OperationEffect.UPDATED),
    )

    assert (projected.rows, projected.imported, projected.likely_duplicates) == (MAX_LEDGER_IMPORT_ROWS,) * 3
    assert projected.zero_amount_row_count == MAX_LEDGER_IMPORT_ROWS
    listed = (
        projected.imported_transaction_refs,
        projected.likely_duplicate_transaction_refs,
        projected.likely_duplicate_matches,
        projected.zero_amount_rows,
        projected.rows_without_rate,
    )
    assert [len(items) for items in listed] == [MAX_LEDGER_IMPORT_LISTED_ROWS] * 5
    assert projected.rows_without_rate_count == MAX_LEDGER_IMPORT_ROWS
    assert [ref.transaction_id for ref in projected.imported_transaction_refs] == [
        f"{index:064x}" for index in range(MAX_LEDGER_IMPORT_LISTED_ROWS)
    ]
    assert [row.row for row in projected.zero_amount_rows] == list(range(2, MAX_LEDGER_IMPORT_LISTED_ROWS + 2))
    # Every per-row diagnostic past the listed rows is withheld; the statement's own is kept.
    assert [item.message for item in projected.diagnostics] == [
        *(["transactions.import.message_053465"] * MAX_LEDGER_IMPORT_LISTED_ROWS),
        "transactions.import.message_829073",
    ]
    if dry_run:
        assert projected.bucket_event_ids == ()
        assert [len(item.rows) for item in projected.preview_files] == [MAX_LEDGER_IMPORT_LISTED_ROWS]
    else:
        assert len(projected.bucket_event_ids) == MAX_LEDGER_IMPORT_EVENTS
        assert projected.preview_files == ()


@pytest.mark.parametrize("dry_run", [False, True])
def test_the_answer_of_an_import_at_the_row_bound_reads_back_whole_from_a_few_pages(*, dry_run: bool) -> None:
    """The bounded answer travels through the projection pages and reassembles to the same document."""
    projected = project_ledger_import_result(
        _execution_at_the_row_bound(dry_run=dry_run),
        _settled_receipt(OperationEffect.NONE if dry_run else OperationEffect.UPDATED),
    )
    document = encode_projection_document(projected.model_dump(mode="json"))
    pages = [project_encoded_page(document, ProjectionPageRequest())]
    while (offset := pages[-1].offset + len(pages[-1].decode())) < pages[-1].total_bytes:
        pages.append(
            project_encoded_page(document, ProjectionPageRequest(offset=offset, expected_digest=document.digest))
        )

    # A row named in every list is under 1.25 KiB of the document, so the answer stays within one page per 25 rows.
    assert len(pages) <= MAX_LEDGER_IMPORT_LISTED_ROWS // 25
    read_back = LedgerImportResultProjection.model_validate_json(b"".join(page.decode() for page in pages))
    assert read_back == projected


class _DigestOperands(_StoringOperands):
    """Secure-operand port answering a content digest, as a refusal's detail reference must be."""

    @override
    async def put(self, result: LedgerImportExecutionResult, *, written_at):
        await super().put(result, written_at=written_at)
        return "d" * 64


def _refused_import(
    operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    *,
    prepare,
    own_accounts: _RegisteredOwnAccounts | None = None,
    dry_run: bool = False,
    persist=None,
) -> tuple[object, list[LedgerImportExecutionResult], RecordingEvents]:
    """Run one import of ``statement.csv`` whose staging ``prepare`` decides, and return what it settled.

    ``persist`` stands for the store a read file reaches; by default no file does.
    """
    repository = ProfileOnlyCatalogueRepository[TransactionCatalogue](str(_PROFILE))
    stored: list[LedgerImportExecutionResult] = []
    events = RecordingEvents()

    def refusing_persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        raise AssertionError("a refused file is never persisted")

    _install_import_pipeline(monkeypatch, prepare=prepare, persist=refusing_persist if persist is None else persist)
    context = executor_context(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        profile_id=str(_PROFILE),
        operation=operation,
        cancellation=_Cancellation(),
        events=events,
        operands=_DigestOperands(stored),
    )
    request = OperationRequest(
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=LedgerImportRequest(
            profile_id=_PROFILE, files=(_SOURCES / "statement.csv",), provider=LedgerProviderID.CSV, dry_run=dry_run
        ),
    )
    outcome = asyncio.run(
        LedgerImportExecutor(_PortsFactory(operation, repository, own_accounts)).execute(request, context)
    )
    return outcome, stored, events


def _refused_receipt(refusal_code: str) -> OperationTerminalReceipt:
    return OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=1,
        condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.NONE,
        settled_at=datetime(_HORIZON, 11, 8, 12, 0, tzinfo=UTC),
        refusal_ref=refusal_code,
        refusal_detail_ref="d" * 64,
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_import_whose_every_file_is_refused_settles_refused_naming_each_file(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation, dry_run: bool
) -> None:
    """Nothing read is a refusal, never a success that imported nothing; its detail names the refused file."""

    def prepare(command, *, ports, own_accounts, operation):
        del command, ports, own_accounts, operation
        raise LedgerImportInvalidRowsError(
            "refused", findings=(), valid_row_count=0, statement_problems=(LedgerImportStatementProblem.NO_DATA_ROWS,)
        )

    outcome, stored, events = _refused_import(operation, monkeypatch, prepare=prepare, dry_run=dry_run)

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == "REFUSED_LEDGER_IMPORT_FILES_REFUSED"
    assert events.effects == [OperationEffect.NONE]
    (refusal,) = stored[0].refused_files
    assert refusal.reason_code == "invalid_rows"
    assert refusal.statement_problems == (LedgerImportStatementProblem.NO_DATA_ROWS,)
    assert refusal.finding_words
    assert refusal.remedy_words is None
    projected = project_ledger_import_result(stored[0], _refused_receipt(outcome.refusal_code))
    assert projected.imported == 0
    assert projected.refused_files == stored[0].refused_files


_ZERO_AMOUNT_ROW = LedgerImportRowFinding(
    row=3, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.ZERO_AMOUNT
)


def _read_statement(
    *,
    parsed: int,
    set_aside: tuple[LedgerImportRowFinding, ...],
    stored: int = 0,
    mixed: DecimalSeparator | None = None,
) -> tuple[Callable[..., SimpleNamespace], Callable[..., LedgerSourceImportResult]]:
    """A ``prepare`` and a ``persist`` for one statement of ``parsed`` movements, ``stored`` of them held already."""

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None,
                mixed_decimal_separator=mixed,
                set_aside_rows=set_aside,
                parsed_rows=_parsed_rows(parsed, "a" * 64),
            ),
        )

    def persist(staged, *, transaction_repository, bucket_event_repository, currency_normalizer, operation):
        del staged, transaction_repository, bucket_event_repository, currency_normalizer, operation
        return _source_result(bucket_id=str(_PROFILE), rows=parsed).model_copy(
            update={"imported": parsed - stored, "skipped": stored}
        )

    return prepare, persist


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_import_whose_every_row_is_set_aside_settles_refused_keeping_the_set_aside_rows(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation, dry_run: bool
) -> None:
    """A file read to nothing but zero-amount rows imports nothing, so it is refused rather than succeeded."""
    prepare, persist = _read_statement(parsed=0, set_aside=(_ZERO_AMOUNT_ROW,))

    outcome, stored, events = _refused_import(operation, monkeypatch, prepare=prepare, persist=persist, dry_run=dry_run)

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == "REFUSED_LEDGER_IMPORT_FILES_REFUSED"
    assert events.effects[-1] is OperationEffect.NONE
    assert OperationEffect.UPDATED not in events.effects
    assert stored[0].refused_files == ()
    projected = project_ledger_import_result(stored[0], _refused_receipt(outcome.refusal_code))
    assert projected.imported == 0
    assert [(row.file_index, row.row, row.problem) for row in projected.zero_amount_rows] == [
        (0, 3, LedgerImportRowProblem.ZERO_AMOUNT)
    ]
    assert (projected.rows, projected.skipped, projected.zero_amount_row_count) == (0, 0, 1)


def test_a_refusal_for_set_aside_rows_is_worded_for_them_in_every_language() -> None:
    for locale in ("en", "es", "ca", "hu"):
        words = tr("errors.refused.refused_ledger_import_files_refused", locale=locale)
        assert words != "errors.refused.refused_ledger_import_files_refused"
    assert "set aside" in tr("errors.refused.refused_ledger_import_files_refused", locale="en")


@pytest.mark.parametrize(
    ("parsed", "stored", "set_aside"),
    [
        pytest.param(2, 0, (_ZERO_AMOUNT_ROW,), id="zero_and_nonzero_rows"),
        pytest.param(2, 2, (), id="reimport_of_rows_all_stored"),
        pytest.param(2, 2, (_ZERO_AMOUNT_ROW,), id="reimport_with_a_zero_row_too"),
    ],
)
def test_an_import_that_read_a_movement_is_not_refused_for_its_set_aside_rows(
    monkeypatch: pytest.MonkeyPatch,
    operation: PinnedAuthorityOperation,
    parsed: int,
    stored: int,
    set_aside: tuple[LedgerImportRowFinding, ...],
) -> None:
    """Rows set aside beside rows read, or rows already stored, leave the import succeeded."""
    prepare, persist = _read_statement(parsed=parsed, set_aside=set_aside, stored=stored)

    outcome, results, events = _refused_import(operation, monkeypatch, prepare=prepare, persist=persist)

    assert outcome == "d" * 64
    assert events.effects[-1] is (OperationEffect.NONE if stored == parsed else OperationEffect.UPDATED)
    assert results[0].files[0].skipped_rows == set_aside


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_import_naming_no_own_account_for_unlinked_rows_is_refused_listing_every_registered_account(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation, dry_run: bool
) -> None:
    """Rows are never stored unlinked while an account is registered; an account without an IBAN is listed too.

    Nothing is persisted: the refusal comes before any write, and a dry run is refused as the import would be.
    """
    register = OwnAccountRegister().with_new_account(
        OwnBankAccountDetails.model_validate({"label": "Cuenta en dólares", "holding": OwnAccountHolding.TITULAR})
    )

    def prepare(command, *, ports, own_accounts, operation):
        del ports, own_accounts, operation
        # The statement names no account, so its row binds to none.
        unlinked = SimpleNamespace(
            own_account_id=None, raw=SimpleNamespace(provenance=SimpleNamespace(source_sha256="a" * 64))
        )
        return SimpleNamespace(
            command=command,
            source=SimpleNamespace(
                statement_account=None, mixed_decimal_separator=None, set_aside_rows=(), parsed_rows=(unlinked,)
            ),
        )

    outcome, stored, events = _refused_import(
        operation, monkeypatch, prepare=prepare, own_accounts=_RegisteredOwnAccounts(register), dry_run=dry_run
    )

    assert isinstance(outcome, OperationRefusalEvidence)
    assert outcome.refusal_code == "REFUSED_LEDGER_IMPORT_OWN_ACCOUNT_REQUIRED"
    assert events.effects == [OperationEffect.NONE]
    (account,) = register.accounts
    projected = project_ledger_import_result(stored[0], _refused_receipt(outcome.refusal_code))
    assert projected.own_account_choices == (
        LedgerImportOwnAccountChoice(
            own_account_id=account.own_account_id, label="Cuenta en dólares", holding=OwnAccountHolding.TITULAR
        ),
    )


def test_a_statement_whose_reader_needs_a_model_states_its_setup_and_the_csv_alternative(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    """A PDF whose local AI is not running is a setup state, served with words, not a dead end."""
    verdict = no_action_precondition_verdict(
        condition_id="llm.agent.model_run_completed",
        facts={"model_run_refusal": ModelRunRefusalCode.SERVICE_UNAVAILABLE.value, "model_role": "text_extraction"},
        provenance=ActionEvidenceProvenance.RUNTIME_OBSERVATION,
        outcome=NoRecoveryOutcome.OPERATOR_DECISION,
    )

    def prepare(command, *, ports, own_accounts, operation):
        del command, ports, own_accounts, operation
        raise LedgerImportReaderUnavailableError(precondition_verdict=verdict)

    outcome, stored, _ = _refused_import(operation, monkeypatch, prepare=prepare, dry_run=True)

    assert isinstance(outcome, OperationRefusalEvidence)
    (refusal,) = stored[0].refused_files
    assert refusal.reason_code == "reader_unavailable"
    assert refusal.reader_setup is ModelRunRefusalCode.SERVICE_UNAVAILABLE
    assert refusal.reader_setup_words is not None
    assert refusal.reader_setup_words.strip()


def _succeeded_receipt(effect: OperationEffect) -> OperationTerminalReceipt:
    return OperationTerminalReceipt(
        identity=OperationIdentity(
            operation_id="a" * 64,
            definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
            subject_ref=profile_operation_subject(str(_PROFILE)),
        ),
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=effect,
        settled_at=datetime(_HORIZON, 11, 8, 12, 0, tzinfo=UTC),
        result_ref="d" * 64,
    )


@pytest.mark.parametrize("language", [language.value for language in OutputLanguage])
@pytest.mark.parametrize(
    ("separator", "key"),
    [
        (DecimalSeparator.COMMA, "transactions.import.mixed_number_format.comma"),
        (DecimalSeparator.PERIOD, "transactions.import.mixed_number_format.point"),
    ],
)
def test_a_preview_names_a_file_in_both_number_formats_and_the_one_it_was_read_in(
    monkeypatch: pytest.MonkeyPatch,
    operation: PinnedAuthorityOperation,
    language: str,
    separator: DecimalSeparator,
    key: str,
) -> None:
    prepare, persist = _read_statement(parsed=2, set_aside=(), stored=2, mixed=separator)

    with override_settings(cadrumo_output_language=language):
        _, stored, _ = _refused_import(operation, monkeypatch, prepare=prepare, persist=persist, dry_run=True)

    projected = project_ledger_import_result(stored[0], _succeeded_receipt(OperationEffect.NONE))
    (named,) = projected.mixed_number_formats
    assert (named.file_index, named.file_name, named.decimal_separator) == (0, "statement.csv", separator)
    assert named.words == lookup_translation(key, locale=language)


def test_a_file_in_one_number_format_is_not_named(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    prepare, persist = _read_statement(parsed=2, set_aside=(), stored=2)

    _, stored, _ = _refused_import(operation, monkeypatch, prepare=prepare, persist=persist, dry_run=True)

    projected = project_ledger_import_result(stored[0], _succeeded_receipt(OperationEffect.NONE))
    assert projected.mixed_number_formats == ()


def test_a_file_refused_for_the_amounts_of_the_other_format_says_so_before_its_rows(
    monkeypatch: pytest.MonkeyPatch, operation: PinnedAuthorityOperation
) -> None:
    unread = LedgerImportRowFinding(row=4, field=LedgerImportRowField.AMOUNT, problem=LedgerImportRowProblem.UNREADABLE)

    def prepare(command, *, ports, own_accounts, operation):
        del command, ports, own_accounts, operation
        raise LedgerImportInvalidRowsError(
            "refused", findings=(unread,), valid_row_count=2, mixed_decimal_separator=DecimalSeparator.COMMA
        )

    _, stored, _ = _refused_import(operation, monkeypatch, prepare=prepare, dry_run=True)

    (refusal,) = stored[0].refused_files
    assert refusal.mixed_decimal_separator is DecimalSeparator.COMMA
    assert len(refusal.finding_words) == 2
    assert refusal.finding_words[0] == tr("transactions.import.mixed_number_format.comma")
