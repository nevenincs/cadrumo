"""Composed durable lifecycle proofs for the production censo executor."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_support.authority_operation import pinned_operation_for_tests

from cadrumo.adapters.outbound.aeat.browser.factory import default_browser_session_factory
from cadrumo.adapters.outbound.aeat.sede.censal_datos import fetch_censal_datos
from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.custody.capsule import load_committed_profile_password_material
from cadrumo.adapters.persistence.storage.custody.kdf_supervision import unlock_profile_custody
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_profile_storage_root
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.application.operations.frontend_projection import OperationReviewProjectionReferenceV1
from cadrumo.application.operations.frontend_requests import (
    OperationResultProjectionRequestV1,
    OperationResultProjectionSuccessV1,
    OperationReviewProjectionRequestV1,
    OperationReviewProjectionSuccessV1,
)
from cadrumo.application.operations.interactions import (
    OperationApplyResponse,
    OperationPendingInteraction,
    OperationRejectResponse,
)
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.operation_definition import OperationDefinition, OperationExecutorFactory
from cadrumo.application.operations.persistence.events import OperationPhaseEvent
from cadrumo.application.operations.projection_services import (
    OperationResultProjectionService,
    OperationReviewProjectionService,
)
from cadrumo.application.operations.registry import OperationRegistry, operation_public_schema_reference
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.capsule_record import ProfileRecordSession, ProfileRecordStore
from cadrumo.application.user_profile.censal_observation import (
    CensalObservation,
    CensalObservationAddress,
    CensalObservationIdentity,
)
from cadrumo.application.user_profile.censal_operation import (
    CENSAL_PHASE_CLAVE_DEVICE_WAIT,
    CENSAL_PHASE_PREFLIGHT,
    CENSAL_PHASE_REMOTE_READ,
    CENSAL_PHASE_SETTLEMENT,
    CENSAL_REVIEW_PROJECTION_SCHEMA_BINDING,
    CENSAL_REVIEW_RESPONSE_SCHEMA_BINDING,
    CensalFieldIntent,
    CensalOperationExecutor,
    CensalOperationOutcome,
    CensalOperationRequest,
    CensalOperationResult,
    CensalProfileBaseline,
    CensalReviewedOperand,
    CensalReviewProjectionV1,
    CensalStoredObservationReference,
    build_censal_operation_definition,
    build_censal_operation_registration,
    build_censal_operation_request,
)
from cadrumo.application.user_profile.censo_sync import CENSO_SOURCE_TAG
from cadrumo.application.user_profile.cotejo_apply import CensoDivergence, apply_cotejo, open_censo_divergences
from cadrumo.application.user_profile.custody_ports import profile_custody_secure_object_repository
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.registration import register_profile_with_credentials
from cadrumo.core.config import override_settings
from cadrumo.core.operations import OperationEffect, OperationLifecycle, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.calculations.registry.governed_fact_scope import governed_facts_in_scope
from cadrumo.domain.user_profile.values import UserProfileFact
from cadrumo.tests.aeat_literal_fixtures import aeat_url

from .....application.user_profile.tests.censal_intent_support import censal_field_intents
from .....application.user_profile.tests.record_session_scope import bound_profile_record_session
from .supervision_support import run_to_settlement

OPERATOR_SCOPE_PORTS = build_operator_scope_ports()


pytestmark = [pytest.mark.integration, pytest.mark.hex_application, pytest.mark.usefixtures("operation")]

NOW = datetime(2026, 8, 24, 18, tzinfo=UTC)
_CREDENTIAL_INPUT = "censal-operation-executor-passphrase"
RESPONSE_TOKEN = "a" * 64


def _test_censal_operation_definition() -> OperationDefinition:
    return build_censal_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=default_browser_session_factory,
        operator_scope_ports=OPERATOR_SCOPE_PORTS,
        censal_fetch_port=fetch_censal_datos,
        provider_preflight=lambda _profile_id, _operation: None,
    )


def censal_test_operation_definition_id() -> str:
    return _test_censal_operation_definition().definition_id


@contextmanager
def subject(tmp_path: Path) -> Generator[tuple[str, SecureObjectRepository, ProfileRecordSession]]:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with isolated_profile_storage_root(tmp_path=tmp_path) as root:
        outcome = register_profile_with_credentials(
            label="Censal operation executor",
            passphrase=_CREDENTIAL_INPUT,
            facts=(UserProfileFact(path="identity.tax_id", value="12345678Z"),),
            profile_create_context=_profile_create_context_for_test,
            profile_decode_context=_profile_decode_context_for_test,
            authority=pinned_operation_for_tests(),
        )
        material = load_committed_profile_password_material(UUID(outcome.profile_id), root=root)
        unlocked = unlock_profile_custody(material.envelope, _CREDENTIAL_INPUT, sentinel=material.sentinel)
        session = ProfileRecordSession.from_envelope(
            envelope=material.envelope, dek=unlocked.dek, profile_decode_context=_profile_decode_context_for_test
        )
        try:
            with (
                bound_profile_record_session(session),
                override_settings(cadrumo_active_profile=outcome.profile_id),
                profile_custody_secure_object_repository(
                    profile_id=session.profile_id,
                    dek=session.encryption_key(),
                    root=root,
                ) as objects,
            ):
                assert isinstance(objects, SecureObjectRepository)
                yield outcome.profile_id, objects, session
        finally:
            session.close()


def observation() -> CensalObservation:
    return CensalObservation(
        identity=CensalObservationIdentity(nif="12345678Z"),
        domicilio_fiscal=CensalObservationAddress(
            tipo_via="CALLE",
            nombre_via="Mayor",
            numero_casa="7",
            codigo_postal="28013",
            referencia_catastral="1234567VK4713C0001AB",
        ),
        domicilio_notificacion=CensalObservationAddress(),
        captured_at=NOW,
        source_url=aeat_url("sede", "/censo/consulta"),
    )


def censal_request_payload(profile_id: str) -> CensalOperationRequest:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    record = ProfileRecordRepository.for_current_session(
        profile_id, profile_decode_context=_profile_decode_context_for_test
    ).load(profile_id)
    return CensalOperationRequest(
        baseline=CensalProfileBaseline.from_record(record),
        field_intents=censal_field_intents(default=CensalFieldIntent.ADOPT),
    )


def scoped_authority_operation() -> PinnedAuthorityOperation:
    """Return the session lease this module runs under; the executor reads it."""
    scoped = governed_facts_in_scope()
    assert isinstance(scoped, PinnedAuthorityOperation), "censal executor tests run under the authority lease"
    return scoped


def censal_supervisor(
    *,
    root: Path,
    objects: SecureObjectRepository,
    executor: CensalOperationExecutor,
    owner: str,
    token: str,
    now: datetime = NOW,
) -> OperationSupervisor:
    operands = operation_secure_reference_repository(objects=objects)
    definition = _test_censal_operation_definition().model_copy(
        update={
            "executor_factory": OperationExecutorFactory(
                request_type=CensalOperationRequest,
                executor_type=CensalOperationExecutor,
                build=lambda: executor,
            )
        }
    )
    journal = OperationJournalRepository(storage_root=root)
    return OperationSupervisor(
        authority_operation=scoped_authority_operation(),
        registry=OperationRegistry(
            definitions=(definition,),
            public_registrations=(build_censal_operation_registration(definition),),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operands,
        owner_id=owner,
        lease_token_factory=lambda: token,
        clock=lambda: now,
        lease_duration=timedelta(minutes=1),
        execution_timeout=timedelta(minutes=5),
        cleanup_timeout=timedelta(minutes=1),
        response_token_factory=lambda: RESPONSE_TOKEN,
    )


async def wait_for_phase(supervisor: OperationSupervisor, operation_id: str, phase: str):
    # The continuation commits through real journal and custody I/O, so the
    # wait is bounded by time rather than by a count of scheduler turns.
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        snapshot = await supervisor.inspect(operation_id)
        if snapshot.phase_code == phase or snapshot.lifecycle is OperationLifecycle.TERMINAL:
            return snapshot
        await asyncio.sleep(0.01)
    raise AssertionError(f"operation did not reach {phase}")


async def start(supervisor: OperationSupervisor, operation_id: str):
    return await run_to_settlement(supervisor, operation_id)


async def apply_pending(
    supervisor: OperationSupervisor,
    operation_id: str,
    pending: OperationPendingInteraction,
    *,
    responded_at: datetime = NOW,
) -> None:
    """Answer the pending review with an apply response that echoes its digests."""
    assert pending.baseline_digest is not None
    assert pending.proposed_effect_digest is not None
    await supervisor.respond(
        OperationApplyResponse(
            interaction_id=pending.request.interaction_id,
            operation_id=operation_id,
            revision=pending.request.revision,
            response_token=RESPONSE_TOKEN,
            continuation_digest=pending.request.continuation_digest,
            reviewed_proposal_digest=pending.reviewed_proposal_digest,
            actor_ref="operator:integration",
            responded_at=responded_at,
            baseline_digest=pending.baseline_digest,
            proposed_effect_digest=pending.proposed_effect_digest,
        )
    )


async def resolved_result(
    supervisor: OperationSupervisor,
    *,
    root: Path,
    objects: SecureObjectRepository,
    operation_id: str,
) -> CensalOperationResult:
    terminal = await supervisor.await_terminal(operation_id)
    contract = supervisor.registry.lookup_public_contract(censal_test_operation_definition_id())
    assert contract.result_schema is not None
    released = await OperationResultProjectionService(
        reader=OperationJournalRepository(storage_root=root),
        registry=supervisor.registry,
        operands=operation_secure_reference_repository(objects=objects),
    ).resolve(
        OperationResultProjectionRequestV1(
            operation_id=operation_id,
            terminal_revision=terminal.revision,
            definition_contract_digest=contract.definition_contract_digest,
            result_schema=contract.result_schema,
        ),
        CensalOperationResult,
    )
    assert isinstance(released, OperationResultProjectionSuccessV1)
    assert isinstance(released.projection, CensalOperationResult)
    assert released.result_schema == contract.result_schema
    assert released.definition_contract_digest == contract.definition_contract_digest
    return released.projection


def test_censal_executor_acquires_once_recovers_review_and_applies_exact_operand(tmp_path: Path) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    acquisitions = 0

    async def acquire() -> CensalObservation:
        nonlocal acquisitions
        acquisitions += 1
        return observation()

    with subject(tmp_path) as (profile_id, objects, _session):
        durable_root = tmp_path / "operations"
        executor = CensalOperationExecutor(
            certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
            browser_session_factory=default_browser_session_factory,
            operator_scope_ports=OPERATOR_SCOPE_PORTS,
            censal_fetch_port=fetch_censal_datos,
            provider_preflight=lambda _profile_id, _operation: None,
            acquire=acquire,
        )
        owner = censal_supervisor(
            root=durable_root,
            objects=objects,
            executor=executor,
            owner="1" * 64,
            token="2" * 64,
        )
        request = OperationRequest(
            definition_id=censal_test_operation_definition_id(),
            subject_ref=profile_id,
            payload=censal_request_payload(profile_id),
        )
        assert "response_token" not in request.payload.model_dump()

        async def run() -> None:
            operation_id = await owner.submit(request, operation_id="3" * 64)
            waiting = await start(owner, operation_id)
            assert waiting.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert waiting.effect is OperationEffect.NONE
            pending = waiting.pending_interaction
            assert pending is not None
            assert pending.request.revision == waiting.revision
            assert pending.request.response_schema_ref == operation_public_schema_reference(
                CENSAL_REVIEW_RESPONSE_SCHEMA_BINDING.identity
            )
            assert acquisitions == 1

            recovery = censal_supervisor(
                root=durable_root,
                objects=objects,
                executor=executor,
                owner="4" * 64,
                token="5" * 64,
                now=NOW + timedelta(minutes=2),
            )
            recovered = await recovery.reconcile(operation_id)
            assert recovered.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert acquisitions == 1
            recovered_pending = recovered.pending_interaction
            assert recovered_pending is not None
            assert recovered_pending.baseline_digest is not None
            assert recovered_pending.proposed_effect_digest is not None
            review = await OperationReviewProjectionService(
                reader=OperationJournalRepository(storage_root=durable_root),
                registry=recovery.registry,
                operands=operation_secure_reference_repository(objects=objects),
                clock=lambda: NOW + timedelta(minutes=2),
            ).resolve(
                OperationReviewProjectionRequestV1(
                    reference=OperationReviewProjectionReferenceV1(
                        operation_id=operation_id,
                        interaction_id=recovered_pending.request.interaction_id,
                        revision=recovered_pending.request.revision,
                        review_projection_schema=CENSAL_REVIEW_PROJECTION_SCHEMA_BINDING.identity,
                        definition_contract_digest=recovery.registry.lookup_public_contract(
                            censal_test_operation_definition_id()
                        ).definition_contract_digest,
                        expires_at=recovered_pending.request.expires_at,
                    )
                ),
                CensalReviewProjectionV1,
            )
            assert isinstance(review, OperationReviewProjectionSuccessV1)
            assert review.projection.reviewed_proposal_digest == recovered_pending.reviewed_proposal_digest

            await apply_pending(recovery, operation_id, recovered_pending, responded_at=NOW + timedelta(minutes=2))
            applied = await wait_for_phase(recovery, operation_id, CENSAL_PHASE_SETTLEMENT)
            assert applied.effect is OperationEffect.UPDATED
            assert acquisitions == 1
            result = await resolved_result(recovery, root=durable_root, objects=objects, operation_id=operation_id)
            assert result == CensalOperationResult(
                outcome=CensalOperationOutcome.APPLIED,
                reviewed_proposal_digest=recovered_pending.reviewed_proposal_digest,
            )

        asyncio.run(run())
        assert all(
            RESPONSE_TOKEN.encode() not in path.read_bytes() for path in durable_root.rglob("*") if path.is_file()
        )
        record = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert record.record_revision == request.payload.baseline.record_revision + 1


def test_censal_executor_rejects_none_and_post_commit_failure_stays_unknown(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()

    async def acquire() -> CensalObservation:
        return observation()

    with subject(tmp_path) as (profile_id, objects, session):
        durable_root = tmp_path / "operations"
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)

        async def reject_run() -> None:
            supervisor = censal_supervisor(
                root=durable_root,
                objects=objects,
                executor=CensalOperationExecutor(
                    certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=OPERATOR_SCOPE_PORTS,
                    censal_fetch_port=fetch_censal_datos,
                    provider_preflight=lambda _profile_id, _operation: None,
                    acquire=acquire,
                ),
                owner="6" * 64,
                token="7" * 64,
            )
            request = OperationRequest(
                definition_id=censal_test_operation_definition_id(),
                subject_ref=profile_id,
                payload=censal_request_payload(profile_id),
            )
            operation_id = await supervisor.submit(request, operation_id="8" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await supervisor.respond(
                OperationRejectResponse(
                    interaction_id=pending.request.interaction_id,
                    operation_id=operation_id,
                    revision=pending.request.revision,
                    response_token=RESPONSE_TOKEN,
                    continuation_digest=pending.request.continuation_digest,
                    reviewed_proposal_digest=pending.reviewed_proposal_digest,
                    actor_ref="operator:integration",
                    responded_at=NOW,
                )
            )
            # Awaiting the terminal state, not the settlement phase: returning at
            # the phase tore the loop down while the rejection was still being
            # journalled, which left the outcome to scheduling.
            rejected = await supervisor.await_terminal(operation_id)
            assert rejected.phase_code == CENSAL_PHASE_SETTLEMENT
            assert rejected.terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert rejected.effect is OperationEffect.NONE
            assert rejected.terminal_receipt is not None
            assert rejected.terminal_receipt.result_ref is not None
            result = await resolved_result(supervisor, root=durable_root, objects=objects, operation_id=operation_id)
            assert result == CensalOperationResult(
                outcome=CensalOperationOutcome.REJECTED,
                reviewed_proposal_digest=pending.reviewed_proposal_digest,
            )

        asyncio.run(reject_run())
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )

        history_before_race = ProfileRecordStore(session=session).history()

        def competing_write_then_stale(operand: CensalReviewedOperand) -> None:
            apply_cotejo(
                None,
                adopted=(),
                divergences=(),
                profile_decode_context=_profile_decode_context_for_test,
                authority=operation,
            )
            apply_cotejo(
                None,
                reviewed_proposal=operand,
                profile_decode_context=_profile_decode_context_for_test,
                authority=operation,
            )

        async def stale_race_run() -> None:
            supervisor = censal_supervisor(
                root=tmp_path / "stale-race-operations",
                objects=objects,
                executor=CensalOperationExecutor(
                    certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=OPERATOR_SCOPE_PORTS,
                    censal_fetch_port=fetch_censal_datos,
                    provider_preflight=lambda _profile_id, _operation: None,
                    acquire=acquire,
                    apply=competing_write_then_stale,
                ),
                owner="d" * 64,
                token="e" * 64,
            )
            request = OperationRequest(
                definition_id=censal_test_operation_definition_id(),
                subject_ref=profile_id,
                payload=censal_request_payload(profile_id),
            )
            operation_id = await supervisor.submit(request, operation_id="f" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await apply_pending(supervisor, operation_id, pending)
            terminal = await supervisor.await_terminal(operation_id)
            assert terminal.terminal_condition is OperationTerminalCondition.REFUSED
            assert terminal.terminal_receipt is not None
            assert terminal.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
            assert terminal.effect is OperationEffect.NONE

        asyncio.run(stale_race_run())
        after_race = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_after_race = ProfileRecordStore(session=session).history()
        assert after_race.record_revision == before.record_revision + 1
        assert len(history_after_race) == len(history_before_race) + 1

        def commit_then_fail(operand: CensalReviewedOperand) -> None:
            apply_cotejo(
                None,
                reviewed_proposal=operand,
                profile_decode_context=_profile_decode_context_for_test,
                authority=operation,
            )
            raise RuntimeError("synthetic repository acknowledgement loss")

        async def ambiguous_run() -> None:
            supervisor = censal_supervisor(
                root=tmp_path / "ambiguous-operations",
                objects=objects,
                executor=CensalOperationExecutor(
                    certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=OPERATOR_SCOPE_PORTS,
                    censal_fetch_port=fetch_censal_datos,
                    provider_preflight=lambda _profile_id, _operation: None,
                    acquire=acquire,
                    apply=commit_then_fail,
                ),
                owner="9" * 64,
                token="b" * 64,
            )
            request = OperationRequest(
                definition_id=censal_test_operation_definition_id(),
                subject_ref=profile_id,
                payload=censal_request_payload(profile_id),
            )
            operation_id = await supervisor.submit(request, operation_id="c" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await apply_pending(supervisor, operation_id, pending)
            terminal = await supervisor.await_terminal(operation_id)
            assert terminal.terminal_condition is OperationTerminalCondition.FAILED
            assert terminal.effect is OperationEffect.UNKNOWN

        asyncio.run(ambiguous_run())
        after = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert after.record_revision == before.record_revision + 2


def test_censal_executor_cancellation_before_irreversible_entry_keeps_none_and_writes_nothing(
    tmp_path: Path,
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    reached_boundary = asyncio.Event()
    release_boundary = asyncio.Event()

    async def acquire() -> CensalObservation:
        return observation()

    async def hold_before_entry() -> None:
        reached_boundary.set()
        await release_boundary.wait()

    with subject(tmp_path) as (profile_id, objects, session):
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        history_before = ProfileRecordStore(session=session).history()
        supervisor = censal_supervisor(
            root=tmp_path / "cancel-race-operations",
            objects=objects,
            executor=CensalOperationExecutor(
                certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
                browser_session_factory=default_browser_session_factory,
                operator_scope_ports=OPERATOR_SCOPE_PORTS,
                censal_fetch_port=fetch_censal_datos,
                provider_preflight=lambda _profile_id, _operation: None,
                acquire=acquire,
                before_irreversible_section=hold_before_entry,
            ),
            owner="1" * 64,
            token="2" * 64,
        )
        request = OperationRequest(
            definition_id=censal_test_operation_definition_id(),
            subject_ref=profile_id,
            payload=censal_request_payload(profile_id),
        )

        async def run() -> None:
            operation_id = await supervisor.submit(request, operation_id="3" * 64)
            waiting = await start(supervisor, operation_id)
            pending = waiting.pending_interaction
            assert pending is not None
            await apply_pending(supervisor, operation_id, pending)
            await reached_boundary.wait()
            requested = await supervisor.request_cancel(operation_id)
            assert requested.effect is OperationEffect.NONE
            release_boundary.set()
            deadline = asyncio.get_running_loop().time() + 10
            while asyncio.get_running_loop().time() < deadline:
                stopped = await supervisor.inspect(operation_id)
                if stopped.cancellation_acknowledged_at is not None:
                    assert stopped.effect is OperationEffect.NONE
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("censo executor did not acknowledge pre-entry cancellation")

        asyncio.run(run())
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )
        assert ProfileRecordStore(session=session).history() == history_before


def _stored_executor(
    reader,
    calls: list[str],
) -> CensalOperationExecutor:
    """An executor whose live paths record any use, so a stored review proves it made none."""

    async def acquire() -> CensalObservation:
        calls.append("acquire")
        return observation()

    def preflight(_profile_id: UUID, _operation: PinnedAuthorityOperation) -> None:
        calls.append("preflight")

    return CensalOperationExecutor(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=default_browser_session_factory,
        operator_scope_ports=OPERATOR_SCOPE_PORTS,
        censal_fetch_port=fetch_censal_datos,
        provider_preflight=preflight,
        acquire=acquire,
        observation_reader=reader,
    )


def _stored_request(
    profile_id: str, captured_at: datetime, *, preserve: str | None = None
) -> OperationRequest[CensalOperationRequest]:
    payload = censal_request_payload(profile_id).model_copy(
        update={
            "field_intents": censal_field_intents(
                {preserve: CensalFieldIntent.PRESERVE} if preserve is not None else None,
                default=CensalFieldIntent.ADOPT,
            ),
            "stored_observation": CensalStoredObservationReference(captured_at=captured_at),
        }
    )
    return OperationRequest(
        definition_id=censal_test_operation_definition_id(), subject_ref=profile_id, payload=payload
    )


def test_stored_observation_review_reuses_the_read_and_records_preserved_fields_as_divergences(
    tmp_path: Path,
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    calls: list[str] = []

    async def reader(_profile_id: UUID) -> CensalObservation | None:
        calls.append("read")
        return observation()

    with subject(tmp_path) as (profile_id, objects, _session):
        durable_root = tmp_path / "operations"
        supervisor = censal_supervisor(
            root=durable_root,
            objects=objects,
            executor=_stored_executor(reader, calls),
            owner="1" * 64,
            token="2" * 64,
        )

        async def run() -> None:
            operation_id = await supervisor.submit(
                _stored_request(profile_id, NOW, preserve="contact.postcode"), operation_id="3" * 64
            )
            waiting = await start(supervisor, operation_id)
            assert waiting.lifecycle is OperationLifecycle.WAITING_FOR_INTERACTION
            assert waiting.effect is OperationEffect.NONE
            pending = waiting.pending_interaction
            assert pending is not None
            events = (await supervisor.replay(operation_id, 0, limit=50)).events
            phases = [event.phase_code for event in events if isinstance(event, OperationPhaseEvent)]
            assert CENSAL_PHASE_PREFLIGHT in phases
            assert CENSAL_PHASE_CLAVE_DEVICE_WAIT not in phases
            assert CENSAL_PHASE_REMOTE_READ not in phases
            await apply_pending(supervisor, operation_id, pending)
            applied = await supervisor.await_terminal(operation_id)
            assert applied.terminal_condition is OperationTerminalCondition.SUCCEEDED
            assert applied.effect is OperationEffect.UPDATED

        asyncio.run(run())
        assert calls == ["read"]
        record = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        assert [divergence.axis for divergence in open_censo_divergences(record)] == ["contact.postcode"]


@pytest.mark.parametrize("stored", ["missing", "different-capture", "no-reader"])
def test_stored_observation_review_refuses_without_effect_when_the_named_capture_is_not_stored(
    tmp_path: Path, stored: str
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    calls: list[str] = []

    async def reader(_profile_id: UUID) -> CensalObservation | None:
        if stored == "missing":
            return None
        return observation().model_copy(update={"captured_at": NOW + timedelta(minutes=1)})

    with subject(tmp_path) as (profile_id, objects, _session):
        before = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        ).load(profile_id)
        supervisor = censal_supervisor(
            root=tmp_path / "operations",
            objects=objects,
            executor=_stored_executor(None if stored == "no-reader" else reader, calls),
            owner="1" * 64,
            token="2" * 64,
        )

        async def run() -> None:
            operation_id = await supervisor.submit(_stored_request(profile_id, NOW), operation_id="3" * 64)
            await start(supervisor, operation_id)
            terminal = await supervisor.await_terminal(operation_id)
            assert terminal.terminal_condition is OperationTerminalCondition.FAILED
            assert terminal.effect is OperationEffect.NONE
            assert terminal.pending_interaction is None

        asyncio.run(run())
        assert calls == []
        assert (
            ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=_profile_decode_context_for_test
            ).load(profile_id)
            == before
        )


def test_default_review_request_preserves_a_path_with_an_open_divergence(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with subject(tmp_path) as (profile_id, _objects, _session):
        repository = ProfileRecordRepository.for_current_session(
            profile_id, profile_decode_context=_profile_decode_context_for_test
        )
        unset = {
            item.path: item.intent for item in build_censal_operation_request(repository.load(profile_id)).field_intents
        }
        assert unset["contact.postcode"] is CensalFieldIntent.ADOPT
        apply_cotejo(
            None,
            adopted=(),
            divergences=(CensoDivergence(axis="contact.postcode", artefact_value="28013", source=CENSO_SOURCE_TAG),),
            profile_decode_context=_profile_decode_context_for_test,
            authority=operation,
        )
        decided = {
            item.path: item.intent for item in build_censal_operation_request(repository.load(profile_id)).field_intents
        }
        assert decided["contact.postcode"] is CensalFieldIntent.PRESERVE
        assert decided["contact.fiscal_address"] is CensalFieldIntent.ADOPT


def test_stored_observation_reference_round_trips_and_refuses_a_naive_instant(tmp_path: Path) -> None:
    _profile_create_context_for_test, _profile_decode_context_for_test = profile_authority_contexts()
    with subject(tmp_path) as (profile_id, _objects, _session):
        live = censal_request_payload(profile_id)
        assert live.stored_observation is None
        assert CensalOperationRequest.model_validate_json(live.model_dump_json()) == live
        stored = live.model_copy(update={"stored_observation": CensalStoredObservationReference(captured_at=NOW)})
        restored = CensalOperationRequest.model_validate_json(stored.model_dump_json())
        assert restored == stored
        assert '"stored_observation":{"captured_at":"2026-08-24T18:00:00Z"}' in stored.model_dump_json()
    with pytest.raises(ValidationError):
        CensalStoredObservationReference.model_validate_json('{"captured_at":"2026-08-24T18:00:00"}')
    with pytest.raises(ValidationError):
        CensalStoredObservationReference.model_validate_json('{"captured_at":"2026-08-24T18:00:00+02:00"}')
