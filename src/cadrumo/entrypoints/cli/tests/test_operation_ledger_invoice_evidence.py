"""Exact-profile bridge checks for invoice extract and reviewed confirm routes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
import typer
from pydantic import BaseModel

from cadrumo_client.commands.errors import CliRefusedBoundaryError
from cadrumo_client.commands.registered_operation_contracts import RegisteredOperationCompletion
from cadrumo_client.contracts.contracts import RefusalCode, RefusalError
from cadrumo_client.transport.frontend_client import FrontendClient

from ....application.ledger.invoice_evidence_confirm_operation import (
    LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    LedgerEvidenceConfirmProjection,
    LedgerEvidenceConfirmRequest,
    build_ledger_evidence_confirm_definition,
    build_ledger_evidence_confirm_registration,
)
from ....application.ledger.invoice_evidence_extract_operation import (
    LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
    LedgerEvidenceExtractProjection,
    LedgerEvidenceExtractRequest,
    build_ledger_evidence_extract_definition,
    build_ledger_evidence_extract_registration,
)
from ....application.ledger.invoice_evidence_operation import InvoiceEvidenceOperationPorts
from ....application.ledger.invoice_evidence_operation_dtos import InvoiceConfirmationProjectionV1
from ....application.operations.models import OperationId
from ....application.operations.registry import OperationPublicDefinitionContractV1
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.iva.schema import InvoiceKind
from .. import operation_ledger_invoice_evidence as bridge
from .. import profile_bound_clients

pytestmark = [pytest.mark.unit, pytest.mark.hex_entrypoint]

_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_OTHER_PROFILE = UUID("6bb00000-0000-4000-8000-0000000000bb")
_EVIDENCE_ID = "e" * 16
_SOURCE_SHA256 = "a" * 64
_DRAFT_SHA256 = "b" * 64
_OPERATION_ID = cast(OperationId, "f" * 64)


def _unopened_ports(*, bucket_id: str, operation: PinnedAuthorityOperation) -> InvoiceEvidenceOperationPorts:
    raise AssertionError("a contract is read without opening a profile")


#: The contracts the worker registers: a bridge that names another version is refused by the runtime.
_CONTRACTS: dict[str, OperationPublicDefinitionContractV1] = {
    registration.contract.definition_id: registration.contract
    for registration in (
        build_ledger_evidence_extract_registration(build_ledger_evidence_extract_definition(_unopened_ports)),
        build_ledger_evidence_confirm_registration(build_ledger_evidence_confirm_definition(_unopened_ports)),
    )
}


def _bind(
    monkeypatch: pytest.MonkeyPatch,
    *,
    definition_id: str,
    result_type: type[BaseModel],
    completion: RegisteredOperationCompletion[BaseModel],
    requests: list[BaseModel],
) -> None:
    client = cast(FrontendClient, SimpleNamespace(profile_id=_PROFILE))
    monkeypatch.setattr(profile_bound_clients, "active_bucket_id_or_refuse", lambda: str(_PROFILE))

    def bound_client(_ctx: typer.Context, *, expected_profile_id: UUID) -> FrontendClient:
        assert expected_profile_id == _PROFILE
        return client

    monkeypatch.setattr(profile_bound_clients, "require_profile_client", bound_client)

    def submit(
        actual_client: FrontendClient,
        request: BaseModel,
        **kwargs: object,
    ) -> RegisteredOperationCompletion[BaseModel]:
        requests.append(request)
        assert actual_client is client
        assert kwargs["definition_id"] == definition_id
        assert kwargs["subject_ref"] == profile_operation_subject(str(_PROFILE))
        assert kwargs["result_type"] is result_type
        contract = _CONTRACTS[definition_id]
        assert contract.result_schema is not None
        assert kwargs["request_version"] == contract.request_schema.schema_version
        assert kwargs["result_version"] == contract.result_schema.schema_version
        assert kwargs["timeout"] == 120
        assert kwargs["allow_refusal_detail"] is True
        return completion

    monkeypatch.setattr(bridge, "run_registered_operation", submit)


def test_extract_bridge_submits_the_typed_request_and_correlates_its_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projection = LedgerEvidenceExtractProjection.model_construct(
        profile_id=_PROFILE,
        evidence_id=_EVIDENCE_ID,
        attachment_id=None,
        source_sha256=_SOURCE_SHA256,
        draft_review_sha256=_DRAFT_SHA256,
        draft=object(),
    )
    completion = RegisteredOperationCompletion[BaseModel](
        operation_id=_OPERATION_ID,
        projection=cast(BaseModel, projection),
        effect=OperationEffect.NONE,
    )
    requests: list[BaseModel] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        result_type=LedgerEvidenceExtractProjection,
        completion=completion,
        requests=requests,
    )
    request = LedgerEvidenceExtractRequest(profile_id=_PROFILE, evidence_id=_EVIDENCE_ID)

    completed = bridge.submit_invoice_evidence_extract(
        cast(typer.Context, cast(object, None)),
        request,
    )

    assert completed is completion
    assert len(requests) == 1 and isinstance(requests[0], LedgerEvidenceExtractRequest)
    assert requests[0] == request


def test_confirm_bridge_requires_the_explicit_hashes_and_preserves_receipt_on_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = LedgerEvidenceConfirmRequest(
        profile_id=_PROFILE,
        evidence_id=_EVIDENCE_ID,
        expected_source_sha256=_SOURCE_SHA256,
        expected_draft_review_sha256=_DRAFT_SHA256,
        kind=InvoiceKind.RECEIVED,
    )
    projection = LedgerEvidenceConfirmProjection.model_construct(
        profile_id=_PROFILE,
        evidence_id=_EVIDENCE_ID,
        attachment_id=None,
        source_sha256=_SOURCE_SHA256,
        reviewed_draft_sha256="c" * 64,
        confirmation=cast(InvoiceConfirmationProjectionV1, object()),
    )
    completion = RegisteredOperationCompletion[BaseModel](
        operation_id=_OPERATION_ID,
        projection=cast(BaseModel, projection),
        effect=OperationEffect.UPDATED,
    )
    requests: list[BaseModel] = []
    _bind(
        monkeypatch,
        definition_id=LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
        result_type=LedgerEvidenceConfirmProjection,
        completion=completion,
        requests=requests,
    )

    with pytest.raises(CliRefusedBoundaryError) as refused:
        bridge.submit_invoice_evidence_confirm(
            cast(typer.Context, cast(object, None)),
            request,
        )

    assert len(requests) == 1 and requests[0] == request
    assert refused.value.context == {
        "operation_id": str(_OPERATION_ID),
        "reason": RefusalCode.INVALID_FRAME.value,
        "effect": OperationEffect.UPDATED.value,
        "terminal_condition": "succeeded",
    }


def test_exact_profile_mismatch_refuses_before_submission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_bound_clients, "active_bucket_id_or_refuse", lambda: str(_OTHER_PROFILE))

    def unexpected_submission(*_args: object, **_kwargs: object) -> None:
        pytest.fail("profile mismatch must refuse before operation submission")

    monkeypatch.setattr(bridge, "run_registered_operation", unexpected_submission)
    request = LedgerEvidenceExtractRequest(profile_id=_PROFILE, evidence_id=_EVIDENCE_ID)

    with pytest.raises(RefusalError) as refused:
        bridge.submit_invoice_evidence_extract(cast(typer.Context, cast(object, None)), request)

    assert refused.value.reason is RefusalCode.INVALID_FRAME
