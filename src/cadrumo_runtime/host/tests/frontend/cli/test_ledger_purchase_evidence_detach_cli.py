"""A movement's purchase invoice evidence is unlinked by ``evidence release``, not by ``detach``.

``ledger detach`` separates attachments. An evidence id given to it is refused by
name, with the command that unlinks the evidence; that command then lets a wrongly
attached receipt be replaced by the real invoice.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from cadrumo.core.errors.error_codes import ErrorCategory, get_error_exit_code
from cadrumo.core.i18n.render import tr
from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .actividad_asset_acquisition_support import cli_result
from .cli_runner import invoke_cached_cli
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_YEAR = filing_year_envelope().horizon
_PAID_ON = date(_YEAR, 4, 2)


def _evidence(documents: Path, name: str, lines: tuple[str, ...]) -> str:
    document = documents / f"{name}.pdf"
    document.write_bytes(text_pdf_bytes(lines))
    added = cli_result(
        [
            *("app", "ledger", "evidence", "add", str(document)),
            *("--supplier", "Suministros Inventados SL", "--invoice-number", f"INV-{name}"),
            *("--invoice-date", _PAID_ON.isoformat(), "--taxable-base", "100.00"),
            *("--iva-rate", "0.21", "--iva-amount", "21.00"),
        ],
    )
    return str(added["evidence_id"])


def _purchase(evidence_id: str) -> str:
    added = cli_result(
        [
            *("app", "ledger", "add", "--date", _PAID_ON.isoformat(), "--amount", "121.00"),
            *("--direction", "OUTGOING", "--description", "Compra inventada", "--classification", "BUSINESS"),
            *("--purchase-invoice-evidence-id", evidence_id),
        ],
    )
    return str(added["transaction"]["transaction_id"])


def _viewed(transaction: str) -> dict[str, Any]:
    return cli_result(["app", "ledger", "view", transaction])["transaction"]


def _release(transaction: str, disposition: str) -> None:
    seen = _viewed(transaction)
    cli_result(
        [
            *("app", "ledger", "evidence", "release", transaction, "--disposition", disposition),
            *("--expected-evidence-id", seen["purchase_invoice_evidence_id"]),
            *("--expected-modified-at", seen["modified_at"]),
        ]
    )


@pytest.mark.parametrize("language", ["es", "en", "ca", "hu"])
def test_detach_names_the_command_that_unlinks_purchase_evidence(tmp_path: Path, language: str) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="evidence detach") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        receipt = _evidence(tmp_path, "recibo", ("Recibo de pago inventado", "Total 121,00"))
        transaction = _purchase(receipt)

        refused = invoke_cached_cli(
            [
                *("--format", "json", "--language", language, "app", "ledger", "detach", transaction),
                *("--attachment-id", receipt),
            ]
        )

        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        error = json.loads(refused.output)["error"]
        assert error["code"] == "REFUSED_LEDGER_ATTACHMENT_VALIDATION", error
        assert receipt in error["message"], error
        assert "aeat app ledger evidence release" in error["message"], error
        assert error["message"] == tr(
            "application.ledger.errors.evidence_detachment_names_purchase_evidence",
            locale=language,
            evidence_id=receipt,
        )
        assert _viewed(transaction)["purchase_invoice_evidence_id"] == receipt


def _movement(description: str) -> str:
    added = cli_result(
        [
            *("app", "ledger", "add", "--date", _PAID_ON.isoformat(), "--amount", "121.00"),
            *("--direction", "OUTGOING", "--description", description, "--classification", "BUSINESS"),
        ],
    )
    return str(added["transaction"]["transaction_id"])


@pytest.mark.parametrize("language", ["es", "en", "ca", "hu"])
def test_attaching_a_document_attached_to_another_movement_is_its_own_refusal(tmp_path: Path, language: str) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="attach elsewhere") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        documents = tmp_path / "documents"
        documents.mkdir()
        document = documents / "anexo.pdf"
        document.write_bytes(text_pdf_bytes(("Anexo inventado", "Total 121,00")))
        added = cli_result(["app", "ledger", "evidence", "add", str(document), "--supplier", "Proveedor SL"])
        attachment = str(added["attachment_id"])
        first = _movement("Compra inventada A")
        second = _movement("Compra inventada B")
        cli_result(["app", "ledger", "attach", first, "--attachment-id", attachment])

        refused = invoke_cached_cli(
            [
                *("--format", "json", "--language", language, "app", "ledger", "attach", second),
                *("--attachment-id", attachment),
            ]
        )

        assert refused.exit_code == get_error_exit_code(ErrorCategory.REFUSED), refused.output
        error = json.loads(refused.output)["error"]
        assert error["code"] == "REFUSED_LEDGER_ATTACHMENT_LINKED_ELSEWHERE", error
        assert error["message"] == tr(
            "errors.transaction.attachment_linked_elsewhere", locale=language, attachment_id=attachment
        )
        assert "aeat" not in error["message"], error
        assert attachment in _viewed(first)["attachment_ids"]
        assert attachment not in _viewed(second)["attachment_ids"]


def test_a_receipt_attached_as_evidence_is_replaced_by_the_real_invoice(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="evidence replace") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        receipt = _evidence(tmp_path, "recibo", ("Recibo de pago inventado", "Total 121,00"))
        invoice = _evidence(tmp_path, "factura", ("Suministros Inventados SL", "Factura INV-0001", "Base 100,00"))
        transaction = _purchase(receipt)

        _release(transaction, "detach")
        assert _viewed(transaction)["purchase_invoice_evidence_id"] is None
        cli_result(["app", "ledger", "attach", transaction, "--purchase-invoice-evidence-id", invoice])

        replaced = _viewed(transaction)
        assert replaced["purchase_invoice_evidence_id"] == invoice
        assert replaced["attachment_ids"] == []


def test_a_released_receipt_can_stay_beside_the_real_invoice(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="evidence keep") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        receipt = _evidence(tmp_path, "recibo", ("Recibo de pago inventado", "Total 121,00"))
        invoice = _evidence(tmp_path, "factura", ("Suministros Inventados SL", "Factura INV-0002", "Base 100,00"))
        transaction = _purchase(receipt)

        _release(transaction, "keep_as_document")
        kept = _viewed(transaction)
        assert kept["purchase_invoice_evidence_id"] is None
        assert len(kept["attachment_ids"]) == 1
        cli_result(["app", "ledger", "attach", transaction, "--purchase-invoice-evidence-id", invoice])

        replaced = _viewed(transaction)
        assert replaced["purchase_invoice_evidence_id"] == invoice
        assert replaced["attachment_ids"] == kept["attachment_ids"]
