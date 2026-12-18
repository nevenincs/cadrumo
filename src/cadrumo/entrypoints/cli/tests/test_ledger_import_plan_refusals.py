"""The import command hands the operation what the operator named and reads the plan's refusals back.

The operation plans a directory into its files. The command submits the path
as typed, one entry, and an import that read nothing because of the plan is
refused to the operator in the words it always was: an empty directory names
the directory the operator typed, and an over-long plan states the file limit.

The runtime submission is stood in for here: what is under test is what the
command sends and how it words what comes back. The operation's own planning
runs through the real executor beside the other entrypoint tests.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast
from uuid import UUID

import pytest
import typer
from typer.core import TyperCommand

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ....application.ledger.actions_import import LedgerProviderID
from ....application.ledger.import_operation import (
    MAX_LEDGER_IMPORT_FILES,
    LedgerImportFileRefusal,
    LedgerImportOwnAccountChoice,
    LedgerImportResultProjection,
)
from ....application.ledger.import_ports import LedgerImportInvalidRowsError, LedgerImportStatementProblem
from ....core.errors.error_codes import build_error_envelope
from ....core.i18n.render import tr
from ....core.operations import OperationEffect, OperationTerminalCondition
from ....domain.transactions.own_accounts import OwnAccountHolding
from .. import ledger_import_commands, operation_ledger_import

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")


def _submission_refused_with(
    monkeypatch: pytest.MonkeyPatch, reason_code: Literal["empty_directory", "file_limit"], *, named: Path
) -> list[tuple[Path, ...]]:
    """Stand in for the runtime submission with a result whose plan read nothing, and record what was sent."""
    submitted: list[tuple[Path, ...]] = []

    def submit(_ctx: typer.Context, *, files: tuple[Path, ...], **_options: object) -> object:
        submitted.append(files)
        return RegisteredOperationCompletion(
            operation_id="a" * 64,
            projection=LedgerImportResultProjection(
                profile_id=_PROFILE,
                rows=0,
                imported=0,
                skipped=0,
                likely_duplicates=0,
                dry_run=False,
                verify=False,
                bucket_id=str(_PROFILE),
                refused_files=(LedgerImportFileRefusal(file_name=named.name, reason_code=reason_code),),
            ),
            effect=OperationEffect.NONE,
        )

    monkeypatch.setattr(ledger_import_commands, "import_ledger_sources_for_cli", submit)
    return submitted


def _import(named: Path) -> None:
    ledger_import_commands.ledger_import(cast(typer.Context, object()), named, LedgerProviderID.AUTO)


def test_a_directory_is_submitted_as_typed_and_an_empty_one_is_refused_by_its_typed_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "statements"
    folder.mkdir()
    (folder / "a.csv").write_text("x", encoding="utf-8")
    (folder / "b.csv").write_text("x", encoding="utf-8")
    submitted = _submission_refused_with(monkeypatch, "empty_directory", named=folder)

    with pytest.raises(typer.BadParameter) as refused:
        _import(folder)

    # One entry, the directory itself: the command expands nothing.
    assert submitted == [(folder,)]
    assert refused.value.message == tr("cli.ledger.import.empty_directory", path=str(folder))


def test_an_over_long_plan_is_refused_with_the_file_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    folder = tmp_path / "statements"
    folder.mkdir()
    submitted = _submission_refused_with(monkeypatch, "file_limit", named=folder)

    with pytest.raises(typer.BadParameter) as refused:
        _import(folder)

    assert submitted == [(folder,)]
    assert refused.value.message == tr(
        "cli.ledger.errors.command_input_invalid",
        details=f"ledger import accepts at most {MAX_LEDGER_IMPORT_FILES} files per operation",
    )


def test_statement_stream_never_reads_stdin_before_contract_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    def deny_contract(*_args: object, **_kwargs: object) -> None:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_DENIED)

    monkeypatch.setattr(
        operation_ledger_import,
        "bound_profile_client",
        lambda _context: SimpleNamespace(
            profile_id=_PROFILE, session_id=UUID(int=5), frontend=None, contract=deny_contract
        ),
    )
    monkeypatch.setattr(
        operation_ledger_import,
        "read_protected_document_stdin",
        lambda **_kwargs: pytest.fail("statement stdin was read before admission"),
    )
    context = typer.Context(TyperCommand("test"))
    with pytest.raises(CliRefusedBoundaryError):
        operation_ledger_import.import_ledger_stream_for_cli(
            context, apply=True, source_sha256=None, own_account_id=None
        )
    with pytest.raises(FrontendRefusedError):
        operation_ledger_import.import_ledger_stream_for_cli(
            context, apply=False, source_sha256=None, own_account_id=None
        )


def _refused_import(
    monkeypatch: pytest.MonkeyPatch,
    *,
    refusal_code: str,
    refused_files: tuple[LedgerImportFileRefusal, ...] = (),
    own_account_choices: tuple[LedgerImportOwnAccountChoice, ...] = (),
) -> None:
    """Stand in for an import the worker settled refused, with its result as the refusal's detail."""

    def submit(_ctx: typer.Context, **_options: object) -> object:
        return RegisteredOperationCompletion(
            operation_id="b" * 64,
            projection=LedgerImportResultProjection(
                profile_id=_PROFILE,
                rows=0,
                imported=0,
                skipped=0,
                likely_duplicates=0,
                dry_run=False,
                verify=False,
                bucket_id=str(_PROFILE),
                refused_files=refused_files,
                own_account_choices=own_account_choices,
            ),
            effect=OperationEffect.NONE,
            terminal_condition=OperationTerminalCondition.REFUSED,
            refusal_code=refusal_code,
        )

    monkeypatch.setattr(ledger_import_commands, "import_ledger_sources_for_cli", submit)


