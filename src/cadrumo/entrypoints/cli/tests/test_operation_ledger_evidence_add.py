"""Evidence-add CLI bridge preserves the bounded registered contract."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
import typer
from typer.core import TyperCommand

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.transport.frontend_client_contracts import FrontendRefusedError

from ....application.ledger.evidence import MediaKind, derive_keyed_purchase_invoice_evidence_id
from ....application.ledger.evidence_add_operation import (
    LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    LedgerEvidenceAddProjection,
    LedgerEvidenceAddRequest,
)
from ....application.ledger.evidence_read_operation import LedgerEvidenceRecordProjection
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .. import operation_ledger_evidence_add as bridge

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_AT = datetime(2026, 5, 8, 10, 15, tzinfo=UTC)


def _record(**changes: object) -> LedgerEvidenceRecordProjection:
    data: dict[str, object] = {
        "evidence_id": "b" * 16,
        "bucket_id": str(_PROFILE),
        "source_path": "invoices/invoice.pdf",
        "source_sha256": "a" * 64,
        "attachment_id": "a" * 64,
        "media_kind": MediaKind.PDF,
        "supplier": "Supplier SL",
        "invoice_number": "INV-2026-05",
        "invoice_date": "2026-05-08",
        "taxable_base": "100.00",
        "iva_rate": "21",
        "iva_amount": "21.00",
        "notes": "invoice note",
        "created_at": _AT,
        "updated_at": _AT,
    }
    data.update(changes)
    return LedgerEvidenceRecordProjection.model_validate(data)


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    *,
    projection: LedgerEvidenceAddProjection,
    effect: OperationEffect,
) -> list[LedgerEvidenceAddRequest]:
    captured: list[LedgerEvidenceAddRequest] = []
    client = SimpleNamespace(profile_id=_PROFILE)
    monkeypatch.setattr(bridge, "bound_profile_client", lambda _ctx: client)

    def submit(_client, request, **kwargs):
        captured.append(request)
        assert kwargs["definition_id"] == LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID
        assert kwargs["subject_ref"] == profile_operation_subject(str(_PROFILE))
        assert kwargs["result_type"] is LedgerEvidenceAddProjection
        assert kwargs["request_version"] == kwargs["result_version"] == 1
        assert kwargs["timeout"] == 120
        return SimpleNamespace(
            projection=projection,
            terminal_condition=OperationTerminalCondition.SUCCEEDED,
            refusal_code=None,
            effect=effect,
            operation_id="f" * 64,
        )

    monkeypatch.setattr(bridge, "run_registered_operation", submit)
    return captured


def test_add_bridge_uses_canonical_decimal_wire_text_and_correlates_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    projection = LedgerEvidenceAddProjection(
        profile_id=_PROFILE,
        record=_record(),
        bucket_event_ids=("d" * 64,),
        same_document_evidence_ids=(),
    )
    captured = _bind(monkeypatch, projection=projection, effect=OperationEffect.UPDATED)

    result = bridge.run_ledger_evidence_add(
        typer.Context(TyperCommand("test")),
        source_path="invoices/invoice.pdf",
        supplier="Supplier SL",
        invoice_number="INV-2026-05",
        invoice_date="2026-05-08",
        taxable_base=Decimal("100.00"),
        iva_rate=Decimal("21.00"),
        iva_amount=Decimal("21.00"),
        notes="invoice note",
        idempotency_key=None,
    )

    assert len(captured) == 1
    assert captured[0].source_path == "invoices/invoice.pdf"
    assert captured[0].source_directory == str(tmp_path)
    assert captured[0].taxable_base == "100"
    assert captured[0].iva_rate == "21"
    assert captured[0].iva_amount == "21"
    assert result.record.source_path == "invoices/invoice.pdf"
    assert result.bucket_event_ids == ("d" * 64,)


def test_keyed_add_replay_allows_original_path_and_empty_event_but_requires_updated_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = "retry-key"
    evidence_id = derive_keyed_purchase_invoice_evidence_id(bucket_id=str(_PROFILE), idempotency_key=key)
    projection = LedgerEvidenceAddProjection(
        profile_id=_PROFILE,
        record=_record(evidence_id=evidence_id, source_path="earlier/invoice.pdf"),
        bucket_event_ids=(),
        same_document_evidence_ids=(),
    )
    captured = _bind(monkeypatch, projection=projection, effect=OperationEffect.UPDATED)

    result = bridge.run_ledger_evidence_add(
        typer.Context(TyperCommand("test")),
        source_path="newer/location/same.pdf",
        supplier="Supplier SL",
        invoice_number="INV-2026-05",
        invoice_date="2026-05-08",
        taxable_base=Decimal("100"),
        iva_rate=Decimal("21"),
        iva_amount=Decimal("21"),
        notes="invoice note",
        idempotency_key=key,
    )

    assert captured[0].idempotency_key == key
    assert result.record.source_path == "earlier/invoice.pdf"
    assert result.bucket_event_ids == ()


@pytest.mark.parametrize(
    ("stated", "accepted"),
    (("inv-2026-05", True), ("  INV-2026-05 ", True), ("INV-2026-06", False), (None, False)),
)
def test_the_returned_invoice_number_is_recognised_in_its_canonical_form(stated: str | None, accepted: bool) -> None:
    """A stored ``INV-2026-05`` is the invoice stated as ``inv-2026-05``, and no other number is."""
    record = _record()
    differs = bridge.invalid_evidence_add_fields(
        record, "Supplier SL", stated, record.invoice_date, Decimal(100), Decimal(21), Decimal(21), "invoice note"
    )

    assert differs is not accepted


def test_stream_add_does_not_read_stdin_when_the_registered_contract_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse_contract(*_args: object, **_kwargs: object) -> None:
        raise FrontendRefusedError(AccessDenialCode.OPERATION_DENIED)

    monkeypatch.setattr(
        bridge,
        "bound_profile_client",
        lambda _ctx: SimpleNamespace(
            profile_id=_PROFILE, session_id=UUID(int=5), frontend=None, contract=refuse_contract
        ),
    )
    monkeypatch.setattr(
        bridge, "read_protected_document_stdin", lambda **_kwargs: pytest.fail("stdin was read before admission")
    )

    with pytest.raises(FrontendRefusedError):
        bridge.run_ledger_evidence_add_stream(
            typer.Context(TyperCommand("test")),
            source_path="synthetic.pdf",
            supplier=None,
            invoice_number=None,
            invoice_date=None,
            taxable_base=None,
            iva_rate=None,
            iva_amount=None,
            notes="",
            idempotency_key=None,
        )
