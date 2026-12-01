"""The file-verification act, served by the real runtime, gives the command line's verdict.

The transport, the connection service, the installation door and the handler
are the real ones. Each case builds the file with the application's own
renderer and signer, then asks the same question of the command in this
process and of the act on the running runtime, and compares what comes back.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import uuid4

import pikepdf
import pytest

from cadrumo.adapters.outbound.calculation_summary_pdf.tests.summary_report_support import (
    render_summary,
    synthetic_keypair,
    synthetic_report,
)
from cadrumo.application.modelo.calculation_summary_pdf_ports import (
    SIGNATURE_ATTACHMENT_NAME,
    CalculationSummaryPdfUnreadableError,
)
from cadrumo.core.config import override_settings
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.external_constants import OutputLanguage
from cadrumo.core.operations import OperationFrontendProjection
from cadrumo.core.output_rendering import jsonable_output_payload
from cadrumo.core.redaction.rules import redact_structured_for_cli_output
from cadrumo.tests.env_scope import derived_storage_settings
from cadrumo_client.contracts.contracts import ClientHello as RuntimeClientHello
from cadrumo_client.contracts.installation_requests import (
    InstallationCompleted as RuntimeInstallationCompleted,
)
from cadrumo_client.contracts.installation_requests import (
    InstallationRefused as RuntimeInstallationRefused,
)
from cadrumo_client.contracts.installation_requests import (
    ReportVerifyDocumentReply as RuntimeReportVerifyDocumentReply,
)
from cadrumo_client.contracts.installation_requests import (
    ReportVerifyDocumentRequest as RuntimeReportVerifyDocumentRequest,
)
from cadrumo_client.transport.framing import VerifiedConnection as VerifiedRuntimeConnection
from cadrumo_client.transport.installation_client import InstallationClient as RuntimeInstallationClient
from cadrumo_client.transport.windows import WindowsEndpoint as WindowsRuntimeEndpoint
from cadrumo_runtime.adapters.tests.profile_worker_support import owner_id
from cadrumo_runtime.host.installation_artefacts import register_artefact_acts
from cadrumo_runtime.host.tests.frontend.cli.cli_runner import invoke_cached_cli
from cadrumo_runtime.host.tests.installation_registered_runtime import serving_registered_runtime
from cadrumo_runtime.host.tests.installation_runtime import InstallationLogin

pytestmark = [
    pytest.mark.integration,
    pytest.mark.hex_entrypoint,
    pytest.mark.windows_only,
    pytest.mark.skipif(sys.platform != "win32", reason="requires real Windows protected pipes"),
]

_CLI = OperationFrontendProjection.CLI
_UNRELATED_KEY = "ab" * 32


@contextmanager
def _installed(tmp_path: Path) -> Generator[tuple[WindowsRuntimeEndpoint, Path]]:
    """Serve one storage root that the runtime and a command in this process both resolve."""
    root = tmp_path / "cadrumo-storage"
    root.mkdir()
    with derived_storage_settings(root):
        endpoint = WindowsRuntimeEndpoint(storage_root=root)
        with serving_registered_runtime(endpoint, root, InstallationLogin(owner=owner_id()), register_artefact_acts):
            yield endpoint, root


def _client(endpoint: WindowsRuntimeEndpoint) -> RuntimeInstallationClient:
    return RuntimeInstallationClient(
        VerifiedRuntimeConnection(
            endpoint.connect(timeout=3),
            expected=RuntimeClientHello(product_version="test", storage_identity=endpoint.storage_identity),
            deadline=time.monotonic() + 3,
        )
    )


@dataclass(frozen=True, slots=True)
class _Printed:
    """The result document one command printed, by default and with identifiers revealed."""

    default: dict[str, object]
    revealed: dict[str, object]


def _printed(arguments: tuple[str, ...]) -> tuple[int, dict[str, object]]:
    result = invoke_cached_cli(["--format", "json", *arguments])
    document: dict[str, object] = {}
    with suppress(ValueError, KeyError, TypeError):
        document = dict(json.loads(result.output)["result"])
    return result.exit_code, document


def _command(*arguments: str) -> tuple[int, _Printed]:
    """Run the command in this process; the result document it printed, empty when it printed none."""
    status, default = _printed(arguments)
    with override_settings(cadrumo_cli_reveal_identifiers=True):
        _revealed_status, revealed = _printed(arguments)
    return status, _Printed(default=default, revealed=revealed)


def _document(reply: RuntimeInstallationCompleted) -> dict[str, object]:
    """A reply as the terminal interface and external client show it, JSON-shaped: everything but the transport members."""
    shaped = jsonable_output_payload(
        reply.model_dump(exclude={"request_id", "runtime_boot_id", "connection_id", "kind"})
    )
    return dict(cast("Mapping[str, object]", shaped))


def _assert_prints(reply: RuntimeInstallationCompleted, printed: _Printed) -> None:
    """The command prints the reply's document: redacted as it always is, and whole when identifiers are revealed."""
    document = _document(reply)
    assert printed.revealed == document
    assert printed.default == redact_structured_for_cli_output(document, reveal_identifiers=False)


