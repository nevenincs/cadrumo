"""Run ledger statement imports through exact-profile runtime custody."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.profile_binding import bound_profile_client, require_profile_client
from cadrumo_client.commands.registered_operation import run_registered_operation
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.commands.registered_operation_errors import invalid_completion_error
from cadrumo_client.commands.secure_input import read_protected_document_stdin

from ...application.ledger.actions_import import LedgerProviderID
from ...application.ledger.import_operation import (
    LEDGER_IMPORT_OPERATION_DEFINITION_ID,
    MAX_LEDGER_IMPORT_FILES,
    LedgerImportRequest,
    LedgerImportResultProjection,
    LedgerImportStreamRequest,
)
from ...application.ledger.import_ports import ProtectedStatementProvider
from ...application.ledger.import_stream_operation import LedgerImportStreamProjection
from ...application.operations.public_period import PublicPeriod
from ...application.operations.secret_submission import LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID
from ...core.bucket_pointer import require_active_bucket_id
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.period import Period
from ...domain.transactions.errors import TransactionValidationError

_STREAM_INPUT_REFUSAL_LOCALE_KEY = "cli.ledger.import.stream_input_refused"


def require_ledger_import_correlation(
    completed: RegisteredOperationCompletion[LedgerImportResultProjection],
    profile_id: UUID,
    files: tuple[Path, ...],
    dry_run: bool,
    verify: bool,
    period: Period | None,
) -> None:
    """Require ledger import correlation."""
    result = completed.projection
    expected_effect = result.settled_effect
    # An import refused before any file was read accounts for no file: the
    # refusal names the registered accounts to choose from instead.
    accounts_for_files = completed.terminal_condition is OperationTerminalCondition.SUCCEEDED or bool(
        result.refused_files
    )
    invalid = (
        invalid_ledger_import_receipt(completed, result, profile_id, expected_effect)
        or invalid_ledger_import_selection(result, dry_run, verify, period)
        or len(result.validations) != len(result.sources)
        # The operation plans a named directory into its files, so each entry
        # accounts for at least one outcome.
        or (accounts_for_files and len(result.validations) + len(result.refused_files) < len(files))
    )
    if invalid:
        raise invalid_completion_error(completed)


def import_ledger_sources_for_cli(
    ctx: typer.Context,
    *,
    files: tuple[Path, ...],
    provider: LedgerProviderID,
    dry_run: bool,
    verify: bool,
    verify_source: Path | None,
    period: Period | None,
    own_account_id: str | None = None,
) -> RegisteredOperationCompletion[LedgerImportResultProjection]:
    """Submit the named files or directories to the exact profile and correlate the result."""
    if not files or len(files) > MAX_LEDGER_IMPORT_FILES:
        raise TransactionValidationError("ledger import source file count is outside the registered operation limit")
    client = require_profile_client(ctx, expected_profile_id=UUID(require_active_bucket_id()))
    completed = run_registered_operation(
        client,
        LedgerImportRequest(
            profile_id=client.profile_id,
            # The worker has its own storage-root cwd. Anchor the caller's
            # paths without resolving symlinks or changing source labels.
            files=tuple(path.absolute() for path in files),
            provider=provider,
            dry_run=dry_run,
            verify=verify,
            verify_source=verify_source.absolute() if verify_source is not None else None,
            period=PublicPeriod.from_period(period) if period is not None else None,
            own_account_id=own_account_id,
        ),
        definition_id=LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerImportResultProjection,
        request_version=1,
        result_version=1,
        timeout=120,
        # An import that wrote nothing settles refused with its result as the
        # refusal's detail; without it the command would know only the code.
        allow_refusal_detail=True,
    )
    require_ledger_import_correlation(completed, client.profile_id, files, dry_run, verify, period)
    return completed


def import_ledger_stream_for_cli(
    ctx: typer.Context,
    *,
    apply: bool,
    source_sha256: str | None,
    own_account_id: str | None,
    provider: ProtectedStatementProvider = ProtectedStatementProvider.CSV,
) -> LedgerImportStreamProjection:
    """Borrow the caller's redirected stdin only after the native operation accepts it."""
    client = bound_profile_client(ctx)
    if apply and source_sha256 is None:
        raise CliRefusedBoundaryError(translated_message="cli.ledger.import.stream_digest_required")
    try:
        request = LedgerImportStreamRequest(
            profile_id=client.profile_id,
            own_account_id=own_account_id,
            source_sha256=source_sha256,
            dry_run=not apply,
            provider=provider,
        )
    except ValueError:
        raise CliRefusedBoundaryError(translated_message="cli.ledger.import.stream_metadata_refused") from None
    completed = run_registered_operation(
        client,
        request,
        definition_id=LEDGER_IMPORT_STREAM_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(client.profile_id)),
        result_type=LedgerImportStreamProjection,
        request_version=1,
        result_version=1,
        timeout=120,
        secret=lambda: read_protected_document_stdin(refusal_message=_STREAM_INPUT_REFUSAL_LOCALE_KEY),
    )
    result = completed.projection
    if (
        completed.terminal_condition is not OperationTerminalCondition.SUCCEEDED
        or completed.refusal_code is not None
        or completed.effect is not result.settled_effect
        or result.profile_id != request.profile_id
        or result.dry_run is not request.dry_run
        or (
            result.refusal is None
            and (result.source_sha256 is None or request.source_sha256 not in {None, result.source_sha256})
        )
    ):
        raise invalid_completion_error(completed)
    return result


__all__ = ["import_ledger_sources_for_cli", "import_ledger_stream_for_cli"]


def invalid_ledger_import_receipt(
    completed: RegisteredOperationCompletion[LedgerImportResultProjection],
    result: LedgerImportResultProjection,
    profile_id: UUID,
    expected_effect: OperationEffect,
) -> bool:
    """Invalid ledger import receipt.

    An import that wrote nothing settles refused and carries its result as the
    refusal's own detail, so the command can say which statement problem, which
    rows or which accounts refused it. That refusal is a settled outcome of this
    exact operation; any other terminal condition is not.
    """
    settled = (
        completed.terminal_condition is OperationTerminalCondition.SUCCEEDED and completed.refusal_code is None
    ) or (
        completed.terminal_condition is OperationTerminalCondition.REFUSED
        and completed.refusal_code is not None
        and completed.effect is OperationEffect.NONE
    )
    return (
        not settled
        or completed.effect is not expected_effect
        or (result.profile_id != profile_id)
        or (result.bucket_id != str(profile_id))
    )


def invalid_ledger_import_selection(
    result: LedgerImportResultProjection, dry_run: bool, verify: bool, period: Period | None
) -> bool:
    """Invalid ledger import selection."""
    return (
        result.dry_run is not dry_run
        or result.verify is not verify
        or result.period != (PublicPeriod.from_period(period) if period is not None else None)
    )
