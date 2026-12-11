"""A native exact-profile worker commits encrypted invoice evidence once per key."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.master_key.active_session import (
    close_active_bucket_session,
    current_active_bucket_session,
)
from cadrumo.application.user_profile.login_session import authenticate_profile_for_invocation, resolve_login_target
from cadrumo.core.redaction.rules import redact_structured_for_cli_output
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.tests.cli_envelope import unwrap_cli_result
from cadrumo.tests.handed_pipe import handed_pipe_descriptor
from cadrumo.tests.pdf_fixtures import multi_page_text_pdf_bytes, text_pdf_bytes
from cadrumo_runtime.host.tests.native_commands.runtime_profile_cli_fixture import (
    RuntimeFailureObservation,
    native_cli_profile_scope,
)

from ...native_profile_facts import native_general_iva_facts
from .cli_runner import cadrumo_click_command, structured_result_channel
from .profile_cli_support import invoke_native_profile

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.usefixtures("authority_operation"),
]

_PROFILE_FACTS = native_general_iva_facts()


@pytest.mark.parametrize("streamed", [False, True])
def test_native_exact_profile_evidence_add_replay_and_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority_operation: PinnedAuthorityOperation,
    streamed: bool,
) -> None:
    """Retain caller-relative bytes through native add, keyed replay and read."""
    caller = tmp_path / "caller"
    (caller / "invoices").mkdir(parents=True)
    source_path = "native-invoice.pdf" if streamed else "invoices/native-invoice.pdf"
    invoice = caller / source_path
    if streamed:
        invoice_bytes = multi_page_text_pdf_bytes(*(("Factura native-invoice",) for _ in range(160)))
        assert len(invoice_bytes) > 65536
    else:
        invoice_bytes = text_pdf_bytes(("Factura native-invoice",))
        invoice.write_bytes(invoice_bytes)
    expected_digest = sha256(invoice_bytes).hexdigest()
    monkeypatch.chdir(caller)
    with native_cli_profile_scope(tmp_path) as profile:
        assert caller != profile.storage_root
        assert not (profile.storage_root / source_path).exists()
        failures: list[RuntimeFailureObservation] = []
        profile.failure_observer = failures.append
        profile.register(label="native-ledger-evidence-add", facts=_PROFILE_FACTS)
        label = profile.label
        assert label is not None
        bucket_id = resolve_login_target(label).bucket_id
        expected_cli_bucket_id = redact_structured_for_cli_output({"bucket_id": bucket_id}, reveal_identifiers=False)[
            "bucket_id"
        ]
        source_args = ("add-stream", "--file-name", source_path) if streamed else ("add", source_path)
        command = (
            "app",
            "ledger",
            "evidence",
            *source_args,
            "--supplier",
            "Synthetic Supplier",
            "--idempotency-key",
            "native-evidence-add-once",
        )

        def invoke_add() -> Result:
            if not streamed:
                return invoke_native_profile(profile, *command)
            close_active_bucket_session()
            # The gate compares the two channels by descriptor, so the document travels on a pipe too: the
            # runner's in-memory stdin has none. It exceeds one pipe buffer, so it is written while being read.
            input_reader, input_writer = os.pipe()

            def write_invoice() -> None:
                with suppress(BrokenPipeError), os.fdopen(input_writer, "wb") as stream:
                    stream.write(invoice_bytes)

            credential = json.dumps({"profile_passphrase": profile.passphrase}).encode("utf-8")
            with (
                handed_pipe_descriptor(credential) as reader,
                ThreadPoolExecutor(max_workers=1) as pool,
                os.fdopen(input_reader, "rb") as source,
            ):
                written = pool.submit(write_invoice)
                args = ("--language", "en", "--format", "json", "--profile", label, "--profile-secrets-fd", str(reader))
                arguments = (*args, *command)
                result = structured_result_channel(
                    CliRunner().invoke(cadrumo_click_command(), arguments, input=source), arguments
                )
                source.close()
                written.result(timeout=5)
            return result

        first = invoke_add()
        assert first.exit_code == 0, (first.output, failures)
        created = unwrap_cli_result(first)
        evidence_id = created["evidence_id"]
        assert isinstance(evidence_id, str) and len(evidence_id) == 16
        assert created["source_path"] == source_path
        assert created["source_sha256"] == created["attachment_id"] == expected_digest
        assert len(created["bucket_event_ids"]) == 1

        replay = invoke_add()
        assert replay.exit_code == 0, (replay.output, failures)
        repeated = unwrap_cli_result(replay)
        assert repeated["evidence_id"] == evidence_id
        assert repeated["source_path"] == source_path
        assert repeated["source_sha256"] == repeated["attachment_id"] == expected_digest
        assert repeated["bucket_event_ids"] == []

        if not streamed:
            invoice.unlink()
        assert not invoice.exists()
        viewed = invoke_native_profile(profile, "app", "ledger", "evidence", "view", evidence_id)
        assert viewed.exit_code == 0, (viewed.output, failures)
        readback = unwrap_cli_result(viewed)
        assert readback["bucket_id"] == expected_cli_bucket_id
        assert readback["evidence_id"] == evidence_id
        assert readback["supplier"] == "Synthetic Supplier"
        assert readback["source_path"] == source_path
        assert readback["source_sha256"] == readback["attachment_id"] == expected_digest

        # The input is gone and every CLI call has retired its worker session.
        # Reauthenticate independently to read the encrypted retained bytes.
        close_active_bucket_session()
        try:
            login = authenticate_profile_for_invocation(
                name=label,
                passphrase_callback=lambda: profile.passphrase,
                profile_decode_context=authority_operation.profile_decode_context(),
            )
            session = current_active_bucket_session()
            assert login.bucket_id == bucket_id
            assert session is not None and session.bucket_id == bucket_id
            store = AttachmentStore(bucket_id=bucket_id)
            assert store.load_manifest(expected_digest).bucket_id == bucket_id
            assert store.read_bytes(expected_digest) == invoice_bytes
        finally:
            close_active_bucket_session()
