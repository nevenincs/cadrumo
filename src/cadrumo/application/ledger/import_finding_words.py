"""The words that name why a statement was refused: each invalid row or line, and each statement problem.

One wording serves every surface. The import operation serves these words on
a refused file in the worker's language, so a window shows them as served; the
command line words the same typed findings in its own language. No value from
the statement is quoted: a row is named by its position, a PDF line by its page
and line.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from ...core.decimal.grammar import DecimalSeparator, DecimalSeparatorValue
from ...core.i18n.render import tr
from .import_ports import (
    TABLE_STATEMENT_PROBLEMS,
    LedgerImportRowField,
    LedgerImportRowFinding,
    LedgerImportRowProblem,
    LedgerImportStatementProblem,
    invalid_row_count,
)
from .models import LedgerImportRateProblem, LedgerImportRowWithoutRate

_ROW_PROBLEM_KEYS: dict[LedgerImportRowProblem, str] = {
    LedgerImportRowProblem.MISSING: "transactions.import.row_finding.missing",
    LedgerImportRowProblem.UNREADABLE: "transactions.import.row_finding.unreadable",
    LedgerImportRowProblem.ZERO_AMOUNT: "transactions.import.row_finding.zero_amount",
    LedgerImportRowProblem.UNCONFIRMED: "transactions.import.row_finding.unconfirmed",
}

_FIELD_KEYS: dict[LedgerImportRowField, str] = {
    LedgerImportRowField.BOOKED_DATE: "transactions.import.row_field.booked_date",
    LedgerImportRowField.VALUE_DATE: "transactions.import.row_field.value_date",
    LedgerImportRowField.OPERATION_DATE: "transactions.import.row_field.operation_date",
    LedgerImportRowField.AMOUNT: "transactions.import.row_field.amount",
    LedgerImportRowField.DIRECTION: "transactions.import.row_field.direction",
    LedgerImportRowField.CURRENCY: "transactions.import.row_field.currency",
    LedgerImportRowField.DESCRIPTION: "transactions.import.row_field.description",
}

_STATEMENT_PROBLEM_KEYS: dict[LedgerImportStatementProblem, str] = {
    LedgerImportStatementProblem.DATE_ORDER_CONFLICT: "transactions.import.statement_problem.date_order_conflict",
    LedgerImportStatementProblem.BALANCES_CONTRADICTED: "transactions.import.statement_problem.balances_contradicted",
    LedgerImportStatementProblem.NO_MOVEMENT: "transactions.import.statement_problem.no_movement",
    LedgerImportStatementProblem.PAGES_UNREAD: "transactions.import.statement_problem.pages_unread",
    LedgerImportStatementProblem.COLUMNS_UNRECOGNISED: "transactions.import.statement_problem.columns_unrecognised",
    LedgerImportStatementProblem.NO_DATA_ROWS: "transactions.import.statement_problem.no_data_rows",
    LedgerImportStatementProblem.TABLE_UNREADABLE: "transactions.import.statement_problem.table_unreadable",
}


def row_finding_words(finding: LedgerImportRowFinding, *, locale: str | None = None) -> str:
    """Say which row or printed line is not a movement, which field, and why."""
    where = _row_location_words(finding, locale=locale)
    if finding.problem is LedgerImportRowProblem.UNACCOUNTED:
        return _tr("transactions.import.row_finding.unaccounted", locale, where=where)
    if finding.field is None:
        return _tr("transactions.import.row_finding.invalid", locale, where=where)
    field = _tr(_FIELD_KEYS[finding.field], locale)
    if finding.problem is LedgerImportRowProblem.INVALID:
        return _tr("transactions.import.row_finding.invalid_field", locale, where=where, field=field)
    return _tr(_ROW_PROBLEM_KEYS[finding.problem], locale, where=where, field=field)


def statement_problem_words(problem: LedgerImportStatementProblem, *, locale: str | None = None) -> str:
    """Say what refuses the statement as a whole."""
    return _tr(_STATEMENT_PROBLEM_KEYS[problem], locale)


def refusal_finding_words(
    findings: Sequence[LedgerImportRowFinding],
    statement_problems: Sequence[LedgerImportStatementProblem],
    *,
    counted_invalid_rows: int,
    mixed_decimal_separator: DecimalSeparatorValue | None = None,
    locale: str | None = None,
) -> tuple[str, ...]:
    """Every statement problem, a mix of number formats, every named row, then how many more are invalid."""
    words = [statement_problem_words(problem, locale=locale) for problem in statement_problems]
    if mixed_decimal_separator is not None:
        words.append(mixed_number_format_words(mixed_decimal_separator, locale=locale))
    words.extend(row_finding_words(finding, locale=locale) for finding in findings)
    more = counted_invalid_rows - invalid_row_count(tuple(findings))
    if more > 0:
        words.append(_tr("transactions.import.row_finding.more", locale, count=more))
    return tuple(words)


def paged_refusal(
    findings: Sequence[LedgerImportRowFinding], statement_problems: Sequence[LedgerImportStatementProblem] = ()
) -> bool:
    """Whether the refusal concerns a paged statement, which cannot be corrected and imported again.

    A table refused as a whole is corrected in the file, as a table's rows are.
    """
    return any(problem not in TABLE_STATEMENT_PROBLEMS for problem in statement_problems) or any(
        finding.page is not None for finding in findings
    )


def paged_refusal_remedy(
    findings: Sequence[LedgerImportRowFinding],
    statement_problems: Sequence[LedgerImportStatementProblem],
    *,
    locale: str | None = None,
) -> str | None:
    """How to bring a refused paged statement's movements in, or ``None`` for a table the person can correct."""
    if not paged_refusal(findings, statement_problems):
        return None
    return _tr("transactions.import.paged_refusal_remedy", locale)


