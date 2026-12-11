"""Evidence read bridges preserve CLI results and reject foreign projections."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
import typer

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.contracts.contracts import RefusalCode

from ....application.ledger.evidence import MediaKind
from ....application.ledger.evidence_errors import PurchaseInvoiceEvidenceNotFoundError
from ....application.ledger.evidence_read_operation import (
    LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
    LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
    LEDGER_EVIDENCE_VIEW_OPERATION_DEFINITION_ID,
    LedgerEvidenceListProjection,
    LedgerEvidenceListRequest,
    LedgerEvidenceRecordProjection,
    LedgerEvidenceViewProjection,
    LedgerEvidenceViewRefusal,
    LedgerEvidenceViewRequest,
    LedgerEvidenceViewSuccess,
)
from ....application.ledger.preconditions import LedgerPreconditionCondition, ledger_no_recovery_verdict
from ....core.config import override_settings
from ....core.errors.error_codes import get_error_exit_code, get_registered_error_code
from ....core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from .. import operation_ledger_evidence_read as bridge
from ..errors import emit_error_and_exit

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OTHER_PROFILE = UUID("6bb00000-0000-4000-8000-0000000000bb")
_EVIDENCE_ID = "e" * 16
_OPERATION_ID = "f" * 64


def _record(**changes: object) -> LedgerEvidenceRecordProjection:
    data: dict[str, object] = {
        "evidence_id": _EVIDENCE_ID,
        "bucket_id": str(_PROFILE),
        "source_path": "invoice.pdf",
        "source_sha256": "a" * 64,
        "attachment_id": "a" * 64,
        "media_kind": MediaKind.PDF,
        "supplier": "Supplier SL",
        "invoice_number": "INV-001",
        "invoice_date": "2026-04-01",
        "taxable_base": "100.00",
        "iva_rate": "0.21",
        "iva_amount": "21.00",
        "notes": "read fixture",
        "created_at": datetime(2026, 4, 2, 10, 30, tzinfo=UTC),
        "updated_at": datetime(2026, 4, 2, 10, 30, tzinfo=UTC),
    }
    data.update(changes)
    return LedgerEvidenceRecordProjection.model_validate(data)


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    *,
    definition_id: str,
    completion: RegisteredOperationCompletion[LedgerEvidenceListProjection | LedgerEvidenceViewProjection],
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest],
) -> None:
    monkeypatch.setattr(
        bridge,
        "bound_profile_client",
        lambda *_args, **_kwargs: SimpleNamespace(profile_id=_PROFILE),
    )

    def submit(_client: object, request: LedgerEvidenceListRequest | LedgerEvidenceViewRequest, **kwargs: object):
        submitted.append(request)
        assert kwargs["definition_id"] == definition_id
        assert kwargs["subject_ref"] == profile_operation_subject(str(_PROFILE))
        assert kwargs["request_version"] == 1
        assert kwargs["timeout"] == 120
        if isinstance(request, LedgerEvidenceListRequest):
            assert kwargs["result_type"] is LedgerEvidenceListProjection
            assert kwargs["result_version"] == 1
        else:
            assert kwargs["result_type"] is LedgerEvidenceViewProjection
            assert kwargs["result_version"] == 2
            assert kwargs["allow_refusal_detail"] is True
        return completion

    monkeypatch.setattr(bridge, "run_registered_operation", submit)


def test_list_bridge_returns_the_existing_list_envelope_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    projection = LedgerEvidenceListProjection(profile_id=_PROFILE, total=3, items=(_record(),), next_cursor="next")
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=OperationEffect.NONE,
        ),
        submitted=submitted,
    )

    result = bridge.run_ledger_evidence_list(cast(typer.Context, cast(object, None)), limit=1, cursor=None)

    assert len(submitted) == 1 and isinstance(submitted[0], LedgerEvidenceListRequest)
    assert (submitted[0].limit, submitted[0].cursor) == (1, None)
    assert result.bucket_id == str(_PROFILE)
    assert (result.total, result.next_cursor) == (3, "next")
    assert result.items[0].evidence_id == _EVIDENCE_ID
    assert result.items[0].bucket_event_ids == []


def test_view_bridge_returns_the_existing_flat_view_envelope_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    projection = LedgerEvidenceViewProjection(profile_id=_PROFILE, outcome=LedgerEvidenceViewSuccess(record=_record()))
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_VIEW_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=OperationEffect.NONE,
        ),
        submitted=submitted,
    )

    result = bridge.run_ledger_evidence_view(
        cast(typer.Context, cast(object, None)),
        evidence_id=_EVIDENCE_ID,
    )

    assert len(submitted) == 1 and isinstance(submitted[0], LedgerEvidenceViewRequest)
    assert submitted[0].evidence_id == _EVIDENCE_ID
    assert result.evidence_id == _EVIDENCE_ID
    assert result.bucket_id == str(_PROFILE)
    assert result.taxable_base == "100.00"
    assert result.bucket_event_ids == []


def test_list_bridge_rejects_a_projection_from_another_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    projection = LedgerEvidenceListProjection.model_construct(
        profile_id=_OTHER_PROFILE,
        total=0,
        items=(),
        next_cursor=None,
    )
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_LIST_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=OperationEffect.NONE,
        ),
        submitted=submitted,
    )

    with pytest.raises(CliRefusedBoundaryError) as refused:
        bridge.run_ledger_evidence_list(cast(typer.Context, cast(object, None)), limit=None, cursor=None)

    assert refused.value.context is not None
    assert refused.value.context["reason"] == RefusalCode.INVALID_FRAME.value


def test_view_bridge_rejects_another_evidence_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    forged_record = _record().model_copy(update={"evidence_id": "c" * 16})
    projection = LedgerEvidenceViewProjection(
        profile_id=_PROFILE, outcome=LedgerEvidenceViewSuccess(record=forged_record)
    )
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_VIEW_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=OperationEffect.NONE,
        ),
        submitted=submitted,
    )

    with pytest.raises(CliRefusedBoundaryError) as refused:
        bridge.run_ledger_evidence_view(
            cast(typer.Context, cast(object, None)),
            evidence_id=_EVIDENCE_ID,
        )

    assert refused.value.context is not None
    assert refused.value.context["reason"] == RefusalCode.INVALID_FRAME.value


def test_missing_view_preserves_domain_action_code_message_and_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    projection = LedgerEvidenceViewProjection(profile_id=_PROFILE, outcome=LedgerEvidenceViewRefusal())
    submitted: list[LedgerEvidenceListRequest | LedgerEvidenceViewRequest] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_VIEW_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=OperationEffect.NONE,
            terminal_condition=OperationTerminalCondition.REFUSED,
            refusal_code=LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        ),
        submitted=submitted,
    )

    with pytest.raises(PurchaseInvoiceEvidenceNotFoundError) as refused:
        bridge.run_ledger_evidence_view(cast(typer.Context, cast(object, None)), evidence_id=_EVIDENCE_ID)

    canonical_verdict = ledger_no_recovery_verdict(
        LedgerPreconditionCondition.EVIDENCE_REFERENCE_RESOLVES, facts={"evidence_record_present": False}
    )
    assert refused.value.terminal_precondition_verdict == canonical_verdict
    assert refused.value.context == {
        "operation_id": _OPERATION_ID,
        "refusal_code": LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        "terminal_condition": "refused",
        "effect": "none",
    }
    monkeypatch.setattr(sys, "argv", ["aeat", "--format", "json"])
    with override_settings(cadrumo_output_language="en"), pytest.raises(typer.Exit) as stopped:
        emit_error_and_exit(refused.value)
    captured = capsys.readouterr()
    document = json.loads(captured.err)
    registered = get_registered_error_code(PurchaseInvoiceEvidenceNotFoundError)
    assert stopped.value.exit_code == get_error_exit_code(registered.category)
    assert document["error"]["code"] == LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE
    assert document["error"]["message"] == "No purchase-invoice evidence exists with the identifier provided."
    assert (
        document["error"]["action"]["failed_condition_id"]
        == LedgerPreconditionCondition.EVIDENCE_REFERENCE_RESOLVES.value
    )
    assert document["error"]["action"]["evidence"][0]["provenance"] == "application_state"
    assert document["error"]["action"]["evidence"][0]["values"] == {"evidence_record_present": False}
    assert _EVIDENCE_ID not in captured.err
    assert captured.out == ""


@pytest.mark.parametrize(
    ("profile_id", "condition", "effect", "code"),
    [
        (
            _OTHER_PROFILE,
            OperationTerminalCondition.REFUSED,
            OperationEffect.NONE,
            LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        ),
        (
            _PROFILE,
            OperationTerminalCondition.SUCCEEDED,
            OperationEffect.NONE,
            LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        ),
        (
            _PROFILE,
            OperationTerminalCondition.FAILED,
            OperationEffect.NONE,
            LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        ),
        (
            _PROFILE,
            OperationTerminalCondition.REFUSED,
            OperationEffect.UPDATED,
            LEDGER_EVIDENCE_VIEW_NOT_FOUND_REFUSAL_CODE,
        ),
        (_PROFILE, OperationTerminalCondition.REFUSED, OperationEffect.NONE, None),
        (_PROFILE, OperationTerminalCondition.REFUSED, OperationEffect.NONE, "REFUSED_PROFILE_ACCESS"),
    ],
)
def test_missing_view_rejects_uncorrelated_refusal(
    monkeypatch: pytest.MonkeyPatch,
    profile_id: UUID,
    condition: OperationTerminalCondition,
    effect: OperationEffect,
    code: str | None,
) -> None:
    projection = LedgerEvidenceViewProjection(profile_id=profile_id, outcome=LedgerEvidenceViewRefusal())
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_VIEW_OPERATION_DEFINITION_ID,
        completion=RegisteredOperationCompletion(
            operation_id=_OPERATION_ID,
            projection=projection,
            effect=effect,
            terminal_condition=condition,
            refusal_code=code,
        ),
        submitted=[],
    )

    with pytest.raises(CliRefusedBoundaryError) as refused:
        bridge.run_ledger_evidence_view(cast(typer.Context, cast(object, None)), evidence_id=_EVIDENCE_ID)

    assert refused.value.context is not None
    assert refused.value.context["reason"] == RefusalCode.INVALID_FRAME.value
