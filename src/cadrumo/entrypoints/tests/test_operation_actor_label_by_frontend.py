"""An automation's execution records its session's label, and a person's execution records the label it sent.

The production registry and the real executors run over a stored profile with
a session host that answers for the frontend that admitted the invocation.
Each operation below stores who acted from a label the request carries, or
from a fixed runtime label where the request carries none, and for an
execution admitted on the external client frontend that label is the session's.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID

import pytest
from test_support.authority_operation import pinned_operation_for_tests

from ...adapters.persistence.profile.counterparty_establishment import build_counterparty_establishment_repository
from ...adapters.persistence.profile.modelo_reconciliation import ModeloReconciliationPersistence
from ...application.bucket_event_repository import bucket_event_history_repository
from ...application.inventory.registered_requests import (
    INVENTORY_CLOSING_AUTHORITY_RECORD_OPERATION_DEFINITION_ID,
    INVENTORY_CREATE_OPERATION_DEFINITION_ID,
    INVENTORY_MOVEMENT_ADD_OPERATION_DEFINITION_ID,
    INVENTORY_VALUATION_PREVIEW_OPERATION_DEFINITION_ID,
    InventoryClosingAuthorityRecordRequest,
)
from ...application.inventory.tests.registered_operation_conformance_support import (
    prepare_inventory_operation_conformance_case,
    read_inventory_operation_conformance_ledger,
)
from ...application.invoices.catalogue_add_contracts import InvoiceAddResult
from ...application.invoices.catalogue_update_operation import InvoiceUpdateResult
from ...application.ledger.counterparty_operation import LedgerCounterpartyRequest, LedgerCounterpartyResult
from ...application.ledger.link_operation import LedgerLinkOperationResult, LedgerLinkRequest
from ...application.ledger.operator_iva_contracts import LedgerOperatorIvaRequest, LedgerOperatorIvaResult
from ...application.ledger.unlink_operation import LedgerUnlinkRequest, LedgerUnlinkResult
from ...application.modelo.reconciliation_evidence_kind import ModeloReconciliationEvidenceKind
from ...application.modelo.reconciliation_import_operation import (
    MODELO_RECONCILIATION_IMPORT_OPERATION_DEFINITION_ID,
    ModeloReconciliationImportRequest,
)
from ...application.modelo.reconciliation_pull_operation import (
    MODELO_RECONCILIATION_PULL_OPERATION_DEFINITION_ID,
    ModeloReconciliationPullRequest,
)
from ...application.modelo.reconciliation_records import ModeloReconciliationRecord
from ...application.operations.execution_actor import OperationExecutionCaller, OperationExecutionCallerReader
from ...application.operations.models import OperationIdentity
from ...application.user_profile.access_contracts import SessionKind
from ...core.config import override_settings
from ...core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..adapter_composition_ports import build_inventory_service_ports
from . import modelo_operation_test_support
from . import registered_executor_case_support as conformance
from .ledger_frontend_parity_test_support import seed_row_a_rule_classified

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]

_EXTERNAL_CLIENT = OperationFrontendProjection.EXTERNAL_CLIENT
_CLI = OperationFrontendProjection.CLI
_SESSION_CLIENT = UUID("5aa00000-0000-4000-8000-0000000000dd")
_TYPED_ACTOR = "typed by the caller"
_AUTOMATION_LABEL = f"automation:external-client.attended.{_SESSION_CLIENT}"
_JUSTIFICANTE_FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "justificantes" / "130" / "2024-1T.pdf"
)
_FRONTENDS = pytest.mark.parametrize(
    ("frontend", "recorded"),
    [(_EXTERNAL_CLIENT, _AUTOMATION_LABEL), (_CLI, _TYPED_ACTOR)],
    ids=["external_client", "cli"],
)


def _session_host(definition_id: str, frontend: OperationFrontendProjection) -> OperationExecutionCallerReader:
    """What a session host answers for an invocation of ``definition_id`` it admitted on ``frontend``."""

    def read(identity: OperationIdentity) -> OperationExecutionCaller:
        assert identity.definition_id == definition_id
        return OperationExecutionCaller(frontend=frontend, session_kind=SessionKind.ATTENDED, client_id=_SESSION_CLIENT)

    return read


def _event_actors(profile_id: UUID, event_ids: tuple[str, ...]) -> set[str]:
    events = bucket_event_history_repository(bucket_id=str(profile_id)).load().events
    assert event_ids
    return {events[event_id].actor for event_id in event_ids}


@_FRONTENDS
def test_operator_iva_derivation_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The audit events of the derivation carry the label the executor derived, not the typed one."""
    definition_id = "ledger.classify.iva-derive"
    with (
        conformance.family_environment_for_operation(definition_id),
        conformance.conformance_operation_runtime(
            tmp_path / "runtime",
            cleanup=conformance.OperationRuntimeCloseWitness(),
            execution_caller_reader=_session_host(definition_id, frontend),
        ) as (driver, registry, profile_id),
    ):
        transaction_id = seed_row_a_rule_classified(profile_id, operation, description="synthetic row for a rule")
        request = LedgerOperatorIvaRequest(
            profile_id=profile_id, transaction_id=transaction_id, iva_category="domestic_general", actor=_TYPED_ACTOR
        )

        submitted, observed = asyncio.run(
            driver.run(
                definition_id=definition_id, subject_ref=profile_operation_subject(str(profile_id)), payload=request
            )
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        result = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id=definition_id,
            operation_id=submitted.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=LedgerOperatorIvaResult,
        )
        assert result.classification is not None
        assert _event_actors(profile_id, result.classification.bucket_event_ids) == {recorded}


