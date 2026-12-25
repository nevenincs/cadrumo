"""The import command names why a statement was refused, not only that it was.

A statement in a format whose reader this installation lacks, and one that
names no account to register, each read in their own words; any other refusal
keeps the generic wording.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

import pytest

from ....application.ledger.import_operation import (
    LedgerImportFileRefusal,
    LedgerImportMixedNumberFormat,
    LedgerImportResultProjection,
)
from ....core.decimal.grammar import DecimalSeparator
from ....core.i18n.render import tr
from .. import ledger_import_commands

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_FILE = "statement.ofx"


@pytest.mark.parametrize(
    ("reason_code", "key"),
    [
        ("format_not_installed", "cli.ledger.import.file_refused_format_not_installed"),
        ("statement_account_missing", "cli.ledger.import.file_refused_statement_account_missing"),
        ("own_account_mismatch", "cli.ledger.import.file_refused_account_mismatch"),
        ("transaction_validation", "cli.ledger.import.file_refused"),
    ],
)
def test_a_refused_statement_is_worded_by_its_cause(
    reason_code: Literal[
        "format_not_installed", "statement_account_missing", "own_account_mismatch", "transaction_validation"
    ],
    key: str,
) -> None:
    refusal = LedgerImportFileRefusal(file_name=_FILE, reason_code=reason_code)

    worded = ledger_import_commands._refusal_message(refusal)

    assert worded == tr(key, file=_FILE)
    assert _FILE in worded


def test_an_import_warns_of_each_currency_and_cause_that_leaves_rows_without_a_euro_value() -> None:
    profile = "3a1f0b2c-4d5e-4f60-8a71-92b3c4d5e6f7"
    result = LedgerImportResultProjection(
        profile_id=UUID(profile),
        rows=5,
        imported=5,
        skipped=0,
        likely_duplicates=0,
        dry_run=True,
        verify=False,
        bucket_id=profile,
        rows_without_rate_count=3,
        rows_without_rate_words=("two in one currency", "one in another"),
    )

    report = ledger_import_commands._import_report(result, verbose=False, verify=False)

    warnings = [notice for notice in report.notices if notice.code == "ledger.import.rows_without_rate"]
    assert [notice.message for notice in warnings] == ["two in one currency", "one in another"]
    assert {(notice.context or {})["rows_without_rate_count"] for notice in warnings} == {"3"}
    assert all(any(notice.message in line for line in report.lines) for notice in warnings)


def test_an_import_warns_of_a_file_in_both_number_formats_in_the_served_words() -> None:
    profile = "3a1f0b2c-4d5e-4f60-8a71-92b3c4d5e6f7"
    mixed = LedgerImportMixedNumberFormat(
        file_index=0, file_name=_FILE, decimal_separator=DecimalSeparator.COMMA, words="read with a decimal comma"
    )
    result = LedgerImportResultProjection(
        profile_id=UUID(profile),
        rows=2,
        imported=2,
        skipped=0,
        likely_duplicates=0,
        dry_run=True,
        verify=False,
        bucket_id=profile,
        mixed_number_formats=(mixed,),
    )

    report = ledger_import_commands._import_report(result, verbose=False, verify=False)

    (warning,) = [notice for notice in report.notices if notice.code == "ledger.import.mixed_number_format"]
    assert warning.message == mixed.words
    assert warning.context == {"file": _FILE, "decimal_separator": ","}
    assert any(_FILE in line and mixed.words in line for line in report.lines)
