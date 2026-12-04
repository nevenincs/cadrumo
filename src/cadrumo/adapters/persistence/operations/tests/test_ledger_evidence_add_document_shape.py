"""The registered ``ledger.evidence.add`` operation refuses unreadable bytes as a refusal.

The real executor, supervisor, journal and encrypted profile storage run with the
production document-shape probe. A document no reader can read must settle as a
refusal with no effect: the ``UNKNOWN`` effect, which tells an operator a write
may have happened, is reserved for work that reached custody.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo.adapters.inbound.einvoice.shape import probe_document_shape
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.purchase_invoice_evidence import (
    LedgerEvidenceAttachmentIngestor,
    LedgerEvidenceRepositoryAdapter,
)
from cadrumo.adapters.persistence.storage.attachment import AttachmentStore
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.ledger import tests as ledger_application_tests
from cadrumo.application.ledger.evidence_add_operation import (
    LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID,
    LedgerEvidenceAddRequest,
    LedgerEvidenceAddStreamRequest,
    build_ledger_evidence_add_definition,
    build_ledger_evidence_add_registration,
)
from cadrumo.application.ledger.evidence_errors import PurchaseInvoiceEvidenceInputError
from cadrumo.application.ledger.evidence_ports import LedgerEvidencePorts
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.secret_submission import EVIDENCE_STREAM_DEFINITION_ID
from cadrumo.core.document_shape import DocumentShape
from cadrumo.core.errors.error_codes import get_registered_error_code
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from cadrumo.domain.attachments.enums import AttachmentSource
from cadrumo.tests.pdf_fixtures import multi_page_text_pdf_bytes

from .supervision_support import run_to_settlement
from .supervisor_test_support import operation_repositories, operation_supervisor

pytestmark = [pytest.mark.integration, pytest.mark.hex_application]

_PROFILE = UUID("a0347100-3a01-4b0a-aeee-347102030406")
_CORPUS = Path(ledger_application_tests.__file__).parent / "_evidence_corpus"


@pytest.mark.parametrize("readable", [False, True])
@pytest.mark.parametrize("streamed", [False, True])
def test_registered_add_refuses_unreadable_bytes_before_any_effect_and_stores_readable_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, readable: bool, streamed: bool
) -> None:
    source_directory = tmp_path / "invoices"
    source = source_directory / "invoice.pdf"
    marker = b"synthetic-purchase-invoice-content"
    if readable:
        # A multi-page document crosses several protected frames. A literal
        # PDF comment lets the storage check detect a plaintext copy.
        original = multi_page_text_pdf_bytes(*(("synthetic purchase invoice",) for _ in range(160)))
        original += b"% " + marker + b"\n"
        assert len(original) > 65536
    else:
        original = (_CORPUS / "adversarial_malformed.pdf").read_bytes()
    if not streamed:
        source_directory.mkdir()
        source.write_bytes(original)
    parsed_buffers: list[bytearray] = []
    stored_buffers: list[bytearray] = []
    original_put = AttachmentStore.put_bytes

    def observe_put(store: AttachmentStore, data: bytes | bytearray) -> str:
        if streamed:
            assert isinstance(data, bytearray)
            stored_buffers.append(data)
        return original_put(store, data)

    def observe_probe(data: bytes | bytearray) -> DocumentShape:
        if streamed:
            assert isinstance(data, bytearray)
            parsed_buffers.append(data)
        return probe_document_shape(data)

    monkeypatch.setattr(AttachmentStore, "put_bytes", observe_put)

    with isolated_runtime_profile(tmp_path=tmp_path / "profile", bucket_id=str(_PROFILE)) as profile:
        objects = profile.repository

        def ports_factory(*, bucket_id: str) -> LedgerEvidencePorts:
            assert bucket_id == str(_PROFILE)
            return LedgerEvidencePorts(
                evidence_repository=LedgerEvidenceRepositoryAdapter(objects=objects),
                attachment_ingestor=LedgerEvidenceAttachmentIngestor(store=AttachmentStore(objects=objects)),
                bucket_event_repository=BucketEventHistoryRepository(objects=objects),
                document_shape_probe=observe_probe,
            )

        definition = build_ledger_evidence_add_definition(ports_factory, streamed=streamed)
        registration = build_ledger_evidence_add_registration(definition)
        registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
        journal, leases, operands = operation_repositories(
            storage_root=tmp_path / "durable-state", profile_objects=objects
        )
        supervisor = operation_supervisor(
            registry=registry,
            journal=journal,
            leases=leases,
            operands=operands,
            owner_id="1" * 64,
            token="2" * 64,
            execution_timeout=timedelta(minutes=1),
        )
        events_before = set(BucketEventHistoryRepository(objects=objects).load().events)

        async def invoke(document: bytes, *, operation_id: str) -> OperationEffect:
            if streamed:
                definition_id = EVIDENCE_STREAM_DEFINITION_ID
                payload = LedgerEvidenceAddStreamRequest(
                    profile_id=_PROFILE, source_path=source.name, idempotency_key="proof-replay"
                )
            else:
                definition_id = LEDGER_EVIDENCE_ADD_OPERATION_DEFINITION_ID
                payload = LedgerEvidenceAddRequest(
                    profile_id=_PROFILE, source_path=source.name, source_directory=str(source_directory)
                )
            operation_id = await supervisor.submit(
                OperationRequest[BaseModel](
                    definition_id=definition_id,
                    subject_ref=profile_operation_subject(str(_PROFILE)),
                    payload=payload,
                ),
                operation_id=operation_id,
            )
            if streamed:
                waiting = await supervisor.inspect(operation_id)
                assert waiting.credential_free_request_json is None
                assert waiting.secret_requirement is not None
                assert sha256(document).hexdigest() not in waiting.model_dump_json()
                protected = bytearray(document)
                await supervisor.submit_ephemeral_secret(waiting.secret_requirement, protected)
                assert protected == bytearray(len(document))
            await run_to_settlement(supervisor, operation_id)
            terminal = await supervisor.inspect(operation_id)
            receipt = terminal.terminal_receipt
            assert receipt is not None
            return receipt.effect

        async def settle() -> None:
            operation_id = "4" * 64
            effect = await invoke(original, operation_id=operation_id)
            terminal = await supervisor.inspect(operation_id)
            receipt = terminal.terminal_receipt
            assert receipt is not None
            if readable:
                assert terminal.terminal_condition is OperationTerminalCondition.SUCCEEDED
                assert effect is OperationEffect.UPDATED
                assert receipt.result_ref is not None
                if streamed:
                    assert await invoke(original, operation_id="5" * 64) is OperationEffect.UPDATED
            else:
                assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
                assert effect is OperationEffect.NONE
                assert receipt.result_ref is None
                assert receipt.refusal_ref == get_registered_error_code(PurchaseInvoiceEvidenceInputError).code

        asyncio.run(settle())

        evidence = LedgerEvidenceRepositoryAdapter(objects=objects).load(bucket_id=str(_PROFILE))
        manifests = tuple(AttachmentStore(objects=objects).iter_manifests())
        events_after = set(BucketEventHistoryRepository(objects=objects).load().events)
        if readable:
            assert len(evidence) == 1 and len(manifests) == 1 and len(events_after - events_before) == 1
            assert AttachmentStore(objects=objects).read_bytes(manifests[0].attachment_id) == original
            assert manifests[0].source is (AttachmentSource.INLINE if streamed else AttachmentSource.LOCAL_FILE)
        else:
            assert evidence == () and manifests == () and events_after == events_before
        if streamed:
            assert not source.exists()
            assert parsed_buffers and all(not any(buffer) for buffer in parsed_buffers)
            if readable:
                assert len(stored_buffers) == 1
                assert stored_buffers[0] is parsed_buffers[0]
            assert marker.decode() not in caplog.text
            assert all(marker not in file.read_bytes() for file in tmp_path.rglob("*") if file.is_file())