def test_a_refused_statement_names_its_statement_problem_in_the_error_envelope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    named = tmp_path / "ledger-export.csv"
    named.write_text("x", encoding="utf-8")
    _refused_import(
        monkeypatch,
        refusal_code="REFUSED_LEDGER_IMPORT_FILES_REFUSED",
        refused_files=(
            LedgerImportFileRefusal(
                file_name=named.name,
                reason_code="invalid_rows",
                statement_problems=(LedgerImportStatementProblem.COLUMNS_UNRECOGNISED,),
                finding_words=(tr("transactions.import.statement_problem.columns_unrecognised"),),
            ),
        ),
    )

    with pytest.raises(LedgerImportInvalidRowsError) as refused:
        _import(named)

    envelope = build_error_envelope(refused.value)
    assert envelope.code == "REFUSED_LEDGER_IMPORT_ROWS_INVALID"
    assert envelope.context is not None
    # The refusal says which problem refused the statement, as its stable token and in words.
    assert envelope.context["statement_problems"] == "columns_unrecognised"
    assert tr("transactions.import.statement_problem.columns_unrecognised") in envelope.context["rows"]


def test_an_import_naming_no_own_account_lists_the_registered_accounts_in_the_error_envelope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    named = tmp_path / "statement.csv"
    named.write_text("x", encoding="utf-8")
    _refused_import(
        monkeypatch,
        refusal_code="REFUSED_LEDGER_IMPORT_OWN_ACCOUNT_REQUIRED",
        own_account_choices=(
            LedgerImportOwnAccountChoice(own_account_id="acc-01", label="Current", holding=OwnAccountHolding.TITULAR),
            LedgerImportOwnAccountChoice(own_account_id="acc-02", label="Savings", holding=OwnAccountHolding.COTITULAR),
        ),
    )

    with pytest.raises(CliRefusedBoundaryError) as refused:
        _import(named)

    envelope = build_error_envelope(refused.value)
    assert envelope.code == "REFUSED_LEDGER_IMPORT_OWN_ACCOUNT_REQUIRED"
    assert envelope.context is not None
    assert envelope.context["accounts"] == "acc-01 Current; acc-02 Savings"
    assert envelope.context["account_count"] == "2"