@_FRONTENDS
def test_ledger_link_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The link's result and its audit event name the derived label, not the typed one."""
    definition_id = "ledger.link"
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, registry, profile_id):
        definition = {item.definition_id: item for item in registry.definitions}[definition_id]
        preparation = conformance.prepare_family_case(
            definition, profile_id=profile_id, tmp_path=tmp_path, operation=operation
        )
        assert preparation is not None
        assert isinstance(preparation.request, LedgerLinkRequest)
        request = preparation.request.model_copy(update={"actor": _TYPED_ACTOR})

        submitted, observed = asyncio.run(
            driver.run(definition_id=definition_id, subject_ref=preparation.subject_ref, payload=request)
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        result = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id=definition_id,
            operation_id=submitted.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=LedgerLinkOperationResult,
        )
        assert result.projection is not None
        assert result.projection.actor == recorded
        assert _event_actors(profile_id, result.projection.bucket_event_ids) == {recorded}


@_FRONTENDS
def test_ledger_unlink_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The unlink's result and its audit event name the derived label, not the typed one."""
    link_host = _session_host("ledger.link", frontend)
    unlink_host = _session_host("ledger.unlink", frontend)

    def session_host(identity: OperationIdentity) -> OperationExecutionCaller:
        return (link_host if identity.definition_id == "ledger.link" else unlink_host)(identity)

    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=session_host,
    ) as (driver, registry, profile_id):
        link_definition = {item.definition_id: item for item in registry.definitions}["ledger.link"]
        preparation = conformance.prepare_family_case(
            link_definition, profile_id=profile_id, tmp_path=tmp_path, operation=operation
        )
        assert preparation is not None
        assert isinstance(preparation.request, LedgerLinkRequest)
        linked_submission, linked = asyncio.run(
            driver.run(definition_id="ledger.link", subject_ref=preparation.subject_ref, payload=preparation.request)
        )
        assert linked.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        link = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id="ledger.link",
            operation_id=linked_submission.receipt.operation_id,
            terminal_revision=linked.projection.revision,
            projection_type=LedgerLinkOperationResult,
        )
        assert link.projection is not None
        request = LedgerUnlinkRequest(
            profile_id=profile_id,
            transaction_id=link.projection.transaction_id,
            invoice_id=link.invoice_id,
            expected_modified_at=link.projection.transaction.modified_at,
            expected_invoice_linked_transaction_ids=(link.projection.transaction_id,),
            actor=_TYPED_ACTOR,
        )

        submitted, observed = asyncio.run(
            driver.run(definition_id="ledger.unlink", subject_ref=preparation.subject_ref, payload=request)
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        result = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id="ledger.unlink",
            operation_id=submitted.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=LedgerUnlinkResult,
        )
        assert result.outcome == "unlinked"
        assert result.transaction is not None
        assert result.transaction.invoice_id is None
        assert result.actor == recorded
        assert _event_actors(profile_id, result.bucket_event_ids) == {recorded}


