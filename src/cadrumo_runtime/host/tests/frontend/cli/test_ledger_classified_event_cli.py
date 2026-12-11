"""A movement's history records a classification only when its classification decision changes.

Attaching or releasing purchase invoice evidence on a movement a person classified
changes its evidence, not its classification, so its history gains the evidence
events alone. Classifying it differently, or stating a new reason, still records
the classification.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from cadrumo.domain.calculations.registry.tests.authored_editions import filing_year_envelope
from cadrumo.tests.pdf_fixtures import text_pdf_bytes

from .actividad_asset_acquisition_support import cli_result
from .runtime_profile_backend import runtime_cli_profile
from .test_actividad_asset_accelerated_da18_cli import seed_direct_normal_profile

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint, pytest.mark.usefixtures("authority_operation")]

_PAID_ON = date(filing_year_envelope().horizon, 4, 2)
_CLASSIFIED = "ledger.transaction.classified"


def _evidence(documents: Path) -> str:
    document = documents / "factura.pdf"
    document.write_bytes(text_pdf_bytes(("Suministros Inventados SL", "Factura INV-0004", "Base 100,00")))
    return str(cli_result(["app", "ledger", "evidence", "add", str(document)])["evidence_id"])


def _purchase() -> str:
    added = cli_result(
        [
            *("app", "ledger", "add", "--date", _PAID_ON.isoformat(), "--amount", "121.00"),
            *("--direction", "OUTGOING", "--description", "Compra inventada", "--classification", "BUSINESS"),
        ],
    )
    return str(added["transaction"]["transaction_id"])


def _event_types(transaction: str) -> list[str]:
    events: list[dict[str, Any]] = cli_result(["app", "ledger", "history", transaction])["items"]
    return [str(event["event_type"]) for event in reversed(events)]


def _new_events(transaction: str, before: list[str]) -> list[str]:
    after = _event_types(transaction)
    assert after[: len(before)] == before, (before, after)
    return after[len(before) :]


def test_evidence_writes_record_no_classification_and_a_reclassification_does(tmp_path: Path) -> None:
    with runtime_cli_profile(tmp_path=tmp_path, label="classified event") as profile:
        seed_direct_normal_profile(profile.storage_root, profile.bucket_id)
        evidence = _evidence(tmp_path)
        transaction = _purchase()

        before = _event_types(transaction)
        cli_result(["app", "ledger", "attach", transaction, "--purchase-invoice-evidence-id", evidence])
        attached = _new_events(transaction, before)
        assert attached == ["purchase_invoice_evidence.attached"], attached

        before = _event_types(transaction)
        seen = cli_result(["app", "ledger", "view", transaction])["transaction"]
        cli_result(
            [
                *("app", "ledger", "evidence", "release", transaction, "--disposition", "keep_as_document"),
                *("--expected-evidence-id", evidence, "--expected-modified-at", seen["modified_at"]),
            ]
        )
        released = _new_events(transaction, before)
        assert sorted(released) == ["attachment.linked", "purchase_invoice_evidence.detached"], released

        before = _event_types(transaction)
        cli_result(["app", "ledger", "classify", transaction, "--classification", "PERSONAL"])
        assert _CLASSIFIED in _new_events(transaction, before)

        before = _event_types(transaction)
        cli_result(
            [
                *("app", "ledger", "classify", transaction, "--classification", "PERSONAL"),
                *("--reason", "Compra para uso propio"),
            ]
        )
        assert _CLASSIFIED in _new_events(transaction, before)
