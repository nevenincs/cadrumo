"""Invoice extraction reads the stored source with no effect and captures the full draft."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest

from ....core.config import Settings
from ....core.operations import OperationEffect, profile_operation_subject
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ...operations.models import OperationRequest
from ...operations.owner import OperationExecutorContext
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import invoice_evidence_extract_operation as extract_operation
from .. import invoice_evidence_operation as evidence_operation
from ..invoice_draft_extraction_ports import InvoiceDraftExtractionPorts
from ..invoice_draft_records import InvoiceDraft

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_PROFILE = UUID("5aa00000-0000-4000-8000-0000000000aa")
_SOURCE = "a" * 64


class _Recorder:
    def __init__(self) -> None:
        self.timeline: list[tuple[str, object]] = []
        self.active = False
        self.result: object | None = None

    @asynccontextmanager
    async def irreversible_section(self) -> AsyncGenerator[None]:
        assert not self.active
        self.active = True
        self.timeline.append(("enter", asyncio.current_task()))
        try:
            yield
        finally:
            self.timeline.append(("exit", asyncio.current_task()))
            self.active = False

    async def phase(self, code: str) -> None:
        self.timeline.append(("phase", code))

    async def effect(self, effect: OperationEffect) -> None:
        self.timeline.append(("effect", effect))

    async def put(self, value: object, *, written_at: object) -> str:
        assert not self.active
        self.result = value
        return "b" * 64


def _context(recorder: _Recorder) -> OperationExecutorContext:
    return cast(
        OperationExecutorContext,
        SimpleNamespace(
            identity=SimpleNamespace(
                definition_id=extract_operation.LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(_PROFILE)),
            ),
            events=recorder,
            cancellation=recorder,
            operands=recorder,
            authority_operation=object(),
        ),
    )


def _factory(recorder: _Recorder) -> evidence_operation.InvoiceEvidenceOperationPortsFactory:
    def make(
        *, bucket_id: str, operation: PinnedAuthorityOperation
    ) -> evidence_operation.InvoiceEvidenceOperationPorts:
        assert bucket_id == str(_PROFILE)
        recorder.timeline.append(("ports", bucket_id))
        return evidence_operation.InvoiceEvidenceOperationPorts(
            bucket_id=bucket_id,
            settings=cast(Settings, object()),
            evidence_ports=cast(evidence_operation.LedgerEvidencePorts, object()),
            extraction_ports=cast(InvoiceDraftExtractionPorts, object()),
            catalogue_creation_ports=cast(evidence_operation.CatalogueCreationPorts, object()),
            invoice_confirmation_ports=cast(evidence_operation.InvoiceConfirmationPorts, object()),
            counterparty_establishment_repository=cast(
                evidence_operation.CounterpartyEstablishmentRepositoryProtocol, object()
            ),
        )

    return make


def _request(*, evidence: bool) -> OperationRequest[extract_operation.LedgerEvidenceExtractRequest]:
    payload = extract_operation.LedgerEvidenceExtractRequest(
        profile_id=_PROFILE,
        evidence_id="e" * 16 if evidence else None,
        attachment_id=None if evidence else _SOURCE,
    )
    return OperationRequest[extract_operation.LedgerEvidenceExtractRequest](
        definition_id=extract_operation.LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(_PROFILE)),
        payload=payload,
    )


def _bind_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cadrumo.application.operations.profile_guard.require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(evidence_operation, "require_active_bucket_id", lambda: str(_PROFILE))
    monkeypatch.setattr(extract_operation, "resolve_invoice_evidence_authority_legends", lambda _context: ())


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", [False, True], ids=["attachment", "evidence-record"])
async def test_the_executor_reads_with_no_effect_and_captures_the_full_draft(
    monkeypatch: pytest.MonkeyPatch, evidence: bool
) -> None:
    recorder = _Recorder()
    _bind_profile(monkeypatch)
    monkeypatch.setattr(
        extract_operation.PurchaseInvoiceEvidenceService,
        "view",
        lambda _self, *, bucket_id, evidence_id: SimpleNamespace(
            bucket_id=bucket_id, evidence_id=evidence_id, attachment_id=_SOURCE, source_sha256=_SOURCE
        ),
    )

    def read(**kwargs: object) -> InvoiceDraft:
        assert set(kwargs) == {
            "bucket_id",
            "evidence_id",
            "attachment_id",
            "settings",
            "ports",
            "operation",
            "legends",
        }, "the reader is asked for the stored source alone, with nothing standing for a grant"
        assert not recorder.active
        recorder.timeline.append(("reader", kwargs["evidence_id"] or kwargs["attachment_id"]))
        return InvoiceDraft(invoice_number="A-1")

    monkeypatch.setattr(extract_operation, "extract_invoice_draft_from_evidence", read)
    reference = await extract_operation.LedgerEvidenceExtractExecutor(_factory(recorder)).execute(
        _request(evidence=evidence), _context(recorder)
    )

    assert reference == "b" * 64
    assert [value for kind, value in recorder.timeline if kind == "effect"] == [OperationEffect.NONE]
    assert not any(kind == "enter" for kind, _ in recorder.timeline), "a read opens no irreversible section"
    assert isinstance(recorder.result, extract_operation.LedgerEvidenceExtractExecutionResult)
    assert recorder.result.result.source_sha256 == _SOURCE
    assert recorder.result.result.draft.invoice_number == "A-1"


@pytest.mark.asyncio
async def test_an_evidence_record_whose_bytes_are_not_its_stored_source_is_refused_before_any_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    _bind_profile(monkeypatch)
    monkeypatch.setattr(
        extract_operation.PurchaseInvoiceEvidenceService,
        "view",
        lambda _self, *, bucket_id, evidence_id: SimpleNamespace(
            bucket_id=bucket_id, evidence_id=evidence_id, attachment_id="c" * 64, source_sha256=_SOURCE
        ),
    )

    def read(**kwargs: object) -> InvoiceDraft:
        raise AssertionError(kwargs)

    monkeypatch.setattr(extract_operation, "extract_invoice_draft_from_evidence", read)
    with pytest.raises(ProfileAccessRefusedError):
        await extract_operation.LedgerEvidenceExtractExecutor(_factory(recorder)).execute(
            _request(evidence=True), _context(recorder)
        )
    assert recorder.result is None