@_FRONTENDS
def test_counterparty_confirmation_records_the_session_label_for_an_automation(
    tmp_path: Path,
    frontend: OperationFrontendProjection,
    recorded: str,
    operation: PinnedAuthorityOperation,
) -> None:
    """The stored assertion names the label the executor derived, not the typed one."""
    definition_id = "ledger.counterparty"
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, registry, profile_id):
        request = LedgerCounterpartyRequest(
            profile_id=profile_id,
            action="confirm",
            tax_identifier="B00015016",
            territorial_scope="es_canarias",
            asserted_by=_TYPED_ACTOR,
            note="synthetic assertion",
        )

        submitted, observed = asyncio.run(
            driver.run(
                definition_id=definition_id,
                subject_ref=profile_operation_subject(str(profile_id)),
                payload=request,
            )
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        result = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id=definition_id,
            operation_id=submitted.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=LedgerCounterpartyResult,
        )
        assert result.facts is not None
        assert result.facts.asserted_by == recorded
        persisted = build_counterparty_establishment_repository(bucket_id=str(profile_id)).load(
            result.facts.counterparty_key, operation=operation
        )
        assert persisted is not None
        assert persisted.asserted_by == recorded


@_FRONTENDS
def test_inventory_closing_authority_records_the_session_label_for_an_automation(
    tmp_path: Path,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The stored decision, and so its fingerprint, carry the derived label."""
    definition_id = INVENTORY_CLOSING_AUTHORITY_RECORD_OPERATION_DEFINITION_ID
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, _registry, profile_id):
        case = prepare_inventory_operation_conformance_case(
            definition_id,
            profile_id,
            ports_factory=build_inventory_service_ports,
            operation=pinned_operation_for_tests(),
        )
        seeded = case.request
        assert isinstance(seeded, InventoryClosingAuthorityRecordRequest)
        decision = seeded.authority_record.decision.model_copy(update={"actor": _TYPED_ACTOR})
        request = seeded.model_copy(
            update={"authority_record": seeded.authority_record.model_copy(update={"decision": decision})}
        )

        _submitted, observed = asyncio.run(
            driver.run(
                definition_id=definition_id,
                subject_ref=profile_operation_subject(str(profile_id)),
                payload=request,
            )
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        ledger = read_inventory_operation_conformance_ledger(
            case, profile_id, ports_factory=build_inventory_service_ports, operation=pinned_operation_for_tests()
        )
        assert ledger.closing_authority_record is not None
        assert ledger.closing_authority_record.decision.actor == recorded


def _run_reconciliation(
    driver: conformance.ExecutionDriver,
    definition_id: str,
    profile_id: UUID,
    request: ModeloReconciliationImportRequest | ModeloReconciliationPullRequest,
) -> tuple[ModeloReconciliationRecord, ...]:
    """Submit the reconciliation, require it to update, and return the stored records afterwards."""
    _submitted, observed = asyncio.run(
        driver.run(
            definition_id=definition_id,
            subject_ref=profile_operation_subject(str(profile_id)),
            payload=request,
        )
    )
    records_after = tuple(ModeloReconciliationPersistence().iter_records())
    assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
    assert observed.projection.effect is OperationEffect.UPDATED
    return records_after


@_FRONTENDS
def test_reconciliation_import_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The stored reconciliation record names the label the executor derived."""
    definition_id = MODELO_RECONCILIATION_IMPORT_OPERATION_DEFINITION_ID
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, _registry, profile_id):
        with override_settings(cadrumo_active_profile=str(profile_id)):
            unit = modelo_operation_test_support.seeded_modelo_work_unit(profile_id, operation=operation)
            records_before = tuple(ModeloReconciliationPersistence().iter_records())
            request = ModeloReconciliationImportRequest(
                profile_id=profile_id,
                work_unit_id=unit.work_unit_id,
                source_kind=ModeloReconciliationEvidenceKind.JUSTIFICANTE,
                source_path=str(_JUSTIFICANTE_FIXTURE),
                actor=_TYPED_ACTOR,
            )

            records_after = _run_reconciliation(driver, definition_id, profile_id, request)

        assert len(records_after) == len(records_before) + 1
        assert records_after[-1].actor == recorded


