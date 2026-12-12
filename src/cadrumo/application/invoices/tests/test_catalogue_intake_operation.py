"""Closed schemas, exact-profile intake, and actual commit/no-op handoffs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from openpyxl import Workbook
from pydantic import BaseModel

from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from ....core.field_role import FieldRole
from ....core.hashing import sha256_hex
from ....core.model_roles import ModelRole
from ....core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ....domain.buckets.event import BucketEvent
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.invoices.catalogue import InvoiceCatalogue
from ....domain.invoices.errors import InvoiceValidationError
from ....domain.invoices.models import Invoice
from ....domain.iva.schema import InvoiceKind
from ....tests.inventory import FIXTURES_DIR
from ...ledger.column_roles import ColumnRoleReaderUnavailable
from ...ledger.import_ports import LedgerImportReaderUnavailableError
from ...operations import profile_guard
from ...operations.access_resolution import OperationAccessContext, resolve_operation_access
from ...operations.error_detail import build_operation_error_detail
from ...operations.execution_actor import OperationExecutionCaller, OperationExecutionCallerReader
from ...operations.models import OperationIdentity, OperationRequest, OperationTerminalReceipt
from ...operations.owner import OperationExecutorContext
from ...operations.refusal_evidence import OperationRefusalEvidence
from ...operations.registry import OperationRegistry
from ...operations.secret_submission import (
    BoundEphemeralSecretAccess,
    EphemeralSecretBroker,
    OperationEphemeralSecretAccess,
    OperationSecretRequirement,
)
from ...tests.agent_refusal_support import model_not_installed_verdict
from ...tests.operation_host_fakes import RecordingEvents
from ...user_profile.access_contracts import SessionKind
from ...user_profile.access_errors import ProfileAccessRefusedError
from .. import catalogue_intake_contracts as intake_contracts
from .. import catalogue_intake_operation as intake_operation
from ..bulk_import_columns import BULK_IMPORT_FIELD_BY_ROLE
from ..catalogue_creation_ports import CatalogueCreationPorts, CatalogueInvoiceAuditCommitPort
from ..catalogue_intake_executor import InvoiceIntakeExecutor
from ..catalogue_intake_operation_ports import (
    InvoiceIntakeColumnMapper,
    InvoiceIntakeCommit,
    InvoiceIntakeCommitConflictError,
    InvoiceIntakePorts,
    InvoiceIntakeProviderAdmission,
)
from ..catalogue_intake_projection import project_invoice_intake_result
from ..catalogue_intake_refusal import INVOICE_WIZARD_VALIDATION_REFUSAL_CODE
from .catalogue_creation_fakes import in_memory_catalogue_creation_ports

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]
_PROFILE = UUID("29292929-2929-4292-8292-292929292929")
_SESSION_CLIENT = UUID("29292929-2929-4292-8292-2929292929dd")


class _Operands:
    def __init__(self) -> None:
        self.value: BaseModel | None = None

    async def put(self, value: BaseModel, *, written_at: datetime) -> str:
        assert written_at.tzinfo is not None
        self.value = value
        return "d" * 64


class _Fence:
    def __init__(self) -> None:
        self.inside = False

    @asynccontextmanager
    async def irreversible_section(self):
        assert not self.inside
        self.inside = True
        try:
            yield
        finally:
            self.inside = False


class _PreparedFakeCommit:
    """An application fake; physical preparation/CAS has separate adapter tests."""

    def __init__(
        self,
        delegate: CatalogueInvoiceAuditCommitPort,
        commit: InvoiceIntakeCommit,
        fence: _Fence,
        *,
        conflict: bool = False,
        failure: bool = False,
    ) -> None:
        self.delegate, self.commit, self.fence = delegate, commit, fence
        self.conflict, self.failure = conflict, failure

    def add_with_event(self, invoice: Invoice, event: BucketEvent) -> bool:
        added: bool | None = None

        def save() -> None:
            nonlocal added
            assert self.fence.inside
            if self.conflict:
                raise InvoiceIntakeCommitConflictError("synthetic atomic refusal")
            if self.failure:
                raise OSError("synthetic uncertain handoff")
            added = self.delegate.add_with_event(invoice, event)

        self.commit(save)
        assert added is not None
        return added

    def mutate_with_event(
        self, mutation: Callable[[InvoiceCatalogue], InvoiceCatalogue], event: BucketEvent, *, attempts: int = 4
    ) -> InvoiceCatalogue:
        result: InvoiceCatalogue | None = None

        def save() -> None:
            nonlocal result
            assert self.fence.inside
            if self.conflict:
                raise InvoiceIntakeCommitConflictError("synthetic atomic refusal")
            if self.failure:
                raise OSError("synthetic uncertain handoff")
            result = self.delegate.mutate_with_event(mutation, event, attempts=attempts)

        self.commit(save)
        assert result is not None
        return result


def _wire(payload: BaseModel, definition_id: str) -> OperationRequest[BaseModel]:
    return OperationRequest[BaseModel](
        definition_id=definition_id, subject_ref=profile_operation_subject(str(_PROFILE)), payload=payload
    )


def _context(
    request: OperationRequest[BaseModel],
    operation: PinnedAuthorityOperation,
    *,
    ephemeral_secret: OperationEphemeralSecretAccess | None = None,
):
    events, operands, fence = RecordingEvents(), _Operands(), _Fence()
    context = cast(
        OperationExecutorContext,
        cast(
            object,
            SimpleNamespace(
                identity=OperationIdentity(
                    operation_id="a" * 64, definition_id=request.definition_id, subject_ref=request.subject_ref
                ),
                authority_operation=operation,
                events=events,
                operands=operands,
                cancellation=fence,
                ephemeral_secret=ephemeral_secret,
            ),
        ),
    )
    return context, events, operands, fence


def _wizard() -> intake_contracts.InvoiceWizardRequest:
    return intake_contracts.InvoiceWizardRequest(
        profile_id=_PROFILE,
        kind=InvoiceKind.RECEIVED,
        counterparty_nif="B00010157",
        counterparty_name="Synthetic supplier",
        invoice_number="WIZARD-1",
        invoice_date="2026-05-01",
        taxable_base="100.00",
        iva_rate="21",
        currency="EUR",
        country_code="ES",
        series="S",
        recargo_amount="5.20",
    )


def test_both_public_contracts_compile_without_constructing_storage(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    def unused(**_kwargs: object) -> InvoiceIntakePorts:
        pytest.fail("schema compilation constructed profile capabilities")

    for definition in (
        intake_operation.build_invoice_import_definition(unused),
        intake_operation.build_invoice_wizard_definition(unused),
    ):
        registration = intake_operation.build_invoice_intake_registration(definition)
        registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
        contract = registry.lookup_public_contract(definition.definition_id)
        assert contract.request_schema is not None and contract.result_schema is not None
        payload = (
            _wizard()
            if definition.definition_id == intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID
            else intake_contracts.InvoiceImportRequest(
                profile_id=_PROFILE,
                kind=InvoiceKind.RECEIVED,
                source_path=str(tmp_path / "book.csv"),
                source_sha256="e" * 64,
            )
        )
        request = _wire(payload, definition.definition_id)
        context = OperationAccessContext(
            profile_id=_PROFILE,
            destination_id=uuid4(),
            action=AccessAction.SUBMIT,
            frontend=OperationFrontendProjection.CLI,
            contract=registration.contract,
            published_authority=Availability.AVAILABLE,
            authority_operation=authority_operation,
        )
        access = resolve_operation_access(registry=registry, request=request, context=context)
        assert access.policy.requires_all_periods and AccessAction.COMMIT in access.policy.actions
        on_external_client = resolve_operation_access(
            registry=registry,
            request=request,
            context=replace(context, frontend=OperationFrontendProjection.EXTERNAL_CLIENT),
        )
        assert on_external_client.policy == access.policy and on_external_client.policy.requires_human is False
        assert definition.refusal_detail_codes == (
            frozenset({INVOICE_WIZARD_VALIDATION_REFUSAL_CODE})
            if isinstance(payload, intake_contracts.InvoiceWizardRequest)
            else frozenset()
        )
        with pytest.raises(ProfileAccessRefusedError):
            resolve_operation_access(registry=registry, request=request, context=replace(context, profile_id=uuid4()))


def test_wizard_worker_preserves_noop_and_fences_only_actual_commit(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    creation = in_memory_catalogue_creation_ports()
    request = _wire(_wizard(), intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID)
    for repeat in (False, True):
        context, events, operands, fence = _context(request, authority_operation)

        def factory(
            *,
            profile_id: UUID,
            operation: PinnedAuthorityOperation,
            commit: InvoiceIntakeCommit,
            admit_provider: InvoiceIntakeProviderAdmission,
            fence: _Fence = fence,
        ) -> InvoiceIntakePorts:
            assert operation is authority_operation and profile_id == _PROFILE
            assert not fence.inside
            ports = replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, commit, fence))
            return InvoiceIntakePorts(profile_id, operation, lambda: ports, lambda _headers: None, lambda: ())

        assert asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context)) == "d" * 64
        assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
        assert isinstance(operands.value.projection, intake_contracts.InvoiceWizardOutcome)
        assert operands.value.projection.outcome == "succeeded" and operands.value.projection.refusal is None
        result = operands.value.projection.result
        assert result is not None
        assert result.already_existed is repeat
        assert result.invoice.series == "S"
        assert events.effects[-1] is (OperationEffect.NONE if repeat else OperationEffect.UPDATED)
        assert (OperationEffect.UNKNOWN in events.effects) is not repeat
        receipt = OperationTerminalReceipt(
            identity=context.identity,
            revision=1,
            condition=OperationTerminalCondition.SUCCEEDED,
            effect=events.effects[-1],
            settled_at=datetime.now(UTC),
            result_ref="d" * 64,
        )
        assert project_invoice_intake_result(operands.value, receipt) == operands.value.projection
        wrong_effect = OperationEffect.UPDATED if repeat else OperationEffect.NONE
        with pytest.raises(ValueError, match="terminal receipt"):
            project_invoice_intake_result(operands.value, receipt.model_copy(update={"effect": wrong_effect}))
    assert len(creation.invoice_repository.load()) == 1 and len(creation.event_repository.load().events) == 1


def _session_host(frontend: OperationFrontendProjection) -> OperationExecutionCallerReader:
    """What a session host answers for a wizard entry it admitted on ``frontend``."""

    def read(identity: OperationIdentity) -> OperationExecutionCaller:
        assert identity.definition_id == intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID
        return OperationExecutionCaller(frontend=frontend, session_kind=SessionKind.ATTENDED, client_id=_SESSION_CLIENT)

    return read


@pytest.mark.parametrize(
    ("frontend", "recorded"),
    [
        (OperationFrontendProjection.EXTERNAL_CLIENT, f"automation:external-client.attended.{_SESSION_CLIENT}"),
        (OperationFrontendProjection.CLI, "cli"),
    ],
    ids=["external_client", "cli"],
)
def test_wizard_creation_event_names_the_session_for_automation_and_the_frontend_for_a_person(
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The invoice carries no mark of who typed its amounts; the creation event's actor is that mark."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    creation = in_memory_catalogue_creation_ports()
    request = _wire(_wizard(), intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID)
    context, _events, operands, fence = _context(request, authority_operation)

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        ports = replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, commit, fence))
        return InvoiceIntakePorts(profile_id, operation, lambda: ports, lambda _headers: None, lambda: ())

    executor = InvoiceIntakeExecutor(factory, execution_caller_reader=_session_host(frontend))

    assert asyncio.run(executor.execute(request, context)) == "d" * 64

    assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
    assert isinstance(operands.value.projection, intake_contracts.InvoiceWizardOutcome)
    created = operands.value.projection.result
    assert created is not None and created.already_existed is False
    (event,) = creation.event_repository.load().events.values()
    assert event.object_id == created.invoice.invoice_id
    assert event.actor == recorded


def test_wizard_field_refusal_retains_order_and_correlates_only_prewrite_receipts(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    payload = _wizard().model_copy(update={"counterparty_name": " ", "taxable_base": "invalid", "series": " "})
    request = _wire(payload, intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID)
    context, events, operands, fence = _context(request, authority_operation)
    creation = in_memory_catalogue_creation_ports()

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        def unexpected_admission(*_args: object) -> None:
            pytest.fail("canonical field refusal reached provider or actual commit")

        assert profile_id == _PROFILE and operation is authority_operation and not fence.inside
        ports = replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, unexpected_admission, fence))
        return InvoiceIntakePorts(profile_id, operation, lambda: ports, unexpected_admission, lambda: ())

    evidence = asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
    assert isinstance(evidence, OperationRefusalEvidence)
    assert evidence.refusal_code == INVOICE_WIZARD_VALIDATION_REFUSAL_CODE and evidence.detail_ref == "d" * 64
    assert events.effects and all(effect is OperationEffect.NONE for effect in events.effects)
    assert len(creation.invoice_repository.load()) == 0 and not creation.event_repository.load().events
    assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
    outcome = operands.value.projection
    assert isinstance(outcome, intake_contracts.InvoiceWizardOutcome)
    assert outcome.outcome == "refused" and outcome.result is None and outcome.refusal is not None
    assert tuple(row.field for row in outcome.refusal.field_errors) == ("counterparty_name", "taxable_base", "series")
    restored = outcome.refusal.to_validation_error()
    assert restored.context == outcome.refusal.presentation_context()
    assert restored.translated_message == "application.invoices.wizard.errors.field_errors"
    receipt = OperationTerminalReceipt(
        identity=context.identity,
        revision=1,
        condition=OperationTerminalCondition.REFUSED,
        effect=OperationEffect.NONE,
        settled_at=datetime.now(UTC),
        refusal_ref=evidence.refusal_code,
        refusal_detail_ref=evidence.detail_ref,
    )
    assert project_invoice_intake_result(operands.value, receipt) == outcome
    invalid_receipts = (
        receipt.model_copy(update={"condition": OperationTerminalCondition.SUCCEEDED}),
        receipt.model_copy(update={"effect": OperationEffect.UPDATED}),
        receipt.model_copy(update={"refusal_ref": "REFUSED_PROFILE_ACCESS"}),
        receipt.model_copy(update={"refusal_detail_ref": None}),
        receipt.model_copy(update={"result_ref": "e" * 64}),
        receipt.model_copy(update={"failure_error_code": "ERROR_INVOICE_VALIDATION"}),
        receipt.model_copy(update={"diagnostic_ref": "e" * 64}),
        receipt.model_copy(
            update={
                "identity": context.identity.model_copy(update={"subject_ref": profile_operation_subject(str(uuid4()))})
            }
        ),
        receipt.model_copy(
            update={
                "identity": context.identity.model_copy(
                    update={"definition_id": intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID}
                )
            }
        ),
    )
    for invalid in invalid_receipts:
        with pytest.raises(ValueError, match="terminal receipt"):
            project_invoice_intake_result(operands.value, invalid)
    with pytest.raises(ValueError, match="terminal receipt"):
        project_invoice_intake_result(operands.value.model_copy(update={"effect": "updated"}), receipt)


@pytest.mark.parametrize("digest_supplied", [True, False], ids=["digest-supplied", "no-digest"])
def test_import_worker_retains_every_row_refusal_unmapped_header_and_repeat_noop(
    tmp_path: Path,
    authority_operation: PinnedAuthorityOperation,
    monkeypatch: pytest.MonkeyPatch,
    digest_supplied: bool,
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    path = tmp_path / "synthetic.csv"
    source = b"counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,iva_rate,unused\nB00000281,Supplier,BOOK-1,2026-05-01,100.00,21,x\nB00000034,Supplier,BOOK-2,invalid,100.00,21,y\n"
    path.write_bytes(source)
    request = _wire(
        intake_contracts.InvoiceImportRequest(
            profile_id=_PROFILE,
            kind=InvoiceKind.RECEIVED,
            source_path=str(path),
            source_sha256=sha256_hex(source) if digest_supplied else None,
            country="ES",
        ),
        intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    )
    creation = in_memory_catalogue_creation_ports()
    for repeat in (False, True):
        context, events, operands, fence = _context(request, authority_operation)

        def factory(
            *,
            profile_id: UUID,
            operation: PinnedAuthorityOperation,
            commit: InvoiceIntakeCommit,
            admit_provider: InvoiceIntakeProviderAdmission,
            fence: _Fence = fence,
        ) -> InvoiceIntakePorts:
            def mapper(_headers):
                admit_provider()
                assert not fence.inside
                return None

            return InvoiceIntakePorts(
                profile_id,
                operation,
                lambda: replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, commit, fence)),
                mapper,
                lambda: ("synthetic mapping explanation",),
            )

        asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
        assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
        projection = operands.value.projection
        assert isinstance(projection, intake_contracts.InvoiceImportProjection)
        # The digest returned is of the bytes parsed, whether or not the caller supplied one.
        assert projection.source_sha256 == sha256_hex(source)
        assert (
            projection.rows == 2
            and projection.created == int(not repeat)
            and projection.skipped_duplicate == int(repeat)
        )
        assert projection.refused[0].row_number == 3 and projection.refused[0].field == "invoice_date"
        assert projection.unmapped_column_headers == ("unused",) and projection.mapping_reasons == (
            "synthetic mapping explanation",
        )
        assert events.effects[-1] is (OperationEffect.NONE if repeat else OperationEffect.PARTIAL)
    invoice = next(iter(creation.invoice_repository.load().invoices.values()))
    assert invoice.provenance is not None and invoice.provenance.source_sha256 == sha256_hex(source)


@pytest.mark.parametrize("content", [b"unfamiliar,headers\n", b""])
def test_source_substitution_refuses_before_mapping_provider_or_write(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch, content: bytes
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    path = tmp_path / "changed.csv"
    path.write_bytes(content)
    request = _wire(
        intake_contracts.InvoiceImportRequest(
            profile_id=_PROFILE, kind=InvoiceKind.RECEIVED, source_path=str(path), source_sha256="f" * 64, country="ES"
        ),
        intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    )
    context, events, operands, _fence = _context(request, authority_operation)

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        def unavailable(*_args: object):
            pytest.fail("substituted source reached an outbound or storage capability")

        return InvoiceIntakePorts(profile_id, operation, unavailable, unavailable, lambda: ())

    with pytest.raises(InvoiceValidationError):
        asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
    assert events.effects[-1] is OperationEffect.NONE and operands.value is None


def test_stream_preview_needs_no_commit_under_exact_profile_access(
    authority_operation: PinnedAuthorityOperation,
) -> None:
    definition_id = intake_contracts.INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID

    def unused(**_kwargs: object) -> InvoiceIntakePorts:
        pytest.fail("access resolution constructed an invoice intake port")

    definition = intake_operation.build_invoice_import_stream_definition(unused)
    registration = intake_operation.build_invoice_intake_registration(definition)
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
        authority_operation=authority_operation,
    )
    assert definition.ephemeral_secret is not None
    assert definition.ephemeral_secret.secret_kind == intake_contracts.INVOICE_IMPORT_WORKBOOK_INPUT_KIND
    with pytest.raises(ValueError, match="requires its preview digest"):
        intake_contracts.InvoiceImportStreamRequest(profile_id=_PROFILE, kind=InvoiceKind.RECEIVED, preview=False)
    for preview in (True, False):
        payload = intake_contracts.InvoiceImportStreamRequest(
            profile_id=_PROFILE, kind=InvoiceKind.RECEIVED, preview=preview, source_sha256="e" * 64
        )
        request = _wire(payload, definition_id)
        access = resolve_operation_access(registry=registry, request=request, context=context)
        assert access.policy.requires_all_periods
        assert (AccessAction.COMMIT in access.policy.actions) is not preview
        with pytest.raises(ProfileAccessRefusedError):
            resolve_operation_access(registry=registry, request=request, context=replace(context, profile_id=uuid4()))


def test_protected_workbook_preview_and_apply_use_exact_bytes_and_canonical_writer(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(
        ["counterparty_nif", "counterparty_name", "invoice_number", "SYNTHETIC-PRIVATE-HEADER", "taxable_base"]
    )
    issued_on = date(authority_operation.supported_filing_years().horizon, 5, 1)
    sheet.append(["B00010157", "SYNTHETIC-PRIVATE-NAME", "SYNTHETIC-PRIVATE-ID", issued_on, 100.25])
    with BytesIO() as data:
        workbook.save(data)
        raw = data.getvalue()
    source_sha256 = sha256_hex(raw)
    creation = in_memory_catalogue_creation_ports()
    definition_id = intake_contracts.INVOICE_IMPORT_STREAM_OPERATION_DEFINITION_ID

    for phase in ("preview", "substitution", "apply", "duplicate"):
        preview = phase == "preview"
        payload = intake_contracts.InvoiceImportStreamRequest(
            profile_id=_PROFILE,
            kind=InvoiceKind.RECEIVED,
            country="ES",
            preview=preview,
            source_sha256=None if preview else source_sha256,
            column_roles=(intake_contracts.InvoiceBookColumnRole(column_index=3, role=FieldRole.INVOICE_DATE),),
        )
        request = _wire(payload, definition_id)
        broker = EphemeralSecretBroker()
        observed_at = datetime.now(UTC)
        identity = OperationIdentity(
            operation_id="a" * 64, definition_id=definition_id, subject_ref=request.subject_ref
        )
        requirement = OperationSecretRequirement(
            identity=identity,
            interaction_id="b" * 64,
            revision=1,
            secret_kind=intake_contracts.INVOICE_IMPORT_WORKBOOK_INPUT_KIND,
            expires_at=observed_at + timedelta(minutes=1),
        )
        broker.submit(
            requirement, bytearray(raw if phase != "substitution" else raw + b"changed"), observed_at=observed_at
        )
        protected = BoundEphemeralSecretAccess(
            requirement=requirement, broker=broker, clock=lambda observed_at=observed_at: observed_at
        )
        context, _events, operands, fence = _context(request, authority_operation, ephemeral_secret=protected)

        def factory(
            *,
            profile_id: UUID,
            operation: PinnedAuthorityOperation,
            commit: InvoiceIntakeCommit,
            admit_provider: InvoiceIntakeProviderAdmission,
            fence: _Fence = fence,
            preview: bool = preview,
        ) -> InvoiceIntakePorts:
            def writer() -> CatalogueCreationPorts:
                assert not preview
                return replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, commit, fence))

            def mapper(_headers):
                pytest.fail("protected workbook reached the semantic reader")

            return InvoiceIntakePorts(profile_id, operation, writer, mapper, lambda: ())

        execution = InvoiceIntakeExecutor(factory).execute(request, context)
        if phase == "substitution":
            with pytest.raises(InvoiceValidationError, match="submitted digest"):
                asyncio.run(execution)
            assert operands.value is None
            assert not creation.invoice_repository.load().invoices and not creation.event_repository.load().events
            continue
        assert asyncio.run(execution) == "d" * 64
        assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
        projection = operands.value.projection
        assert isinstance(projection, intake_contracts.InvoiceImportProjection)
        assert projection.source_sha256 == source_sha256 and projection.preview is preview
        assert "SYNTHETIC-PRIVATE" not in projection.model_dump_json()
        if preview:
            assert projection.row_count == 1 and not projection.created and projection.columns[3].source == "operator"
            assert not creation.invoice_repository.load().invoices and not creation.event_repository.load().events
        else:
            assert projection.created == int(phase == "apply")
            assert projection.skipped_duplicate == int(phase == "duplicate")
            assert len(creation.invoice_repository.load().invoices) == len(creation.event_repository.load().events) == 1


def _unreadable_book_import(tmp_path: Path) -> OperationRequest[BaseModel]:
    path = tmp_path / "libro.csv"
    path.write_bytes(b"fecha_expedicion;nif_destinatario;base_imponible\n2026-05-01;B00010157;100,00\n")
    return _wire(
        intake_contracts.InvoiceImportRequest(
            profile_id=_PROFILE, kind=InvoiceKind.RECEIVED, source_path=str(path), country="ES"
        ),
        intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    )


def _mapper_factory(
    outcome: ColumnRoleReaderUnavailable | None,
) -> Callable[..., InvoiceIntakePorts]:
    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        def unavailable(*_args: object):
            pytest.fail("a book that was never read reached an outbound or storage capability")

        return InvoiceIntakePorts(profile_id, operation, unavailable, lambda _headers: outcome, lambda: ())

    return factory


def test_a_book_whose_column_reader_is_unavailable_refuses_with_the_reader_verdict(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verdict the reader probe returned reaches the operation error detail, and nothing was written."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    verdict = model_not_installed_verdict(ModelRole.COLUMN_ROLE_MAPPING)
    request = _unreadable_book_import(tmp_path)
    context, events, operands, _fence = _context(request, authority_operation)
    factory = _mapper_factory(ColumnRoleReaderUnavailable(precondition_verdict=verdict))

    with pytest.raises(LedgerImportReaderUnavailableError) as raised:
        asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))

    assert events.effects[-1] is OperationEffect.NONE and operands.value is None
    assert raised.value.terminal_precondition_verdict == verdict
    detail = build_operation_error_detail(raised.value)
    assert detail is not None
    assert detail.error_code == "REFUSED_LEDGER_IMPORT_READER"
    projected = detail.precondition_verdict()
    assert projected is not None and projected.action is None


def test_a_book_the_mapper_declined_still_refuses_for_its_missing_columns(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a mapper that answered and established nothing names no component."""
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    request = _unreadable_book_import(tmp_path)
    context, events, operands, _fence = _context(request, authority_operation)

    with pytest.raises(InvoiceValidationError) as raised:
        asyncio.run(InvoiceIntakeExecutor(_mapper_factory(None)).execute(request, context))

    assert not isinstance(raised.value, LedgerImportReaderUnavailableError)
    assert events.effects[-1] is OperationEffect.NONE and operands.value is None
    detail = build_operation_error_detail(raised.value)
    assert detail is not None
    assert detail.precondition_verdict() is None


