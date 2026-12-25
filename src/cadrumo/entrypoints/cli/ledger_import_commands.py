"""Ledger import behavior handlers for ``aeat app ledger``."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import typer

from cadrumo_client.commands.errors import CliRecordedOperationError

from ...application.ledger.actions_import import LedgerProviderID
from ...application.ledger.import_finding_words import paged_refusal, refusal_finding_words, row_limit_remedy
from ...application.ledger.import_operation import (
    MAX_LEDGER_IMPORT_FILES,
    MAX_LEDGER_IMPORT_ROWS,
    LedgerImportFileRefusal,
    LedgerImportMixedNumberFormat,
    LedgerImportResultProjection,
    LedgerImportSourceProjection,
    LedgerImportValidationProjection,
)
from ...application.ledger.import_ports import (
    LedgerImportInvalidRowsError,
    LedgerImportOwnAccountRequiredError,
    LedgerImportReaderUnavailableError,
    ProtectedStatementProvider,
)
from ...application.ledger.reading_model_refusal import model_run_refusal_code, reading_model_not_selected
from ...application.operator_actions.models import PreconditionVerdict
from ...core.errors.error_codes import get_registered_error_code
from ...core.i18n.render import tr
from ...core.json_contract import Notice, NoticeSeverity
from ...core.operations import OperationTerminalCondition
from ...domain.transactions.errors import TransactionValidationError
from .common import bad, emit_envelope
from .ledger_interchange_results import LedgerImportPayload, LedgerImportStreamPayload
from .ledger_support import ledger_transaction_validation_no_recovery
from .operation_ledger_import import import_ledger_sources_for_cli, import_ledger_stream_for_cli
from .period_parsing import optional_canonical_period


def _known_import_providers() -> tuple[str, ...]:
    """Return the tuple of recognised provider ids from the canonical enum."""
    return tuple(provider.value for provider in LedgerProviderID)


def _provider_catalogue_text() -> str:
    """Return the comma-joined recognised provider ids for messages."""
    return ", ".join(_known_import_providers())


def _validate_import_provider(provider: str) -> LedgerProviderID:
    """Normalise a provider id and retain a closed-set CLI backstop."""
    normalised = provider.strip().lower()
    if normalised not in _known_import_providers():
        raise bad(
            tr(
                "cli.ledger.errors.unknown_provider",
                provider=provider,
                providers=_provider_catalogue_text(),
            ),
        )
    return LedgerProviderID(normalised)


def _refusal_message(refusal: LedgerImportFileRefusal) -> str:
    """Explain one refused statement, naming the cause where the refusal has one of its own."""
    if refusal.reason_code == "own_account_mismatch":
        return tr("cli.ledger.import.file_refused_account_mismatch", file=refusal.file_name)
    if refusal.reason_code == "format_not_installed":
        return tr("cli.ledger.import.file_refused_format_not_installed", file=refusal.file_name)
    if refusal.reason_code == "statement_account_missing":
        return tr("cli.ledger.import.file_refused_statement_account_missing", file=refusal.file_name)
    if refusal.reason_code == "result_limit":
        return row_limit_remedy(MAX_LEDGER_IMPORT_ROWS)
    if refusal.reason_code == "invalid_rows" and paged_refusal(refusal.row_findings, refusal.statement_problems):
        return tr("cli.ledger.import.file_refused_invalid_lines", file=refusal.file_name)
    if refusal.reason_code == "invalid_rows":
        return tr(
            "cli.ledger.import.file_refused_invalid_rows",
            file=refusal.file_name,
            invalid=refusal.invalid_row_count,
            valid=refusal.valid_row_count,
        )
    verdict = _reader_verdict(refusal)
    if verdict is not None:
        if reading_model_not_selected(model_run_refusal_code(verdict)):
            return tr(
                "cli.ledger.import.file_reading_model_not_chosen",
                file=refusal.file_name,
                next_step_words=_choose_reading_model_words(),
            )
        return tr("cli.ledger.import.file_reader_unavailable", file=refusal.file_name)
    return tr("cli.ledger.import.file_refused", file=refusal.file_name)


def _reader_refusal_context(refusal: LedgerImportFileRefusal) -> dict[str, str]:
    """The refused file and, where the refusal serves one, the step that lets it be read."""
    return {"file": refusal.file_name} | _next_step_context(refusal)


def _next_step_context(refusal: LedgerImportFileRefusal) -> dict[str, str]:
    """The step a refused file serves, worded in this command's language; empty when it serves none.

    The worker words the step in its own language; the one closed kind a
    statement read serves is worded again here so it reads in the same
    language as the refusal around it.
    """
    step = refusal.next_step
    if step is None:
        return {}
    words = _choose_reading_model_words() if step.kind == "choose_reading_model" else step.words
    return {"next_step": step.kind, "next_step_words": words}


def _choose_reading_model_words() -> str:
    """Say where the desktop chooses the model that reads PDF statements; the command line chooses none."""
    return tr("cli.ledger.import.next_step.choose_reading_model")


def _row_findings_words(refusal: LedgerImportFileRefusal) -> list[str]:
    """Every statement problem and named invalid row in words, then how many more invalid rows the refusal counts."""
    return list(
        refusal_finding_words(
            refusal.row_findings,
            refusal.statement_problems,
            counted_invalid_rows=refusal.invalid_row_count,
            mixed_decimal_separator=refusal.mixed_decimal_separator,
        )
    )


def _statement_problem_context(refusal: LedgerImportFileRefusal) -> dict[str, str]:
    """Name the problems that refuse the statement as a whole, as their stable tokens.

    The refusal's words already say each problem in the operator's language; the
    tokens name the same problems so a caller reading the envelope can act on
    which one it was rather than on prose.
    """
    if not refusal.statement_problems:
        return {}
    return {"statement_problems": ", ".join(problem.value for problem in refusal.statement_problems)}


def _own_account_required_refusal(result: LedgerImportResultProjection) -> CliRecordedOperationError:
    """Rebuild the worker's refusal of an import that named no own account, naming each account to choose.

    The worker reads the files but refuses before keeping any row, and holds the registered accounts
    as the refusal's own detail, so the command repeats them rather than telling
    the operator to look at a result the refusal never prints.
    """
    code = get_registered_error_code(LedgerImportOwnAccountRequiredError)
    return CliRecordedOperationError(
        code.code,
        context={
            "accounts": "; ".join(f"{choice.own_account_id} {choice.label}" for choice in result.own_account_choices),
            "account_count": str(len(result.own_account_choices)),
        },
        translated_message="cli.ledger.import.own_account_required",
    )


def _reader_verdict(refusal: LedgerImportFileRefusal) -> PreconditionVerdict | None:
    """Return the reader refusal verdict a file was refused with, or ``None``."""
    snapshot = refusal.precondition_verdict
    return None if snapshot is None else snapshot.to_verdict()


class _ImportReport:
    """The text projection and canonical non-blocking notices."""

    def __init__(self, lines: list[str], notices: list[Notice]) -> None:
        self.lines = lines
        self.notices = notices


def _refused_file_report(refusals: Sequence[LedgerImportFileRefusal]) -> _ImportReport:
    """Render every refused statement using a safe filename and reason code."""
    lines: list[str] = []
    notices: list[Notice] = []
    for refusal in refusals:
        lines.append(f"  refused\t{refusal.file_name}\t{refusal.reason_code}")
        context = {"file": refusal.file_name, "reason_code": refusal.reason_code}
        if refusal.reason_code == "invalid_rows":
            findings = _row_findings_words(refusal)
            lines.extend(f"    {words}" for words in findings)
            context |= {
                "invalid_rows": str(refusal.invalid_row_count),
                "valid_rows": str(refusal.valid_row_count),
                "rows": "; ".join(findings),
            }
        context |= _next_step_context(refusal)
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.import.file_refused",
                message=_refusal_message(refusal),
                context=context,
            ),
        )
    return _ImportReport(lines=lines, notices=notices)


def _unconverted_rows_report(words: Sequence[str], *, count: int) -> _ImportReport:
    """Say which currencies leave rows without a euro value, and why, in the served words."""
    return _ImportReport(
        lines=[f"{tr('cli.ledger.labels.warning')}\t{sentence}" for sentence in words],
        notices=[
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.import.rows_without_rate",
                message=sentence,
                context={"rows_without_rate_count": str(count)},
            )
            for sentence in words
        ],
    )


def _mixed_number_format_report(mixed: Sequence[LedgerImportMixedNumberFormat]) -> _ImportReport:
    """Name each read file whose amounts are written in both number formats, in the served words."""
    return _ImportReport(
        lines=[f"{tr('cli.ledger.labels.warning')}\t{item.file_name}\t{item.words}" for item in mixed],
        notices=[
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.import.mixed_number_format",
                message=item.words,
                context={"file": item.file_name, "decimal_separator": item.decimal_separator.value},
            )
            for item in mixed
        ],
    )


def _import_report(result: LedgerImportResultProjection, *, verbose: bool, verify: bool) -> _ImportReport:
    """Render counted totals and bounded validation facts for one import."""
    lines = [
        f"{tr('cli.ledger.labels.rows')}\t{result.rows}",
        f"{tr('cli.ledger.labels.imported')}\t{result.imported}",
        f"{tr('cli.ledger.labels.skipped')}\t{result.skipped}",
    ]
    notices: list[Notice] = []
    if result.dry_run:
        lines.append(f"{tr('cli.ledger.labels.dry_run')}\t{tr('cli.ledger.labels.yes')}")
        message = tr("cli.ledger.import.dry_run_preview")
        lines.append(f"{tr('cli.ledger.labels.notice')}\t{message}")
        notices.append(
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.import.dry_run_preview",
                message=message,
                context={"dry_run": "true", "would_import": str(result.imported), "would_skip": str(result.skipped)},
            ),
        )
    empty_import = _empty_import_notice(result)
    if empty_import is not None:
        lines.append(empty_import[0])
        notices.append(empty_import[1])
    if result.likely_duplicates > 0:
        message = tr(
            "cli.ledger.import.likely_duplicates.one"
            if result.likely_duplicates == 1
            else "cli.ledger.import.likely_duplicates.other",
            count=result.likely_duplicates,
        )
        lines.append(f"{tr('cli.ledger.labels.warning')}\t{message}")
        notices.append(
            Notice(
                severity=NoticeSeverity.WARNING,
                code="ledger.import.likely_duplicates",
                message=message,
                context={"likely_duplicate_count": str(result.likely_duplicates)},
            ),
        )
    unconverted = _unconverted_rows_report(result.rows_without_rate_words, count=result.rows_without_rate_count)
    lines.extend(unconverted.lines)
    notices.extend(unconverted.notices)
    mixed = _mixed_number_format_report(result.mixed_number_formats)
    lines.extend(mixed.lines)
    notices.extend(mixed.notices)
    if verbose or verify:
        for validation, source in zip(result.validations, result.sources, strict=True):
            lines.extend(_validation_lines(validation, source))
    return _ImportReport(lines=lines, notices=notices)


def ledger_import(
    ctx: typer.Context,
    file: Path,
    provider: LedgerProviderID,
    dry_run: bool = False,
    verify: bool = False,
    verify_source: Path | None = None,
    verbose: bool = False,
    period: str | None = None,
    year: int | None = None,
    account: str | None = None,
) -> None:
    """Import statement files through the exact-profile operation registry."""
    normalised_provider = _validate_import_provider(provider)
    canonical_period = optional_canonical_period(period, year=year)
    completed = import_ledger_sources_for_cli(
        ctx,
        files=(file,),
        provider=normalised_provider,
        dry_run=dry_run,
        verify=verify,
        verify_source=verify_source,
        period=canonical_period,
        own_account_id=account,
    )
    result = completed.projection
    if completed.terminal_condition is OperationTerminalCondition.REFUSED and not result.refused_files:
        # The import named no own account for rows no statement ties to one, while the
        # profile registers some, so no row was kept: the refusal names the accounts.
        raise _own_account_required_refusal(result)
    if not result.validations and result.refused_files:
        refusal = result.refused_files[0]
        verdict = _reader_verdict(refusal)
        if verdict is not None:
            # The one statement named needs a reader that could not be asked.
            # The refusal carries the reader's verdict for the error boundary;
            # a model never chosen is said as such.
            if reading_model_not_selected(model_run_refusal_code(verdict)):
                raise LedgerImportReaderUnavailableError(
                    translated_message="cli.ledger.import.file_reading_model_not_chosen",
                    context=_reader_refusal_context(refusal) | {"next_step_words": _choose_reading_model_words()},
                    precondition_verdict=verdict,
                )
            raise LedgerImportReaderUnavailableError(
                translated_message="cli.ledger.import.file_reader_unavailable",
                context=_reader_refusal_context(refusal),
                precondition_verdict=verdict,
            )
        if refusal.reason_code == "invalid_rows" and not dry_run:
            # A real import refuses the statement while any row is invalid and names every one;
            # a PDF cannot be corrected, so its refusal names the ways to bring the movements in.
            paged = paged_refusal(refusal.row_findings, refusal.statement_problems)
            message = (
                "cli.ledger.import.statement_lines_invalid" if paged else "cli.ledger.import.statement_rows_invalid"
            )
            raise ledger_transaction_validation_no_recovery(
                LedgerImportInvalidRowsError(
                    translated_message=message,
                    context={
                        "file": refusal.file_name,
                        "invalid": refusal.invalid_row_count,
                        "valid": refusal.valid_row_count,
                        "rows": "; ".join(_row_findings_words(refusal)),
                        **_statement_problem_context(refusal),
                    },
                    findings=refusal.row_findings,
                    statement_problems=refusal.statement_problems,
                    valid_row_count=refusal.valid_row_count,
                )
            )
        if refusal.reason_code == "transaction_validation":
            # The one statement named was refused whole, so this import read
            # nothing: the typed refusal it would have raised in process.
            raise ledger_transaction_validation_no_recovery(
                TransactionValidationError(
                    translated_message="cli.ledger.import.statement_refused", context={"file": refusal.file_name}
                )
            )
        if refusal.reason_code != "invalid_rows":
            raise bad(_whole_import_refusal_message(refusal, named=file))
    report = _import_report(result, verbose=verbose, verify=verify)
    refused = _refused_file_report(result.refused_files)
    report.lines.extend(refused.lines)
    report.notices.extend(refused.notices)
    emit_envelope(
        ctx,
        command="ledger.import",
        result=_ledger_import_payload(result),
        lines=report.lines,
        notices=report.notices,
    )


def ledger_import_stream(
    ctx: typer.Context,
    provider: ProtectedStatementProvider = ProtectedStatementProvider.CSV,
    apply: bool = False,
    source_sha256: str | None = None,
    account: str | None = None,
) -> None:
    """Preview a protected statement, or apply the bytes matched by its digest."""
    result = import_ledger_stream_for_cli(
        ctx, apply=apply, source_sha256=source_sha256, own_account_id=account, provider=provider
    )
    lines: list[str] = []
    notices: list[Notice] = []
    if result.refusal is not None:
        reason = result.refusal.reason_code
        if reason == "source_changed":
            message = tr("cli.ledger.import.stream_source_changed")
        elif reason == "transaction_validation":
            message = tr("cli.ledger.import.stream_statement_refused")
        else:
            message = _refusal_message(result.refusal)
        lines.extend((message, *result.refusal.finding_words))
        notices.append(Notice(severity=NoticeSeverity.WARNING, code=f"ledger.import.file.{reason}", message=message))
    else:
        lines.extend(
            (
                tr("cli.ledger.import.stream_digest", sha256=result.source_sha256),
                f"{tr('cli.ledger.labels.rows')}\t{result.rows}",
                f"{tr('cli.ledger.labels.imported')}\t{result.imported}",
                f"{tr('cli.ledger.labels.skipped')}\t{result.skipped}",
            )
        )
        if result.dry_run:
            lines.append(tr("cli.ledger.import.dry_run_preview"))
        unconverted = _unconverted_rows_report(result.rows_without_rate_words, count=result.rows_without_rate_count)
        lines.extend(unconverted.lines)
        notices.extend(unconverted.notices)
        if result.mixed_number_format is not None:
            mixed = _mixed_number_format_report((result.mixed_number_format,))
            lines.extend(mixed.lines)
            notices.extend(mixed.notices)
    emit_envelope(
        ctx,
        command="ledger.import-stream",
        result=LedgerImportStreamPayload.model_validate(result.model_dump(mode="python")),
        lines=lines,
        notices=notices,
    )
    if result.refusal is not None:
        raise typer.Exit(code=1)


def _whole_import_refusal_message(refusal: LedgerImportFileRefusal, *, named: Path) -> str:
    """Explain an import that read nothing; the two plan refusals name what the operator typed."""
    if refusal.reason_code == "empty_directory":
        return tr("cli.ledger.import.empty_directory", path=str(named))
    if refusal.reason_code == "file_limit":
        return tr(
            "cli.ledger.errors.command_input_invalid",
            details=f"ledger import accepts at most {MAX_LEDGER_IMPORT_FILES} files per operation",
        )
    return _refusal_message(refusal)


def _empty_import_notice(result: LedgerImportResultProjection) -> tuple[str, Notice] | None:
    """Return an explanatory line when a parsed import yields zero rows."""
    if result.dry_run or result.imported > 0:
        return None
    if result.skipped > 0:
        message = tr(
            "cli.ledger.import.all_rows_skipped.one"
            if result.skipped == 1
            else "cli.ledger.import.all_rows_skipped.other",
            skipped=result.skipped,
        )
        return (
            f"{tr('cli.ledger.labels.notice')}\t{message}",
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.import.all_rows_skipped",
                message=message,
                context={"imported": "0", "skipped": str(result.skipped)},
            ),
        )
    if result.period is not None and result.rows == 0:
        message = tr("cli.ledger.import.no_rows_in_period")
        return (
            f"{tr('cli.ledger.labels.notice')}\t{message}",
            Notice(
                severity=NoticeSeverity.INFO,
                code="ledger.import.no_rows_in_period",
                message=message,
                context={"imported": "0", "skipped": "0"},
            ),
        )
    message = tr("cli.ledger.import.no_rows_imported")
    return (
        f"{tr('cli.ledger.labels.notice')}\t{message}",
        Notice(
            severity=NoticeSeverity.INFO,
            code="ledger.import.no_rows_imported",
            message=message,
            context={"imported": "0", "skipped": "0"},
        ),
    )


def _validation_lines(
    validation: LedgerImportValidationProjection,
    source_verification: LedgerImportSourceProjection,
) -> list[str]:
    valid_label = tr("cli.ledger.labels.yes") if validation.valid else tr("cli.ledger.labels.no")
    lines = [
        f"{tr('cli.ledger.labels.valid')}\t{valid_label}",
        f"{tr('cli.ledger.labels.dialect')}\t-",
    ]
    if validation.warning_count:
        lines.append(
            f"{tr('cli.ledger.labels.warnings')}\t{validation.warning_count} validation warning(s); details withheld",
        )
    if source_verification.requested:
        source_value = source_verification.sha256 or "-"
        lines.append(f"{tr('cli.ledger.labels.source')}\t{source_value}")
    return lines


def _ledger_import_payload(result: LedgerImportResultProjection) -> LedgerImportPayload:
    """Adapt the allowlisted operation result to the stable CLI envelope."""
    return LedgerImportPayload.model_validate(
        {
            "rows": result.rows,
            "imported": result.imported,
            "skipped": result.skipped,
            "likely_duplicates": result.likely_duplicates,
            "dry_run": result.dry_run,
            "verify": result.verify,
            "period": result.period.to_period() if result.period is not None else None,
            "bucket_id": result.bucket_id,
            "import_batch_id": result.import_batch_id,
            "bucket_event_ids": list(result.bucket_event_ids),
            "imported_transaction_refs": [item.model_dump(mode="json") for item in result.imported_transaction_refs],
            "skipped_transaction_refs": [item.model_dump(mode="json") for item in result.skipped_transaction_refs],
            "likely_duplicate_transaction_refs": [
                item.model_dump(mode="json") for item in result.likely_duplicate_transaction_refs
            ],
            "likely_duplicate_matches": [item.model_dump(mode="json") for item in result.likely_duplicate_matches],
            "validations": [
                {
                    "valid": item.valid,
                    "warnings": (
                        [f"{item.warning_count} validation warning(s); details withheld"] if item.warning_count else []
                    ),
                    "encoding": item.encoding,
                    "dialect": None,
                }
                for item in result.validations
            ],
            "sources": [{"requested": item.requested, "path": None, "sha256": item.sha256} for item in result.sources],
            "diagnostics": [
                {
                    "kind": item.kind,
                    "severity": item.severity,
                    "message": item.message,
                    "source_path": None,
                    "source_locator": None,
                    "affected_transaction_ids": list(item.affected_transaction_ids),
                }
                for item in result.diagnostics
            ],
        },
    )


__all__ = ["ledger_import", "ledger_import_stream"]
