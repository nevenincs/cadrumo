"""Settle each registered operation that wraps a local AI consumer, and read what a client in another process reads.

Every driver runs one operation through the production registry and the real
supervisor, journal and encrypted operand store, inside an enrolled profile,
against a recording stand-in for the agent service that refuses every model
run lookup with one refusal code and records every run it is sent. The
supervisor reaches that service through an execution authority that admits the
operation and answers its model runs, as the runtime host does. What the driver
returns is what a frontend in another process can read of the settled
operation: its recorded error detail when it stopped, or its public result when
it succeeded. Either may carry the refused run's verdict, and the gate judges
that verdict.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Protocol
from uuid import UUID

import pytest
from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction
from cadrumo_client.contracts.model_runs import (
    ModelRunBody,
    ModelRunHeader,
    ModelRunLane,
    ModelRunOutput,
    ModelRunRefusal,
    ModelRunRefusalCode,
    ModelRunTaskKind,
)

from ...adapters.outbound.llm.column_role_mapping import resolve_column_roles
from ...adapters.outbound.llm.statement_reading import StatementReader
from ...adapters.outbound.llm.tests.model_run_support import ON_HOST_LANE, RecordingModelRuns, serving_agent
from ...adapters.persistence.operations.tests.supervision_support import run_to_settlement
from ...adapters.persistence.operations.tests.supervisor_test_support import operation_repositories
from ...adapters.persistence.profile.classification_jobs import ClassificationJobRepositoryAdapter
from ...adapters.persistence.storage.attachment import AttachmentStore
from ...adapters.persistence.storage.runtime_repository import secure_object_repository_for_bucket
from ...adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from ...application.invoices.catalogue_intake_contracts import (
    INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    InvoiceImportRequest,
)
from ...application.ledger.actions_import import LedgerProviderID
from ...application.ledger.attachment_mutation_operation import (
    LEDGER_ATTACH_OPERATION_DEFINITION_ID,
    LedgerAttachmentOperationResult,
    LedgerAttachRequest,
)
from ...application.ledger.classification_job_contracts import (
    LEDGER_CLASSIFY_JOB_RUN_DEFINITION_ID,
    LedgerClassifyJobRunRequest,
    LedgerClassifyJobRunResult,
)
from ...application.ledger.column_roles import bind_column_role_mapping_resolver
from ...application.ledger.evidence_ingestion_contracts import (
    LEDGER_EVIDENCE_BATCH_OPERATION_DEFINITION_ID,
    LedgerEvidenceBatchProjection,
    LedgerEvidenceBatchRequest,
)
from ...application.ledger.import_operation import (
    LEDGER_IMPORT_OPERATION_DEFINITION_ID,
    LedgerImportRequest,
    LedgerImportResultProjection,
)
from ...application.ledger.invoice_evidence_confirm_operation import (
    LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
    LedgerEvidenceConfirmRequest,
)
from ...application.ledger.invoice_evidence_extract_operation import (
    LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
    LedgerEvidenceExtractRequest,
)
from ...application.ledger.llm_review_contracts import (
    LEDGER_CLASSIFY_REVIEW_DEFINITION_ID,
    LEDGER_SPLIT_REVIEW_DEFINITION_ID,
    LedgerLlmReviewRequest,
)
from ...application.ledger.llm_review_workflow import LlmReviewInvocationOrigin
from ...application.ledger.statement_reading import bind_statement_reader_factory
from ...application.operations.authorization import OperationExecutionAuthority
from ...application.operations.error_detail import OperationErrorDetailV1, operation_error_detail_schema
from ...application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
)
from ...application.operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...application.operations.projection_services import OperationResultProjectionService
from ...application.operations.registry import OperationRegistry
from ...application.operations.subject_reference import expected_operation_subject
from ...application.operations.supervisor import OperationSupervisor
from ...application.operator_actions.models import PreconditionVerdict
from ...application.operator_actions.projection import PreconditionVerdictSnapshot
from ...core.model_roles import ModelRole
from ...core.operations import OperationTerminalCondition
from ...core.time.clock import now
from ...domain.attachments.enums import AttachmentKind, AttachmentSource
from ...domain.attachments.models import Attachment
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.iva.schema import InvoiceKind
from ...domain.transactions.classification_job import (
    ClassificationJob,
    ClassificationJobLane,
    ClassificationJobScope,
    ClassificationJobScopeKind,
)
from ...tests.inventory import FIXTURES_DIR
from ...tests.llm_vision_evidence_support import png_image
from ...tests.pdf_fixtures import text_pdf_bytes
from . import registered_executor_case_support as conformance

_EXPORT_ONLY_THE_MAPPER_READS = FIXTURES_DIR / "financial" / "tabular-dialects" / "expenses_app_export_2026.csv"
_BOOK_ONLY_THE_MAPPER_READS = FIXTURES_DIR / "financial" / "tabular-dialects" / "libro_facturas_expedidas_2025_2026.csv"
_READABLE_STATEMENT = (
    "Fecha operación;Fecha valor;Concepto;Importe;Saldo;Moneda\n"
    "08/04/2026;08/04/2026;Pago material oficina;-121,00;4300,75;EUR\n"
)
#: Figures with no label the rules read, so a text-layer document needs the text model.
_NO_LABELS = ("B1234567X B00015024 766,30",)


@dataclass(frozen=True)
class SettledOperation:
    """What a client in another process can read of one settled operation."""

    definition_id: str
    condition: OperationTerminalCondition
    published: BaseModel | None
    """The public result, a refusal's declared result detail or the recorded error detail; ``None`` when none is read."""