def _verify_report(client: RuntimeInstallationClient, path: Path, trusted_key: str | None = None, frontend=_CLI):
    return client.perform(
        RuntimeReportVerifyDocumentRequest(
            request_id=uuid4(), frontend=frontend, path=str(path), trusted_key=trusted_key
        ),
        RuntimeReportVerifyDocumentReply,
    )


def _command_report(path: Path, *extra: str) -> tuple[int, _Printed]:
    return _command("app", "modelo", "work", "report-verify", str(path), "--document-only", *extra)


def _genuine_summary(tmp_path: Path) -> Path:
    summary = tmp_path / "summary.pdf"
    summary.write_bytes(render_summary(synthetic_report(OutputLanguage.ES), keypair=synthetic_keypair()).payload)
    return summary


def _tampered_summary(summary: Path, target: Path) -> Path:
    with pikepdf.open(summary) as pdf:
        signature = bytearray(pdf.attachments[SIGNATURE_ATTACHMENT_NAME].get_file().read_bytes())
        signature[0] ^= 0x01
        pdf.attachments[SIGNATURE_ATTACHMENT_NAME].obj.EF.F.write(bytes(signature))
        pdf.save(target)
    return target


def test_a_summary_is_checked_by_its_own_bytes_and_the_act_and_the_command_give_one_document(
    tmp_path: Path,
) -> None:
    summary = _genuine_summary(tmp_path)
    tampered = _tampered_summary(summary, tmp_path / "tampered.pdf")
    key = synthetic_keypair().public_key_hex

    with _installed(tmp_path) as (endpoint, _root), _client(endpoint) as client:
        unpinned = _verify_report(client, summary)
        pinned = _verify_report(client, summary, key)
        shouted = _verify_report(client, summary, f" {key.upper()} ")
        other_key = _verify_report(client, summary, _UNRELATED_KEY)
        forged = _verify_report(client, tampered)
        commands = {
            "unpinned": _command_report(summary),
            "pinned": _command_report(summary, "--trusted-key", key),
            "other_key": _command_report(summary, "--trusted-key", _UNRELATED_KEY),
            "forged": _command_report(tampered),
        }

    replies = {"unpinned": unpinned, "pinned": pinned, "other_key": other_key, "forged": forged}
    for reply in (*replies.values(), shouted):
        assert isinstance(reply, RuntimeReportVerifyDocumentReply)
    assert unpinned.outcome == "valid_unpinned"
    assert pinned.outcome == "verified"
    assert shouted.outcome == "verified"
    assert other_key.outcome == "refused"
    assert forged.outcome == "refused"
    assert not any(reply.store_checked for reply in replies.values())
    for name, reply in replies.items():
        status, printed = commands[name]
        # The command exits non-zero on a refusal, and still prints the document.
        assert (status != 0) == (reply.outcome == "refused")
        _assert_prints(reply, printed)


def test_a_summary_the_act_cannot_read_or_a_key_that_is_not_a_key_is_refused(tmp_path: Path) -> None:
    summary = _genuine_summary(tmp_path)

    with _installed(tmp_path) as (endpoint, _root), _client(endpoint) as client:
        absent = _verify_report(client, tmp_path / "absent.pdf")
        malformed_key = _verify_report(client, summary, "not-a-key")
        command_statuses = [
            _command_report(tmp_path / "absent.pdf")[0],
            _command_report(summary, "--trusted-key", "not-a-key")[0],
        ]

    assert isinstance(absent, RuntimeInstallationRefused)
    assert absent.detail.error_code == get_registered_error_code(CalculationSummaryPdfUnreadableError).code
    assert isinstance(malformed_key, RuntimeInstallationRefused)
    assert malformed_key.detail.error_code == "ERROR_MODELO_REVIEW_PACKAGE_SIGNING"
    assert all(status != 0 for status in command_statuses)


def test_every_frontend_gets_the_same_verdict_for_the_file_check(tmp_path: Path) -> None:
    summary = _genuine_summary(tmp_path)
    answers: dict[OperationFrontendProjection, dict[str, object]] = {}

    with _installed(tmp_path) as (endpoint, _root):
        for frontend in (OperationFrontendProjection.CLI, OperationFrontendProjection.TUI):
            with _client(endpoint) as client:
                reply = _verify_report(client, summary, synthetic_keypair().public_key_hex, frontend)
                answers[frontend] = reply.model_dump(mode="json", exclude={"request_id", "connection_id"})

    assert len(answers) == 2
    assert answers[OperationFrontendProjection.CLI] == answers[OperationFrontendProjection.TUI]
    assert answers[OperationFrontendProjection.CLI]["kind"] == "report_verify_document_reply"
