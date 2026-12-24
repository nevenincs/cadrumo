"""Protected statement intake through the native CLI and its profile worker."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from cadrumo.adapters.persistence.storage.master_key.active_session import close_active_bucket_session
from cadrumo.core.hashing import sha256_hex
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.tests.cli_envelope import unwrap_cli_result
from cadrumo.tests.handed_pipe import handed_pipe_descriptor
from cadrumo.tests.pdf_fixtures import text_pdf_bytes
from cadrumo_client.contracts.model_runs import (
    ModelRunBody,
    ModelRunHeader,
    ModelRunLane,
    ModelRunOutput,
    ModelRunTaskKind,
)

from ...native_commands.runtime_profile_cli_fixture import NativeCliProfileFixture, native_cli_profile_scope
from ...native_profile_facts import native_general_iva_facts
from .cli_runner import cadrumo_click_command, structured_result_channel
from .profile_cli_support import invoke_native_profile

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
]

_PRIVATE_DESCRIPTION = "SYNTHETIC-PRIVATE-STATEMENT"
_STATEMENT_IBAN = "ES9121000418450200051332"
_OTHER_IBAN = "ES7921000813610123456789"


def _pipe_input(profile: NativeCliProfileFixture, raw: bytes, *command: str) -> Result:
    """Keep the profile credential and leaf input on separate binary channels."""
    assert profile.label is not None
    close_active_bucket_session()
    input_reader, input_writer = os.pipe()

    def write_input() -> None:
        with suppress(BrokenPipeError), os.fdopen(input_writer, "wb") as stream:
            stream.write(raw)
            stream.flush()

    credential = json.dumps({"profile_passphrase": profile.passphrase}).encode()
    with handed_pipe_descriptor(credential) as credential_reader:
        with ThreadPoolExecutor(max_workers=1) as pool, os.fdopen(input_reader, "rb") as source:
            written = pool.submit(write_input)
            args = (
                "--language",
                "en",
                "--format",
                "json",
                "--profile",
                profile.label,
                "--profile-secrets-fd",
                str(credential_reader),
                *command,
            )
            result = structured_result_channel(CliRunner().invoke(cadrumo_click_command(), args, input=source), args)
            source.close()
            written.result(timeout=5)
        assert profile.passphrase not in result.output
        return result


def _statement(profile: NativeCliProfileFixture, raw: bytes, *options: str) -> Result:
    result = _pipe_input(profile, raw, "app", "ledger", "import-stream", *options)
    for channel in (result.stdout, result.stderr):
        assert _PRIVATE_DESCRIPTION not in channel
        assert _STATEMENT_IBAN not in channel
    return result


def _registered_account(profile: NativeCliProfileFixture, iban: str, label: str) -> str:
    result = _pipe_input(
        profile,
        json.dumps({"iban": iban}).encode(),
        "app",
        "ledger",
        "account",
        "add",
        label,
        "--holding",
        "titular",
        "--currency",
        "EUR",
        "--secrets-stdin",
    )
    assert result.exit_code == 0, result.output
    return str(unwrap_cli_result(result)["own_account_id"])


def _ledger_row_count(profile: NativeCliProfileFixture) -> int:
    result = invoke_native_profile(profile, "app", "ledger", "list")
    assert result.exit_code == 0, result.output
    rows = unwrap_cli_result(result)["items"]
    assert isinstance(rows, list)
    return len(rows)


def test_native_protected_statement_pins_bytes_checks_account_and_totals_and_imports_once(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    """Pin one in-memory CSV from native preview through apply, then dedupe a named copy."""
    booked = date(authority_operation.supported_filing_years().horizon, 3, 19).isoformat()
    raw = (
        f"IBAN;{_STATEMENT_IBAN};;\nFecha;Concepto;Importe;Moneda\n"
        f"{booked};{_PRIVATE_DESCRIPTION};123,45;EUR\nTOTAL;;123,45;EUR\n"
    ).encode() + b"\n" * 65536
    digest = sha256_hex(raw)
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label="native-protected-statement", facts=native_general_iva_facts())
        correct_account = _registered_account(profile, _STATEMENT_IBAN, "Synthetic matching account")
        wrong_account = _registered_account(profile, _OTHER_IBAN, "Synthetic different account")
        assert _ledger_row_count(profile) == 0

        shared_stdin = invoke_native_profile(profile, "app", "ledger", "import-stream")
        assert shared_stdin.exit_code != 0
        assert "stdin" in shared_stdin.output.lower() or "standard input" in shared_stdin.output.lower()

        preview = _statement(profile, raw, "--account", correct_account)
        assert preview.exit_code == 0, preview.output
        result = unwrap_cli_result(preview)
        assert result["dry_run"] is True and result["source_sha256"] == digest
        assert (result["rows"], result["imported"], result["skipped"]) == (1, 1, 0)
        assert _ledger_row_count(profile) == 0

        for content, expected, account, reason in (
            (raw + b"\n", digest, correct_account, "source_changed"),
            (raw, digest, wrong_account, "own_account_mismatch"),
            (raw.replace(b"TOTAL;;123,45", b"TOTAL;;800,00"), None, correct_account, "transaction_validation"),
            (b"secret-col-a,secret-col-b\nsecret-cell,secret-data\n", None, correct_account, "invalid_rows"),
        ):
            request_digest = expected if expected is not None else sha256_hex(content)
            refused = _statement(profile, content, "--apply", "--source-sha256", request_digest, "--account", account)
            assert refused.exit_code == 1, refused.output
            refusal = unwrap_cli_result(refused)
            assert refusal["refusal"]["reason_code"] == reason
            assert refusal["imported"] == 0 and "secret-cell" not in refused.output
            unrecognised = ["columns_unrecognised"] if reason == "invalid_rows" else []
            assert refusal["refusal"]["statement_problems"] == unrecognised

        missing_digest = _statement(profile, raw, "--apply")
        assert missing_digest.exit_code != 0
        assert _ledger_row_count(profile) == 0

        apply = ("--apply", "--source-sha256", digest, "--account", correct_account)
        committed = _statement(profile, raw, *apply)
        assert committed.exit_code == 0, committed.output
        committed_result = unwrap_cli_result(committed)
        assert committed_result["profile_id"] == result["profile_id"]
        assert committed_result["source_sha256"] == digest
        assert (committed_result["dry_run"], committed_result["imported"]) == (False, 1)

        replay = _statement(profile, raw, *apply)
        assert replay.exit_code == 0, replay.output
        assert unwrap_cli_result(replay)["skipped"] == 1
        assert not tuple(profile.storage_root.rglob("*.csv"))
        named = tmp_path / "synthetic-statement.csv"
        named.write_bytes(raw)
        ordinary = invoke_native_profile(profile, "app", "ledger", "import", "--file", str(named), "--provider", "csv")
        assert ordinary.exit_code == 0, ordinary.output
        assert unwrap_cli_result(ordinary)["skipped"] == 1
        assert _ledger_row_count(profile) == 1


@dataclass
class _PdfModel:
    """Local synthetic proposals and a lane whose off-host declaration can be tested."""

    reply: str
    reads_off_host: bool = True
    lookups: int = 0
    runs: int = 0

    def lookup(self, role: str, *, task_kind: ModelRunTaskKind | None = None) -> ModelRunLane:
        self.lookups += 1
        return ModelRunLane(
            provider_id="synthetic_statement_reader",
            transport="api",
            model="synthetic-statements",
            reads_off_host=self.reads_off_host,
        )

    def run(self, header: ModelRunHeader, body: ModelRunBody) -> ModelRunOutput:
        self.runs += 1
        return ModelRunOutput(
            text=self.reply,
            provider_id="synthetic_statement_reader",
            transport="api",
            model="synthetic-statements",
            agent_version="0.0.0-test",
        )


def _booked(authority_operation: PinnedAuthorityOperation) -> str:
    return date(authority_operation.supported_filing_years().horizon, 3, 19).strftime("%d.%m.%Y")


def _pdf_statement(booked: str, closing_balance: str) -> tuple[bytes, str]:
    content = text_pdf_bytes(
        (
            "Opening balance 1000,00 EUR",
            f"{_PRIVATE_DESCRIPTION} {booked} +123,45 EUR",
            f"Closing balance {closing_balance} EUR",
        )
    )
    reply = json.dumps(
        {
            "opening_balance": "1000,00 EUR",
            "closing_balance": f"{closing_balance} EUR",
            "currency": "EUR",
            "movements": [
                {
                    "booked_date": booked,
                    "description": _PRIVATE_DESCRIPTION,
                    "amount": "+123,45 EUR",
                    "direction": "in",
                }
            ],
        }
    )
    return content, reply


def test_native_protected_pdf_stays_on_this_computer_where_the_installation_bars_off_host_reading(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CADRUMO_EVIDENCE_OFF_HOST_BARRED", "true")
    raw, reply = _pdf_statement(_booked(authority_operation), "1123,45")
    agent = _PdfModel(reply=reply)
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label="native-barred-pdf-statement", facts=native_general_iva_facts(), model_runs=agent)

        off_host = _statement(profile, raw, "--provider", "pdf")

        assert off_host.exit_code == 1, off_host.output
        assert unwrap_cli_result(off_host)["refusal"]["reason_code"] == "reader_unavailable", off_host.output
        assert agent.lookups > 0 and agent.runs == 0
        assert _ledger_row_count(profile) == 0


def test_native_protected_pdf_is_read_by_the_chosen_model_and_grounded_locally_for_apply(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation
) -> None:
    raw, reply = _pdf_statement(_booked(authority_operation), "1123,45")
    digest = sha256_hex(raw)
    agent = _PdfModel(reply=reply)
    provider = ("--provider", "pdf")
    with native_cli_profile_scope(tmp_path) as profile:
        profile.register(label="native-protected-pdf-statement", facts=native_general_iva_facts(), model_runs=agent)

        malformed = _statement(profile, b"%PDF-1.6\nsynthetic malformed file", *provider)
        assert malformed.exit_code == 1, malformed.output
        assert unwrap_cli_result(malformed)["refusal"]["reason_code"] == "transaction_validation"
        assert (agent.lookups, agent.runs) == (0, 0)

        preview = _statement(profile, raw, *provider)
        assert preview.exit_code == 0, preview.output
        result = unwrap_cli_result(preview)
        assert result["dry_run"] is True and result["source_sha256"] == digest and result["rows"] == 1
        assert _ledger_row_count(profile) == 0

        apply = (*provider, "--apply", "--source-sha256", digest)
        before_mismatch = agent.runs
        changed = _statement(profile, raw + b"\n% synthetic change", *apply)
        assert changed.exit_code == 1, changed.output
        assert unwrap_cli_result(changed)["refusal"]["reason_code"] == "source_changed"
        assert agent.runs == before_mismatch

        contradictory, agent.reply = _pdf_statement(_booked(authority_operation), "999,00")
        refused = _statement(profile, contradictory, *provider, "--apply", "--source-sha256", sha256_hex(contradictory))
        assert refused.exit_code == 1, refused.output
        assert unwrap_cli_result(refused)["refusal"]["statement_problems"] == ["balances_contradicted"]
        assert _ledger_row_count(profile) == 0

        agent.reply = reply
        applied = _statement(profile, raw, *apply)
        assert applied.exit_code == 0, applied.output
        assert unwrap_cli_result(applied)["imported"] == 1
        replay = _statement(profile, raw, *apply)
        assert replay.exit_code == 0, replay.output
        assert unwrap_cli_result(replay)["skipped"] == 1
        assert _ledger_row_count(profile) == 1
        assert not tuple(profile.storage_root.rglob("*.pdf"))