class ProjectionResolver(Protocol):
    """Resolve one settled projection, as the frontend result service does."""

    def __call__[ProjectionT: BaseModel](
        self, request: OperationResultProjectionRequestV1, projection_type: type[ProjectionT], /
    ) -> Awaitable[object]:
        """Return the projection, or the refusal that withholds it."""
        ...


async def read_published(
    resolve: ProjectionResolver,
    registry: OperationRegistry,
    *,
    definition_id: str,
    operation_id: str,
    condition: OperationTerminalCondition,
    refusal_ref: str | None,
    revision: int,
    result_type: type[BaseModel],
) -> SettledOperation:
    """Read what a client reads: the result of a success or of a refusal the contract details, else the error detail."""
    contract = registry.lookup_public_contract(definition_id)
    carries_result = condition is OperationTerminalCondition.SUCCEEDED or (
        condition is OperationTerminalCondition.REFUSED and refusal_ref in contract.refusal_detail_codes
    )
    schema = contract.result_schema if carries_result else operation_error_detail_schema()
    assert schema is not None
    resolved = await resolve(
        OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=revision,
            definition_contract_digest=contract.definition_contract_digest,
            result_schema=schema,
        ),
        result_type if carries_result else OperationErrorDetailV1,
    )
    published = resolved.projection if isinstance(resolved, OperationResultProjectionSuccessV1) else None
    return SettledOperation(definition_id=definition_id, condition=condition, published=published)


def published_verdicts(published: BaseModel) -> tuple[PreconditionVerdict, ...]:
    """Return every verdict a published detail or result carries, wherever the result holds it."""
    if isinstance(published, OperationErrorDetailV1):
        verdict = published.precondition_verdict()
        return () if verdict is None else (verdict,)
    found: list[PreconditionVerdict] = []

    def walk(value: object) -> None:
        if isinstance(value, PreconditionVerdictSnapshot):
            found.append(value.to_verdict())
        elif isinstance(value, BaseModel):
            for name in type(value).model_fields:
                walk(getattr(value, name))
        elif isinstance(value, tuple | list):
            for item in value:
                walk(item)

    walk(published)
    return tuple(found)


@dataclass(frozen=True)
class OperationRuntime:
    """One enrolled profile's supervised operations and the runtime they read with."""

    driver: conformance.ExecutionDriver
    registry: OperationRegistry
    profile_id: UUID
    tmp_path: Path
    service: RecordingModelRuns

    @property
    def posts(self) -> list[str]:
        """Return the role of every run the service was sent."""
        return [header.role for header, _body in self.service.runs]

    def settle(self, definition_id: str, payload: BaseModel, result_type: type[BaseModel]) -> SettledOperation:
        """Submit, start and settle ``payload``, then read what another process can read of it."""

        subject = expected_operation_subject(
            self.registry.lookup(definition_id).subject_reference, profile_id=self.profile_id, payload=payload
        )
        assert subject is not None, definition_id

        async def run() -> SettledOperation:
            submitted, _observed = await self.driver.run(
                definition_id=definition_id,
                subject_ref=subject,
                payload=payload,
            )
            observed = (await self.driver.observe(submitted.receipt.operation_id)).projection
            assert observed.terminal_condition is not None, observed
            return await read_published(
                self.driver.services.result.resolve,
                self.registry,
                definition_id=definition_id,
                operation_id=observed.operation_id,
                condition=observed.terminal_condition,
                refusal_ref=observed.refusal_ref,
                revision=observed.revision,
                result_type=result_type,
            )

        return asyncio.run(run())