def row_limit_remedy(limit: int, *, locale: str | None = None) -> str:
    """How to bring in a file refused for taking an import past ``limit`` rows: in parts of at most ``limit``."""
    return _tr("transactions.import.row_limit_remedy", locale, limit=limit)


_RATE_PROBLEM_KEYS: dict[LedgerImportRateProblem, str] = {
    LedgerImportRateProblem.NO_PUBLISHED_RATE: "transactions.import.rate_finding.no_published_rate",
    LedgerImportRateProblem.UNSUPPORTED_CURRENCY: "transactions.import.rate_finding.unsupported_currency",
    LedgerImportRateProblem.PROVIDER_UNREACHABLE: "transactions.import.rate_finding.provider_unreachable",
}


def rows_without_rate_words(
    rows: Iterable[LedgerImportRowWithoutRate], *, locale: str | None = None
) -> tuple[str, ...]:
    """One sentence per currency and cause, counting the rows it leaves without a euro value."""
    counted = Counter((row.currency, row.problem) for row in rows)
    return tuple(
        _tr(_RATE_PROBLEM_KEYS[problem], locale, currency=currency, count=count)
        for (currency, problem), count in counted.items()
    )


_MIXED_NUMBER_FORMAT_KEYS: dict[DecimalSeparatorValue, str] = {
    DecimalSeparator.COMMA: "transactions.import.mixed_number_format.comma",
    DecimalSeparator.PERIOD: "transactions.import.mixed_number_format.point",
}


def mixed_number_format_words(separator: DecimalSeparatorValue, *, locale: str | None = None) -> str:
    """Say that a statement writes its amounts in both number formats, and the one they were read in."""
    return _tr(_MIXED_NUMBER_FORMAT_KEYS[separator], locale)


def _row_location_words(finding: LedgerImportRowFinding, *, locale: str | None) -> str:
    if finding.page is None:
        return _tr("transactions.import.row_location.row", locale, row=finding.row)
    return _tr("transactions.import.row_location.page_line", locale, page=finding.page, line=finding.row)


def _tr(key: str, locale: str | None, **context: object) -> str:
    if locale is None:
        return tr(key, **context)
    return tr(key, locale=locale, **context)


__all__ = [
    "mixed_number_format_words",
    "paged_refusal",
    "paged_refusal_remedy",
    "refusal_finding_words",
    "row_finding_words",
    "row_limit_remedy",
    "rows_without_rate_words",
    "statement_problem_words",
]