@pytest.mark.parametrize("conflict", [True, False], ids=["atomic-cas-refusal", "uncertain-dispatch"])
def test_actual_save_failure_preserves_definitive_or_uncertain_effect(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch, conflict: bool
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    creation = in_memory_catalogue_creation_ports()
    request = _wire(_wizard(), intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID)
    context, events, operands, fence = _context(request, authority_operation)

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        return InvoiceIntakePorts(
            profile_id,
            operation,
            lambda: replace(
                creation,
                audit_commit=_PreparedFakeCommit(
                    creation.audit_commit, commit, fence, conflict=conflict, failure=not conflict
                ),
            ),
            lambda _headers: None,
            lambda: (),
        )

    with pytest.raises(InvoiceIntakeCommitConflictError if conflict else OSError):
        asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
    assert events.effects[-1] is (OperationEffect.NONE if conflict else OperationEffect.UNKNOWN)
    assert operands.value is None and len(creation.invoice_repository.load()) == 0


def test_worker_refuses_foreign_active_profile_before_any_capability(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(uuid4()))
    request = _wire(_wizard(), intake_contracts.INVOICE_WIZARD_OPERATION_DEFINITION_ID)
    context, events, operands, _fence = _context(request, authority_operation)

    def unused(**_kwargs: object) -> InvoiceIntakePorts:
        pytest.fail("foreign active profile reached canonical capabilities")

    with pytest.raises(ProfileAccessRefusedError):
        asyncio.run(InvoiceIntakeExecutor(unused).execute(request, context))
    assert not events.phases and not events.effects and operands.value is None


def test_correct_digest_header_only_source_keeps_zero_rows_and_no_write(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    source = b"counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base\n"
    path = tmp_path / "empty-book.csv"
    path.write_bytes(source)
    request = _wire(
        intake_contracts.InvoiceImportRequest(
            profile_id=_PROFILE,
            kind=InvoiceKind.RECEIVED,
            source_path=str(path),
            source_sha256=sha256_hex(source),
            country="ES",
        ),
        intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID,
    )
    context, events, operands, fence = _context(request, authority_operation)
    creation = in_memory_catalogue_creation_ports()

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        return InvoiceIntakePorts(
            profile_id,
            operation,
            lambda: replace(creation, audit_commit=_PreparedFakeCommit(creation.audit_commit, commit, fence)),
            lambda _headers: None,
            lambda: (),
        )

    asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
    assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
    assert isinstance(operands.value.projection, intake_contracts.InvoiceImportProjection)
    assert operands.value.projection.rows == 0 and operands.value.projection.created == 0
    assert events.effects[-1] is OperationEffect.NONE and OperationEffect.UNKNOWN not in events.effects
    assert len(creation.invoice_repository.load()) == 0


_RECIBIDAS = FIXTURES_DIR / "financial" / "tabular-dialects" / "libro_facturas_recibidas_2025_2026.csv"
_RECIBIDAS_ROLES = tuple(
    intake_contracts.InvoiceBookColumnRole(column_index=index, role=role)
    for index, role in (
        (0, FieldRole.INVOICE_DATE),
        (1, FieldRole.INVOICE_NUMBER),
        (2, FieldRole.COUNTERPARTY_NAME),
        (3, FieldRole.COUNTERPARTY_NIF),
        (4, FieldRole.UNMAPPED),
        (5, FieldRole.TAXABLE_BASE),
        (6, FieldRole.IVA_RATE),
        (7, FieldRole.UNMAPPED),
        (8, FieldRole.UNMAPPED),
        (9, FieldRole.NOTES),
    )
)
_IMPORT = intake_contracts.INVOICE_IMPORT_OPERATION_DEFINITION_ID


def _book_request(
    path: Path,
    *,
    roles: tuple[intake_contracts.InvoiceBookColumnRole, ...] | None = None,
    preview: bool = False,
    sha256: str | None = None,
) -> OperationRequest[BaseModel]:
    return _wire(
        intake_contracts.InvoiceImportRequest(
            profile_id=_PROFILE,
            kind=InvoiceKind.RECEIVED,
            source_path=str(path),
            source_sha256=sha256,
            country="ES",
            column_roles=roles,
            preview=preview,
        ),
        _IMPORT,
    )


def _run_book_import(
    request: OperationRequest[BaseModel],
    authority_operation: PinnedAuthorityOperation,
    *,
    mapper: InvoiceIntakeColumnMapper,
    creation: CatalogueCreationPorts | None = None,
    reached_storage: list[str] | None = None,
):
    """Run the real executor over ``request``; returns the context, events, operands and fence."""
    context, events, operands, fence = _context(request, authority_operation)
    ports_for_writes = creation if creation is not None else in_memory_catalogue_creation_ports()

    def factory(
        *,
        profile_id: UUID,
        operation: PinnedAuthorityOperation,
        commit: InvoiceIntakeCommit,
        admit_provider: InvoiceIntakeProviderAdmission,
    ) -> InvoiceIntakePorts:
        def creation_ports():
            if reached_storage is not None:
                reached_storage.append("creation")
            return replace(
                ports_for_writes, audit_commit=_PreparedFakeCommit(ports_for_writes.audit_commit, commit, fence)
            )

        return InvoiceIntakePorts(profile_id, operation, creation_ports, mapper, lambda: ())

    asyncio.run(InvoiceIntakeExecutor(factory).execute(request, context))
    return context, events, operands


def _book_projection(operands: _Operands) -> intake_contracts.InvoiceImportProjection:
    assert isinstance(operands.value, intake_contracts.InvoiceIntakeExecutionResult)
    assert isinstance(operands.value.projection, intake_contracts.InvoiceImportProjection)
    return operands.value.projection


def test_preview_with_the_reader_unavailable_reports_every_column_unmapped_and_writes_nothing(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    verdict = model_not_installed_verdict(ModelRole.COLUMN_ROLE_MAPPING)
    reached: list[str] = []
    creation = in_memory_catalogue_creation_ports()

    context, events, operands = _run_book_import(
        _book_request(_RECIBIDAS, preview=True),
        authority_operation,
        mapper=lambda _headers: ColumnRoleReaderUnavailable(precondition_verdict=verdict),
        creation=creation,
        reached_storage=reached,
    )

    projection = _book_projection(operands)
    assert projection.preview and projection.source_sha256 == sha256_hex(_RECIBIDAS.read_bytes())
    assert [column.header for column in projection.columns] == [
        "FECHA", "NUM_FACTURA", "PROVEEDOR", "NIF", "CATEGORIA", "BASE", "TIPO_IVA", "CUOTA_IVA", "TOTAL", "OBSERVACIONES",
    ]  # fmt: skip
    assert all(column.role is FieldRole.UNMAPPED and column.source == "unmapped" for column in projection.columns)
    assert projection.missing_fields == (
        "counterparty_name",
        "counterparty_nif",
        "invoice_date",
        "invoice_number",
        "taxable_base",
    )
    assert projection.row_count == 10 and projection.rows == 0 and projection.created == 0
    assert projection.reader_unavailable_verdict is not None
    assert projection.reader_unavailable_verdict.failed_condition_id == verdict.failed_condition_id
    required = {item.field for item in projection.assignable_roles if item.required}
    assert required == set(projection.missing_fields)
    assert {item.role for item in projection.assignable_roles} == set(BULK_IMPORT_FIELD_BY_ROLE)
    # Nothing was written and the storage capability was never even composed.
    assert (
        reached == [] and len(creation.invoice_repository.load()) == 0 and not creation.event_repository.load().events
    )
    assert events.effects and all(effect is OperationEffect.NONE for effect in events.effects)
    receipt = OperationTerminalReceipt(
        identity=context.identity,
        revision=1,
        condition=OperationTerminalCondition.SUCCEEDED,
        effect=OperationEffect.NONE,
        settled_at=datetime.now(UTC),
        result_ref="d" * 64,
    )
    assert project_invoice_intake_result(operands.value, receipt) == projection


def test_preview_with_canonical_headers_never_asks_the_model(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    path = tmp_path / "canonical.csv"
    path.write_bytes(
        b"counterparty_nif,counterparty_name,invoice_number,invoice_date,taxable_base,extra\n"
        b"B00010017,Supplier,BOOK-1,2026-05-01,100.00,x\n"
    )

    def must_not_ask(_headers):
        pytest.fail("a book written in the product's own names reached the mapping lane")

    _, _, operands = _run_book_import(_book_request(path, preview=True), authority_operation, mapper=must_not_ask)

    projection = _book_projection(operands)
    assert projection.missing_fields == () and projection.reader_unavailable_verdict is None
    assert [column.source for column in projection.columns] == ["exact"] * 5 + ["unmapped"]
    assert projection.unmapped_column_headers == ("extra",) and projection.row_count == 1


def test_apply_with_operator_roles_imports_the_recibidas_book_and_refuses_only_the_row_it_cannot_ground(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    creation = in_memory_catalogue_creation_ports()

    def must_not_ask(_headers):
        pytest.fail("the operator's roles supplied every required field")

    _, events, operands = _run_book_import(
        _book_request(_RECIBIDAS, roles=_RECIBIDAS_ROLES),
        authority_operation,
        mapper=must_not_ask,
        creation=creation,
    )

    projection = _book_projection(operands)
    assert not projection.preview and projection.rows == 10 and projection.created == 8
    assert projection.unmapped_column_headers == ("CATEGORIA", "CUOTA_IVA", "TOTAL")
    # The two refusals are the rows whose own NIF the importer cannot ground; the printed total is never read.
    assert [(row.row_number, row.field) for row in projection.refused] == [(10, "invoice"), (11, "invoice")]
    assert "must be exactly 9 characters" in projection.refused[0].reason
    assert "CIF checksum mismatch" in projection.refused[1].reason
    invoices = {invoice.invoice_number: invoice for invoice in creation.invoice_repository.load().invoices.values()}
    assert len(invoices) == 8 and "SIN-NUMERO" not in invoices and "INV-2026-77120" not in invoices
    first = invoices["IBL-2025-88170342"]
    # Comma decimals were read under the book's own convention, and the cuota is derived, not copied.
    assert (first.base_total, first.iva_total, first.grand_total) == (
        Decimal("360.55"),
        Decimal("75.72"),
        Decimal("436.27"),
    )
    assert first.notes == "Deducible 100%"
    assert events.effects[-1] is OperationEffect.PARTIAL


def test_changed_bytes_between_preview_and_apply_are_refused_before_any_write(
    tmp_path: Path, authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    path = tmp_path / "book.tsv"
    path.write_bytes(_RECIBIDAS.read_bytes())
    _, _, operands = _run_book_import(
        _book_request(path, roles=_RECIBIDAS_ROLES, preview=True), authority_operation, mapper=lambda _headers: None
    )
    previewed = _book_projection(operands).source_sha256
    path.write_bytes(path.read_bytes().replace(b"360,55", b"999,99"))
    creation = in_memory_catalogue_creation_ports()
    request = _book_request(path, roles=_RECIBIDAS_ROLES, sha256=previewed)

    with pytest.raises(InvoiceValidationError, match="differs from its submitted digest"):
        _run_book_import(request, authority_operation, mapper=lambda _headers: None, creation=creation)
    assert len(creation.invoice_repository.load()) == 0
    # The unchanged bytes still apply under the same digest.
    path.write_bytes(_RECIBIDAS.read_bytes())
    _, _, operands = _run_book_import(request, authority_operation, mapper=lambda _headers: None, creation=creation)
    assert _book_projection(operands).source_sha256 == previewed


def test_a_stated_column_beyond_the_file_is_refused_before_any_write(
    authority_operation: PinnedAuthorityOperation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_guard, "require_active_bucket_id", lambda: str(_PROFILE))
    creation = in_memory_catalogue_creation_ports()
    roles = (intake_contracts.InvoiceBookColumnRole(column_index=40, role=FieldRole.NOTES),)

    with pytest.raises(InvoiceValidationError, match="column 40 is not in the file"):
        _run_book_import(
            _book_request(_RECIBIDAS, roles=roles), authority_operation, mapper=lambda _h: None, creation=creation
        )
    assert len(creation.invoice_repository.load()) == 0


@pytest.mark.parametrize(
    "roles",
    [
        [
            {"column_index": 0, "role": FieldRole.NOTES},
            {"column_index": 1, "role": FieldRole.NOTES},
        ],
        [
            {"column_index": 0, "role": FieldRole.NOTES},
            {"column_index": 0, "role": FieldRole.INVOICE_DATE},
        ],
        [{"column_index": 0, "role": FieldRole.GRAND_TOTAL}],
        [{"column_index": -1, "role": FieldRole.NOTES}],
    ],
    ids=["role-twice", "column-twice", "role-the-importer-lacks", "negative-column"],
)
def test_the_request_refuses_role_assignments_the_importer_cannot_honour(
    tmp_path: Path, roles: list[dict[str, object]]
) -> None:
    with pytest.raises(ValueError):
        intake_contracts.InvoiceImportRequest.model_validate(
            {
                "profile_id": _PROFILE,
                "kind": InvoiceKind.RECEIVED,
                "source_path": str(tmp_path / "book.csv"),
                "column_roles": roles,
            }
        )


def test_a_preview_asks_for_read_access_only_and_an_import_still_asks_for_commit(
    authority_operation: PinnedAuthorityOperation, tmp_path: Path
) -> None:
    definition = intake_operation.build_invoice_import_definition(lambda **_kwargs: pytest.fail("unused"))
    registration = intake_operation.build_invoice_intake_registration(definition)
    registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))
    context = OperationAccessContext(
        profile_id=_PROFILE,
        destination_id=uuid4(),
        action=AccessAction.SUBMIT,
        frontend=OperationFrontendProjection.CLI,
        contract=registration.contract,
        published_authority=Availability.AVAILABLE,
        authority_operation=authority_operation,
    )
    for preview in (True, False):
        request = _book_request(tmp_path / "book.csv", preview=preview)
        access = resolve_operation_access(registry=registry, request=request, context=context)
        assert (AccessAction.COMMIT in access.policy.actions) is not preview