def supervisor_with_projections(
    *,
    tmp_path: Path,
    profile_objects: SecureObjectRepository,
    authority_operation: PinnedAuthorityOperation,
    registry: OperationRegistry,
    execution_authority: OperationExecutionAuthority | None = None,
) -> tuple[OperationSupervisor, OperationResultProjectionService]:
    """Return a real supervisor and its result reader over a durable journal under ``tmp_path``."""
    journal, leases, operands = operation_repositories(
        storage_root=tmp_path / "durable-state", profile_objects=profile_objects
    )
    supervisor = OperationSupervisor(
        authority_operation=authority_operation,
        registry=registry,
        journal=journal,
        event_stream=journal,
        leases=leases,
        operands=operands,
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=5),
        execution_timeout=timedelta(minutes=2),
        cleanup_timeout=timedelta(minutes=1),
        response_token_factory=lambda: "3" * 64,
        execution_authority=execution_authority,
    )
    return supervisor, OperationResultProjectionService(reader=journal, registry=registry, operands=operands)


async def settle_to_error_detail(
    supervisor: OperationSupervisor,
    projections: OperationResultProjectionService,
    request: OperationRequest[BaseModel],
    *,
    definition_contract_digest: str,
) -> tuple[OperationTerminalReceipt, OperationErrorDetailV1]:
    """Submit ``request``, settle it, and read the recorded error detail the way another process does."""
    operation_id = await supervisor.submit(request, operation_id="4" * 64)
    terminal = await run_to_settlement(supervisor, operation_id)
    receipt = terminal.terminal_receipt
    assert receipt is not None
    resolved = await projections.resolve(
        OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=terminal.revision,
            definition_contract_digest=definition_contract_digest,
            result_schema=operation_error_detail_schema(),
        ),
        OperationErrorDetailV1,
    )
    assert isinstance(resolved, OperationResultProjectionSuccessV1), resolved
    detail = resolved.projection
    assert isinstance(detail, OperationErrorDetailV1)
    return receipt, detail


class RecordingRunsAuthority:
    """An execution authority that admits every operation and answers its model runs from ``service``.

    It stands in for the runtime host's authority, which has its own tests; the
    supervisor binds the port it offers for each running operation exactly as
    it binds the host's.
    """

    def __init__(self, service: RecordingModelRuns) -> None:
        self._service = service

    async def require[Payload: BaseModel](
        self, *, identity: OperationIdentity, request: OperationRequest[Payload], action: AccessAction
    ) -> None:
        del identity, request, action

    @asynccontextmanager
    async def commit_guard(self, identity: OperationIdentity) -> AsyncGenerator[None]:
        del identity
        yield

    async def model_run_lookup(
        self, identity: OperationIdentity, role: str, *, task_kind: ModelRunTaskKind | None = None
    ) -> ModelRunLane | ModelRunRefusal:
        del identity
        return await self._service.lookup(ModelRole(role), task_kind=task_kind)

    async def model_run(
        self, identity: OperationIdentity, header: ModelRunHeader, body: ModelRunBody
    ) -> ModelRunOutput | ModelRunRefusal:
        del identity
        return await self._service.run(header, body)


@contextmanager
def agent_refusing(
    code: ModelRunRefusalCode | None,
    *,
    at_run: bool = False,
    lane: ModelRunLane = ON_HOST_LANE,
    answer: Callable[[ModelRunBody], str] | None = None,
) -> Generator[RecordingModelRuns]:
    """Bind an agent service on ``lane`` that refuses with ``code`` and records every run it is sent.

    The refusal answers every lookup, or with ``at_run`` every run after a
    lookup that resolved ``lane``. ``None`` refuses nothing. ``answer``, when
    given, authors the reply to each run that is not refused.
    """
    lookup_refusal, run_refusal = (None, code) if at_run else (code, None)
    with serving_agent(lane=lane, lookup_refusal=lookup_refusal, run_refusal=run_refusal, answer=answer) as service:
        yield service