@_FRONTENDS
def test_reconciliation_pull_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The stored reconciliation record of a captured receipt names the derived label."""
    definition_id = MODELO_RECONCILIATION_PULL_OPERATION_DEFINITION_ID
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, _registry, profile_id):
        with override_settings(cadrumo_active_profile=str(profile_id)):
            unit = modelo_operation_test_support.seeded_modelo_work_unit(profile_id, operation=operation)
            snapshot = modelo_operation_test_support.captured_justificante_snapshot(profile_id, unit)
            records_before = tuple(ModeloReconciliationPersistence().iter_records())
            request = ModeloReconciliationPullRequest(
                profile_id=profile_id,
                work_unit_id=unit.work_unit_id,
                snapshot_id=snapshot.snapshot_id,
                actor=_TYPED_ACTOR,
            )

            records_after = _run_reconciliation(driver, definition_id, profile_id, request)

        assert len(records_after) == len(records_before) + 1
        assert records_after[-1].actor == recorded


_PERSON_INVOICE_ACTOR = "runtime"
_INVOICE_FRONTENDS = pytest.mark.parametrize(
    ("frontend", "recorded"),
    [(_EXTERNAL_CLIENT, _AUTOMATION_LABEL), (_CLI, _PERSON_INVOICE_ACTOR)],
    ids=["external_client", "cli"],
)


def _assert_invoice_event_actor(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
    definition_id: str,
    result_type: type[InvoiceAddResult] | type[InvoiceUpdateResult],
) -> None:
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, registry, profile_id):
        definition = {item.definition_id: item for item in registry.definitions}[definition_id]
        submission = conformance.seeded_conformance_operation_submission(
            definition, profile_id=profile_id, tmp_path=tmp_path, operation=operation
        )

        submitted, observed = asyncio.run(
            driver.run(definition_id=definition_id, subject_ref=submission.subject_ref, payload=submission.payload)
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        result = conformance.resolve_result_projection(
            driver,
            registry,
            definition_id=definition_id,
            operation_id=submitted.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=result_type,
        )
        assert isinstance(result, result_type)
        assert _event_actors(profile_id, result.bucket_event_ids) == {recorded}


@_INVOICE_FRONTENDS
def test_invoice_add_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The creation event of an added invoice names the derived label; a person's frontend keeps its own."""
    _assert_invoice_event_actor(tmp_path, operation, frontend, recorded, "ledger.invoice.add", InvoiceAddResult)


@_INVOICE_FRONTENDS
def test_invoice_update_records_the_session_label_for_an_automation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """The correction event of an updated invoice names the derived label; a person's frontend keeps its own."""
    _assert_invoice_event_actor(tmp_path, operation, frontend, recorded, "ledger.invoice.update", InvoiceUpdateResult)


@pytest.mark.parametrize(
    "definition_id",
    [
        INVENTORY_CREATE_OPERATION_DEFINITION_ID,
        INVENTORY_MOVEMENT_ADD_OPERATION_DEFINITION_ID,
        INVENTORY_VALUATION_PREVIEW_OPERATION_DEFINITION_ID,
    ],
)
@pytest.mark.parametrize(
    ("frontend", "recorded"),
    [(_EXTERNAL_CLIENT, _AUTOMATION_LABEL), (_CLI, "runtime")],
    ids=["external_client", "cli"],
)
def test_inventory_writes_without_a_typed_label_record_the_session_for_an_automation_and_the_runtime_otherwise(
    tmp_path: Path,
    definition_id: str,
    frontend: OperationFrontendProjection,
    recorded: str,
) -> None:
    """These requests carry no label, so the person's frontends keep the fixed runtime label."""
    with conformance.conformance_operation_runtime(
        tmp_path / "runtime",
        cleanup=conformance.OperationRuntimeCloseWitness(),
        execution_caller_reader=_session_host(definition_id, frontend),
    ) as (driver, _registry, profile_id):
        case = prepare_inventory_operation_conformance_case(
            definition_id,
            profile_id,
            ports_factory=build_inventory_service_ports,
            operation=pinned_operation_for_tests(),
        )
        history = bucket_event_history_repository(bucket_id=str(profile_id))
        before = set(history.load().events)

        _submitted, observed = asyncio.run(
            driver.run(
                definition_id=definition_id,
                subject_ref=profile_operation_subject(str(profile_id)),
                payload=case.request,
            )
        )

        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        appended = [event for event_id, event in history.load().events.items() if event_id not in before]
        assert appended
        assert {event.actor for event in appended} == {recorded}
