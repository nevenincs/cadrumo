"""Native worker acceptance for invoice import and guided manual intake."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import cast
from zipfile import ZipFile

import pytest
from click.testing import CliRunner, Result
from openpyxl import Workbook

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.tests.cli_envelope import require_error_document, unwrap_cli_result, unwrap_envelope_notices

from ...native_commands.runtime_profile_cli_fixture import NativeCliProfileFixture, native_cli_profile_scope
from ...native_profile_facts import native_general_iva_facts
from .cli_runner import cadrumo_click_command, structured_result_channel
from .profile_cli_support import invoke_native_profile

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows profile workers"),
    pytest.mark.usefixtures("authority_operation"),
]

_PROFILE_FACTS = {
    **native_general_iva_facts(),
    "identity.name": "Native",
    "identity.surnames": "Invoice Intake",
    "activities.description": "design",
    "censo.activity_start_date": "2025-01-01",
    "contact.postcode": "28013",
}
_SUPPLIER_CIF = "B00010157"


def _tax_id_token(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:8]}"


def _import_book(profile: NativeCliProfileFixture, book: Path) -> Result:
    return invoke_native_profile(
        profile, "app", "ledger", "invoice", "import", "--file", str(book), "--kind", "received"
    )


def _list_received(profile: NativeCliProfileFixture) -> Result:
    return invoke_native_profile(profile, "app", "ledger", "invoice", "list", "--kind", "received")


def _assert_partial_import(profile: NativeCliProfileFixture, partial_book: Path, tmp_path: Path) -> object:
    """A book with one refused row creates the valid row and reports the refusal; a repeat skips it."""
    partial = _import_book(profile, partial_book)
    assert partial.exit_code == 0, partial.output
    assert str(tmp_path) not in partial.output
    partial_payload = unwrap_cli_result(partial)
    profile_id = partial_payload["bucket_id"]
    assert partial_payload["rows"] == 2
    assert partial_payload["created"] == 1
    assert partial_payload["skipped_duplicate"] == 0
    assert partial_payload["refused"] == [
        {
            "row_number": 3,
            "field": "invoice_number",
            "reason": "required field is missing or blank",
        }
    ]
    assert len(cast(list[object], partial_payload["created_invoice_ids"])) == 1

    repeated_partial = _import_book(profile, partial_book)
    assert repeated_partial.exit_code == 0, repeated_partial.output
    repeated_partial_payload = unwrap_cli_result(repeated_partial)
    assert repeated_partial_payload["created"] == 0
    assert repeated_partial_payload["skipped_duplicate"] == 1
    assert len(cast(list[object], repeated_partial_payload["refused"])) == 1
    assert not any(
        notice.get("code") == "ledger.invoice.catalogue.import.all_refused"
        for notice in unwrap_envelope_notices(repeated_partial.output)
    )
    return profile_id


def _assert_clean_import_is_idempotent(profile: NativeCliProfileFixture, clean_book: Path, profile_id: object) -> None:
    first_import = _import_book(profile, clean_book)
    assert first_import.exit_code == 0, first_import.output
    first_import_payload = unwrap_cli_result(first_import)
    assert first_import_payload["bucket_id"] == profile_id
    assert first_import_payload["created"] == 1
    assert first_import_payload["created_invoice_ids"]

    repeated_import = _import_book(profile, clean_book)
    assert repeated_import.exit_code == 0, repeated_import.output
    repeated_import_payload = unwrap_cli_result(repeated_import)
    assert repeated_import_payload["bucket_id"] == profile_id
    assert repeated_import_payload["created"] == 0
    assert repeated_import_payload["skipped_duplicate"] == 1
    assert repeated_import_payload["created_invoice_ids"] == []


def _assert_wizard_creates_once(profile: NativeCliProfileFixture, profile_id: object) -> None:
    """The wizard stores a tokenised counterparty and a replay returns the same invoice."""
    wizard_args = (
        "app",
        "ledger",
        "invoice",
        "wizard",
        "--kind",
        "received",
        "--counterparty-nif",
        _SUPPLIER_CIF,
        "--counterparty-name",
        "Manual Supplier SL",
        "--invoice-number",
        "WIZARD-001",
        "--invoice-date",
        "2026-03-13",
        "--operation-date",
        "2026-03-01",
        "--country-code",
        "ES",
        "--taxable-base",
        "125.00",
        "--iva-rate",
        "21",
        "--retention-amount",
        "15.00",
        "--notes",
        "manual intake",
    )
    created = invoke_native_profile(profile, *wizard_args)
    assert created.exit_code == 0, created.output
    created_payload = unwrap_cli_result(created)
    assert created_payload["bucket_id"] == profile_id
    assert created_payload["already_existed"] is False
    assert created_payload["counterparty_tax_id"] == _tax_id_token(_SUPPLIER_CIF)
    assert created_payload["counterparty_tax_id"] != _SUPPLIER_CIF
    assert created_payload["operation_date"] == "2026-03-01"
    assert created_payload["retention_amount"] == "15.00"
    assert created_payload["notes"] == "manual intake"

    repeated_wizard = invoke_native_profile(profile, *wizard_args)
    assert repeated_wizard.exit_code == 0, repeated_wizard.output
    repeated_wizard_payload = unwrap_cli_result(repeated_wizard)
    assert repeated_wizard_payload["bucket_id"] == profile_id
    assert repeated_wizard_payload["already_existed"] is True
    assert repeated_wizard_payload["invoice_id"] == created_payload["invoice_id"]


def _assert_refused_wizard_is_a_noop(profile: NativeCliProfileFixture) -> None:
    before_refusal = _list_received(profile)
    assert before_refusal.exit_code == 0, before_refusal.output
    before_refusal_rows = unwrap_cli_result(before_refusal)["rows"]

    refused_wizard = invoke_native_profile(
        profile,
        "app",
        "ledger",
        "invoice",
        "wizard",
        "--kind",
        "received",
        "--counterparty-nif",
        _SUPPLIER_CIF,
        "--counterparty-name",
        "",
        "--invoice-number",
        "WIZARD-INVALID-001",
        "--invoice-date",
        "2026-03-14",
        "--country-code",
        "ES",
        "--taxable-base",
        "invalid",
        "--iva-rate",
        "21",
        "--invoice-class",
        "UNDECLARED",
        "--series",
        " ",
    )
    assert refused_wizard.exit_code == 1, refused_wizard.output
    refusal = require_error_document(refused_wizard.output)["error"]
    assert refusal["code"] == "ERROR_INVOICE_VALIDATION"
    assert refusal["category"] == "ERROR"
    refusal_context = cast(dict[str, object], refusal["context"])
    assert refusal_context["fields"] == "counterparty_name, taxable_base, invoice_class, series"
    assert refusal_context["field_count"] == "4"
    operation_id = cast(str, refusal_context["operation_id"])
    assert len(operation_id) == 64
    assert refusal_context["terminal_condition"] == "refused"
    assert refusal_context["effect"] == "none"
    assert refusal_context["refusal_code"] == "REFUSED_INVOICE_WIZARD_VALIDATION"

    after_refusal = _list_received(profile)
    assert after_refusal.exit_code == 0, after_refusal.output
    assert unwrap_cli_result(after_refusal)["rows"] == before_refusal_rows


def _assert_listed_invoices(profile: NativeCliProfileFixture, partial_book: Path, profile_id: object) -> None:
    listed = _list_received(profile)
    assert listed.exit_code == 0, listed.output
    list_payload = unwrap_cli_result(listed)
    assert list_payload["bucket_id"] == profile_id
    rows = cast(list[dict[str, object]], list_payload["rows"])
    imported = next(row for row in rows if row["invoice_number"] == "IMPORT-VALID-001")
    assert imported["source_filename"] == partial_book.name
    assert imported["source_sha256"] == hashlib.sha256(partial_book.read_bytes()).hexdigest()
    assert imported["source_row_index"] == 2
    assert any(row["invoice_number"] == "IMPORT-DUP-001" for row in rows)
    assert any(row["invoice_number"] == "WIZARD-001" for row in rows)


def test_native_import_and_wizard_preserve_worker_results_and_noop_effects(tmp_path: Path) -> None:
    """Imports and wizard writes use one registered exact-profile worker end to end."""
    partial_book = tmp_path / "partial.csv"
    partial_book.write_bytes(
        (
            "﻿counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate,"
            "country_code,notes\n"
            f"{_SUPPLIER_CIF},Import Supplier SL,IMPORT-VALID-001,2026-03-10,100.00,21,ES,valid row\n"
            f"{_SUPPLIER_CIF},Import Supplier SL,,2026-03-11,50.00,10,ES,missing number\n"
        ).encode()
    )
    clean_book = tmp_path / "clean.csv"
    clean_book.write_text(
        "counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate,country_code\n"
        f"{_SUPPLIER_CIF},Import Supplier SL,IMPORT-DUP-001,2026-03-12,75.00,10,ES\n",
        encoding="utf-8",
    )

    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label="native-invoice-intake", facts=_PROFILE_FACTS)

        profile_id = _assert_partial_import(profile, partial_book, tmp_path)
        _assert_clean_import_is_idempotent(profile, clean_book, profile_id)
        _assert_wizard_creates_once(profile, profile_id)
        _assert_refused_wizard_is_a_noop(profile)
        _assert_listed_invoices(profile, partial_book, profile_id)


def _synthetic_stream_book(issued_on: date) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "invoice_date", "taxable_base", "country_code"]
    )
    sheet.append([_SUPPLIER_CIF, "Synthetic supplier", "SYNTHETIC-PRIVATE-STREAM-INVOICE", issued_on, 123.45, "ES"])
    with BytesIO() as data:
        workbook.save(data)
        # Cross the small-secret ceiling while retaining one invoice row.
        with ZipFile(data, "a") as archive:
            archive.writestr("synthetic/padding", bytes(65536))
        return data.getvalue()


def _pipe_workbook(profile: NativeCliProfileFixture, raw: bytes, *options: str) -> Result:
    assert profile.label is not None
    close_active_bucket_session()
    credentials, credential_writer = os.pipe()
    reader, writer = os.pipe()

    def write_workbook() -> None:
        with os.fdopen(writer, "wb") as destination, suppress(BrokenPipeError):
            destination.write(raw)
            destination.flush()

    try:
        with os.fdopen(credential_writer, "wb") as destination:
            destination.write(json.dumps({"profile_passphrase": profile.passphrase}).encode("utf-8"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with os.fdopen(reader, "rb") as source:
                written = pool.submit(write_workbook)
                args = (
                    "--language",
                    "en",
                    "--format",
                    "json",
                    "--profile",
                    profile.label,
                    "--profile-secrets-fd",
                    str(credentials),
                    "app",
                    "ledger",
                    "invoice",
                    "import-stream",
                    "--kind",
                    "received",
                    *options,
                )
                result = structured_result_channel(
                    CliRunner().invoke(cadrumo_click_command(), args, input=source), args
                )
            written.result(timeout=5)
        return result
    finally:
        with suppress(OSError):
            os.close(credentials)


def test_native_protected_invoice_workbook_previews_then_applies_exact_bytes(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    issued_on = date(authority_operation.supported_filing_years().horizon, 3, 10)
    raw = _synthetic_stream_book(issued_on)
    digest = hashlib.sha256(raw).hexdigest()
    assert len(raw) > 65536
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label="native-protected-workbook", facts=_PROFILE_FACTS)
        before = _list_received(profile)
        assert before.exit_code == 0, before.output

        preview = _pipe_workbook(profile, raw)
        assert preview.exit_code == 0, preview.output
        preview_payload = unwrap_cli_result(preview)
        assert preview_payload["preview"] is True and preview_payload["row_count"] == 1
        assert preview_payload["source_sha256"] == digest and preview_payload["created"] == 0
        assert "SYNTHETIC-PRIVATE" not in preview.output
        assert unwrap_cli_result(_list_received(profile))["rows"] == unwrap_cli_result(before)["rows"]

        changed = _pipe_workbook(profile, raw + b"changed", "--apply", "--source-sha256", digest)
        assert changed.exit_code != 0, changed.output
        assert "SYNTHETIC-PRIVATE" not in changed.output
        assert unwrap_cli_result(_list_received(profile))["rows"] == unwrap_cli_result(before)["rows"]

        apply = _pipe_workbook(profile, raw, "--apply", "--source-sha256", digest)
        assert apply.exit_code == 0, apply.output
        applied = unwrap_cli_result(apply)
        assert applied["preview"] is False and applied["created"] == 1 and applied["source_sha256"] == digest
        assert applied["profile_id"] == preview_payload["profile_id"]
        assert "SYNTHETIC-PRIVATE" not in apply.output

        repeated = _pipe_workbook(profile, raw, "--apply", "--source-sha256", digest)
        assert repeated.exit_code == 0, repeated.output
        assert unwrap_cli_result(repeated)["skipped_duplicate"] == 1
        assert not tuple(profile.storage_root.rglob("*.xlsx"))

        path_input = tmp_path / "same-book.xlsx"
        path_input.write_bytes(raw)
        ordinary = _import_book(profile, path_input)
        assert ordinary.exit_code == 0, ordinary.output
        assert unwrap_cli_result(ordinary)["skipped_duplicate"] == 1