@contextmanager
def operation_runtime(
    tmp_path: Path,
    code: ModelRunRefusalCode | None,
    *,
    at_run: bool = False,
    lane: ModelRunLane = ON_HOST_LANE,
    answer: Callable[[ModelRunBody], str] | None = None,
) -> Generator[OperationRuntime]:
    """Enrol a profile under the production registry, with the readers its adapter composition binds."""
    with (
        agent_refusing(code, at_run=at_run, lane=lane, answer=answer) as service,
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setattr(
            conformance,
            "compose_operation_services",
            partial(conformance.compose_operation_services, execution_authority=RecordingRunsAuthority(service)),
        )
        with (
            bind_column_role_mapping_resolver(resolve_column_roles),
            bind_statement_reader_factory(StatementReader),
            conformance.conformance_operation_runtime(
                tmp_path / "runtime", cleanup=conformance.OperationRuntimeCloseWitness()
            ) as (driver, registry, profile_id),
        ):
            yield OperationRuntime(
                driver=driver, registry=registry, profile_id=profile_id, tmp_path=tmp_path, service=service
            )


def _stored_image(runtime: OperationRuntime) -> tuple[str, str]:
    data = png_image()
    store = AttachmentStore(bucket_id=str(runtime.profile_id))
    attachment_id = store.put_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    store.write_manifest(
        Attachment(
            attachment_id=attachment_id,
            kind=AttachmentKind.RECEIPT_IMAGE,
            source=AttachmentSource.LOCAL_FILE,
            source_reference="consumer-gating-evidence",
            sha256=digest,
            mime_type="image/png",
            bytes_size=len(data),
            captured_at=datetime(2026, 10, 24, 9, 0, tzinfo=UTC),
            bucket_id=str(runtime.profile_id),
            captured_by="operator",
            source_command="aeat app ledger attach",
        )
    )
    return attachment_id, digest


def _stored_transaction_id(runtime: OperationRuntime) -> str:
    """Import one readable statement through the registered import and return the movement it stored."""
    statement = runtime.tmp_path / "readable-statement.csv"
    statement.write_text(_READABLE_STATEMENT, encoding="utf-8")
    imported = runtime.settle(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        LedgerImportRequest(profile_id=runtime.profile_id, files=(statement,), provider=LedgerProviderID.AUTO),
        LedgerImportResultProjection,
    )
    assert isinstance(imported.published, LedgerImportResultProjection), imported
    (reference,) = imported.published.imported_transaction_refs
    return reference.transaction_id


def settle_ledger_import(runtime: OperationRuntime) -> SettledOperation:
    export = runtime.tmp_path / "expenses-export.csv"
    export.write_bytes(_EXPORT_ONLY_THE_MAPPER_READS.read_bytes())
    return runtime.settle(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        LedgerImportRequest(profile_id=runtime.profile_id, files=(export,), provider=LedgerProviderID.AUTO),
        LedgerImportResultProjection,
    )


def settle_ledger_import_pdf(runtime: OperationRuntime) -> SettledOperation:
    return runtime.settle(
        LEDGER_IMPORT_OPERATION_DEFINITION_ID,
        LedgerImportRequest(
            profile_id=runtime.profile_id,
            files=(FIXTURES_DIR / "financial" / "n26" / "n26-savings-2025-01.pdf",),
            provider=LedgerProviderID.PDF,
        ),
        LedgerImportResultProjection,
    )


def settle_invoice_import(runtime: OperationRuntime) -> SettledOperation:
    book = runtime.tmp_path / "libro.csv"
    book.write_bytes(_BOOK_ONLY_THE_MAPPER_READS.read_bytes())
    return runtime.settle(
        INVOICE_IMPORT_OPERATION_DEFINITION_ID,
        InvoiceImportRequest(profile_id=runtime.profile_id, kind=InvoiceKind.ISSUED, source_path=str(book)),
        BaseModel,
    )


def settle_evidence_extract(runtime: OperationRuntime) -> SettledOperation:
    attachment_id, _digest = _stored_image(runtime)
    return runtime.settle(
        LEDGER_EVIDENCE_EXTRACT_OPERATION_DEFINITION_ID,
        LedgerEvidenceExtractRequest(profile_id=runtime.profile_id, attachment_id=attachment_id),
        BaseModel,
    )


def settle_evidence_confirm(runtime: OperationRuntime) -> SettledOperation:
    attachment_id, digest = _stored_image(runtime)
    return runtime.settle(
        LEDGER_EVIDENCE_CONFIRM_OPERATION_DEFINITION_ID,
        LedgerEvidenceConfirmRequest(
            profile_id=runtime.profile_id,
            attachment_id=attachment_id,
            expected_source_sha256=digest,
            expected_draft_review_sha256="e" * 64,
            kind=InvoiceKind.RECEIVED,
        ),
        BaseModel,
    )


def settle_evidence_batch(runtime: OperationRuntime) -> SettledOperation:
    folder = runtime.tmp_path / "documents"
    folder.mkdir()
    document = folder / "unlabelled.pdf"
    document.write_bytes(text_pdf_bytes(_NO_LABELS))
    return runtime.settle(
        LEDGER_EVIDENCE_BATCH_OPERATION_DEFINITION_ID,
        LedgerEvidenceBatchRequest(
            profile_id=runtime.profile_id,
            sources=(str(document),),
            source_directory=str(folder),
            direction=InvoiceKind.RECEIVED,
        ),
        LedgerEvidenceBatchProjection,
    )


def settle_classify_review(runtime: OperationRuntime) -> SettledOperation:
    transaction_id = _stored_transaction_id(runtime)
    return runtime.settle(
        LEDGER_CLASSIFY_REVIEW_DEFINITION_ID,
        LedgerLlmReviewRequest(
            profile_id=runtime.profile_id,
            transaction_id=transaction_id,
            mode="classification",
            origin=LlmReviewInvocationOrigin.CLASSIFY_LLM_APPLY,
        ),
        BaseModel,
    )


def settle_classify_job_run(runtime: OperationRuntime) -> SettledOperation:
    """Run a job stored while its model was still there; the registered enqueue would itself refuse the missing model."""
    transaction_id = _stored_transaction_id(runtime)
    bucket_id = str(runtime.profile_id)
    job = ClassificationJob.enqueue(
        bucket_id=bucket_id,
        scope=ClassificationJobScope(kind=ClassificationJobScopeKind.SELECTION),
        movement_ids=(transaction_id,),
        lane=ClassificationJobLane(
            provider_id=ON_HOST_LANE.provider_id,
            transport=ON_HOST_LANE.transport,
            model=ON_HOST_LANE.model,
            reads_off_host=False,
        ),
        at=now(),
    )
    ClassificationJobRepositoryAdapter(
        objects=secure_object_repository_for_bucket(bucket_id), bucket_id=bucket_id
    ).create(job)
    return runtime.settle(
        LEDGER_CLASSIFY_JOB_RUN_DEFINITION_ID,
        LedgerClassifyJobRunRequest(profile_id=runtime.profile_id, job_id=job.job_id),
        LedgerClassifyJobRunResult,
    )


def settle_split_review(runtime: OperationRuntime) -> SettledOperation:
    """A split is proposed only from image evidence, so the movement first gets an image through the registered attach."""
    transaction_id = _stored_transaction_id(runtime)
    attachment_id, _digest = _stored_image(runtime)
    attached = runtime.settle(
        LEDGER_ATTACH_OPERATION_DEFINITION_ID,
        LedgerAttachRequest(
            profile_id=runtime.profile_id, transaction_id=transaction_id[:12], attachment_ids=(attachment_id,)
        ),
        LedgerAttachmentOperationResult,
    )
    assert attached.condition is OperationTerminalCondition.SUCCEEDED, attached
    return runtime.settle(
        LEDGER_SPLIT_REVIEW_DEFINITION_ID,
        LedgerLlmReviewRequest(
            profile_id=runtime.profile_id,
            transaction_id=transaction_id,
            mode="split",
            origin=LlmReviewInvocationOrigin.SPLIT_LLM,
            read_evidence=True,
        ),
        BaseModel,
    )


type OperationSettler = Callable[[OperationRuntime], SettledOperation]

__all__ = [
    "OperationRuntime",
    "OperationSettler",
    "ProjectionResolver",
    "RecordingRunsAuthority",
    "SettledOperation",
    "agent_refusing",
    "operation_runtime",
    "published_verdicts",
    "read_published",
    "settle_classify_job_run",
    "settle_classify_review",
    "settle_evidence_batch",
    "settle_evidence_confirm",
    "settle_evidence_extract",
    "settle_invoice_import",
    "settle_ledger_import",
    "settle_ledger_import_pdf",
    "settle_split_review",
]
