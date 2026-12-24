"""Real-supervisor acceptance for exact-profile censal preview."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.application.auth.tests.certificate_secret_fakes import InMemoryCertificateSecretBackendFactory
from cadrumo.application.live.tests.unopened_live_ports import (
    unopened_browser_session_factory,
    unopened_censal_fetch,
)
from cadrumo.application.operations.access_resolution import resolve_operation_access
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.user_profile.capsule_record import ProfileRecordStore
from cadrumo.application.user_profile.censal_operation import CensalProfileBaseline
from cadrumo.application.user_profile.censal_prepare_operation import (
    CENSAL_PREPARE_OPERATION_DEFINITION_ID,
    CensalPrepareOperationProjection,
    CensalPrepareOperationRequest,
    CensalStoredObservationState,
    build_censal_prepare_operation_definition,
    build_censal_prepare_operation_registration,
)
from cadrumo.application.user_profile.censal_preview_operation import (
    CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
    CensalPreviewOperationRequest,
    CensalPreviewOperationResult,
    build_censal_preview_operation_definition,
    build_censal_preview_operation_registration,
)
from cadrumo.application.user_profile.censal_readback import read_latest_censal_observation
from cadrumo.application.user_profile.censo_sync import CENSO_SOURCE_TAG
from cadrumo.application.user_profile.cotejo_apply import apply_cotejo
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.user_profile.projections import record_to_effective_facts
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.bucket_pointer import require_active_bucket_id
from cadrumo.core.config import override_settings
from cadrumo.core.operations import (
    OperationEffect,
    OperationLifecycle,
    OperationTerminalCondition,
    profile_operation_subject,
)
from cadrumo.core.operator_progress import AEAT_SIGN_IN_PHASE_CODE
from cadrumo.core.paths import effective_storage_root
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo_client.contracts.access_vocabulary import AccessAction, Availability

from . import registered_executor_case_support as conformance
from .supervised_operation_rig import operation_access_context
from .test_censal_operation_operand import censal_operation_operand

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


class _PreviewBrowserResources:
    """Small process-family owner observed by the real supervisor cleanup path."""

    def __init__(self) -> None:
        task = asyncio.current_task()
        self.factory_task_name = None if task is None else task.get_name()
        self.activation_task_name: str | None = None
        self.close_task_name: str | None = None
        self.activation_count = 0
        self.close_count = 0
        self.active = False
        self.closed = False

    @contextmanager
    def activate(self) -> Generator[None]:
        assert not self.active
        assert not self.closed
        task = asyncio.current_task()
        self.activation_task_name = None if task is None else task.get_name()
        self.activation_count += 1
        self.active = True
        try:
            yield
        finally:
            self.active = False

    async def close(self) -> None:
        assert not self.active
        task = asyncio.current_task()
        self.close_task_name = None if task is None else task.get_name()
        self.close_count += 1
        self.closed = True


def _assert_preview_receipt(receipt, observed, subject_ref):
    assert receipt is not None
    assert receipt.identity.definition_id == CENSAL_PREVIEW_OPERATION_DEFINITION_ID
    assert receipt.identity.subject_ref == subject_ref
    assert receipt.condition is OperationTerminalCondition.SUCCEEDED
    assert receipt.effect is OperationEffect.NONE
    assert receipt.result_ref is not None
    assert observed.projection.lifecycle is OperationLifecycle.TERMINAL
    assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
    assert observed.projection.effect is OperationEffect.NONE


def _assert_preview_result(preview, profile_id, observation):
    assert isinstance(preview, CensalPreviewOperationResult)
    assert preview.profile_id == profile_id
    assert preview.observation == observation
    assert preview.applied is False
    assert preview.source_url == observation.source_url
    # The observation names municipio "079 - MADRID" (not a five-digit INE code, so no
    # municipality or province code), office "28600 - MADRID", and one open activity
    # starting 2024-01-01 (so a start date and no end date).
    assert tuple(item.path for item in preview.adopted) == (
        "contact.fiscal_address",
        "contact.postcode",
        "contact.fiscal_address_cadastral_reference",
        "contact.fiscal_address_municipality_name",
        "censo.aeat_delegacion_code",
        "censo.aeat_administracion_code",
        "censo.aeat_administracion_name",
        "censo.activity_start_date",
    )
    assert all(item.source == CENSO_SOURCE_TAG for item in preview.adopted)
    assert not preview.unchanged
    assert not preview.divergences


def _assert_latest_observation_is_recoverable(profile_id, observation):
    # Fresh adapter instances must recover the complete capture from
    # the settled journal and encrypted result, without another pull.
    for _ in range(2):
        stored = asyncio.run(
            read_latest_censal_observation(
                profile_id,
                journal=OperationJournalRepository(storage_root=effective_storage_root() / "operations"),
                operands=operation_secure_reference_repository(),
            )
        )
        assert stored == observation
    assert (
        asyncio.run(
            read_latest_censal_observation(
                uuid4(),
                journal=OperationJournalRepository(storage_root=effective_storage_root() / "operations"),
                operands=operation_secure_reference_repository(),
            )
        )
        is None
    )


def _assert_preview_worker_resources(
    profile_id,
    preflight_profile_ids,
    acquisition_profile_ids,
    acquisition_scopes,
    acquisition_task_names,
    preflight_task_names,
    pinned_operations,
    resources,
):
    assert preflight_profile_ids == [profile_id]
    assert acquisition_profile_ids == [str(profile_id)]
    assert acquisition_scopes == [True]
    assert acquisition_task_names == [resources[0].factory_task_name]
    assert preflight_task_names == [resources[0].factory_task_name]
    assert pinned_operations
    assert len(pinned_operations) == 1
    assert len(resources) == 1
    assert resources[0].activation_count == 1
    assert resources[0].close_count == 1
    assert resources[0].closed
    assert resources[0].factory_task_name is not None
    assert resources[0].factory_task_name.startswith("operation-executor-")
    assert resources[0].close_task_name == "operation-settlement"


def test_censal_preview_admits_its_exact_profile_and_settles_without_mutation(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    """Recorded preview runs under the exact profile and closes its worker-owned resource."""
    resources: list[_PreviewBrowserResources] = []
    expected_profile_ids: list[UUID] = []
    preflight_profile_ids: list[UUID] = []
    preflight_task_names: list[str] = []
    acquisition_profile_ids: list[str] = []
    acquisition_task_names: list[str] = []
    acquisition_scopes: list[bool] = []
    pinned_operations: list[PinnedAuthorityOperation] = []
    observation = censal_operation_operand().observation

    def browser_resources_factory() -> _PreviewBrowserResources:
        resource = _PreviewBrowserResources()
        resources.append(resource)
        return resource

    def provider_preflight(profile_id: UUID, authority: PinnedAuthorityOperation) -> None:
        del authority
        assert expected_profile_ids == [profile_id]
        preflight_profile_ids.append(profile_id)
        task = asyncio.current_task()
        preflight_task_names.append("" if task is None else task.get_name())

    async def acquire(authority: PinnedAuthorityOperation, _effect_guard: object, _on_session_write: object):
        task = asyncio.current_task()
        acquisition_task_names.append("" if task is None else task.get_name())
        active_profile_id = require_active_bucket_id()
        assert expected_profile_ids == [UUID(active_profile_id)]
        acquisition_profile_ids.append(active_profile_id)
        pinned_operations.append(authority)
        assert resources
        acquisition_scopes.append(resources[-1].active)
        return observation

    definition = build_censal_preview_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=unopened_browser_session_factory,
        operator_scope_ports=build_operator_scope_ports(),
        censal_fetch_port=unopened_censal_fetch,
        browser_resources_factory=browser_resources_factory,
        provider_preflight=provider_preflight,
        acquire=acquire,
    )
    registration = build_censal_preview_operation_registration(definition)
    preview_registry = OperationRegistry(definitions=(definition,), public_registrations=(registration,))

    # Earlier conformance cases may already have composed the default registry.
    # The preview's injected ports must reach its worker even in that order.
    conformance.conformance_registry(
        before_irreversible_section=None,
        amendment_action_ports_factory=None,
        execution_caller_reader=None,
    )
    profile_decode_context = operation.profile_decode_context()
    cleanup = conformance.OperationRuntimeCloseWitness()

    with conformance.conformance_operation_runtime(
        tmp_path / "censal-preview", cleanup=cleanup, registry=preview_registry
    ) as (
        driver,
        runtime_registry,
        profile_id,
    ):
        expected_profile_ids.append(profile_id)
        subject_ref = profile_operation_subject(str(profile_id))

        with override_settings(cadrumo_active_profile=str(profile_id)):
            repository = ProfileRecordRepository.for_current_session(
                profile_id,
                profile_decode_context=profile_decode_context,
            )
            record_before = repository.load(profile_id)
            history_before = ProfileRecordStore(session=repository.session).history()
            request = OperationRequest(
                definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
                subject_ref=subject_ref,
                payload=CensalPreviewOperationRequest(baseline=CensalProfileBaseline.from_record(record_before)),
            )

            submission, observed = asyncio.run(
                driver.run(
                    definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
                    subject_ref=subject_ref,
                    payload=request.payload,
                )
            )
            snapshot = asyncio.run(driver.services.submission.supervisor.inspect(submission.receipt.operation_id))
            receipt = snapshot.terminal_receipt
            _assert_preview_receipt(receipt, observed, subject_ref)
            preview = conformance.resolve_result_projection(
                driver,
                runtime_registry,
                definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
                operation_id=submission.receipt.operation_id,
                terminal_revision=observed.projection.revision,
                projection_type=CensalPreviewOperationResult,
            )
            _assert_preview_result(preview, profile_id, observation)
            _assert_latest_observation_is_recoverable(profile_id, observation)
            record_after = repository.load(profile_id)
            history_after = ProfileRecordStore(session=repository.session).history()

        assert record_after == record_before
        assert history_after == history_before
        assert not any(fact.source == CENSO_SOURCE_TAG for fact in record_to_effective_facts(record_after).values())
        _assert_preview_worker_resources(
            profile_id,
            preflight_profile_ids,
            acquisition_profile_ids,
            acquisition_scopes,
            acquisition_task_names,
            preflight_task_names,
            pinned_operations,
            resources,
        )


@pytest.mark.usefixtures("operation")
def test_a_censal_review_is_still_prepared_when_the_capture_history_cannot_be_read(tmp_path: Path) -> None:
    """One damaged journal record costs the preparation its stored read, never the preparation itself."""
    history_root = tmp_path / "history"
    damaged = history_root / "operation-journals" / f"{'a' * 64}.json"
    damaged.parent.mkdir(parents=True)
    damaged.write_text("{", encoding="utf-8")

    async def read_stored(profile_id: UUID):
        return await read_latest_censal_observation(
            profile_id,
            journal=OperationJournalRepository(storage_root=history_root),
            operands=operation_secure_reference_repository(),
        )

    definition = build_censal_prepare_operation_definition(read_stored)
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_censal_prepare_operation_registration(definition),)
    )
    conformance.conformance_registry(
        before_irreversible_section=None,
        amendment_action_ports_factory=None,
        execution_caller_reader=None,
    )
    with (
        conformance.conformance_operation_runtime(
            tmp_path / "censal-prepare", cleanup=conformance.OperationRuntimeCloseWitness(), registry=registry
        ) as (driver, runtime_registry, profile_id),
        override_settings(cadrumo_active_profile=str(profile_id)),
    ):
        submission, observed = asyncio.run(
            driver.run(
                definition_id=CENSAL_PREPARE_OPERATION_DEFINITION_ID,
                subject_ref=profile_operation_subject(str(profile_id)),
                payload=CensalPrepareOperationRequest(profile_id=profile_id),
            )
        )
        assert observed.projection.terminal_condition is OperationTerminalCondition.SUCCEEDED
        prepared = conformance.resolve_result_projection(
            driver,
            runtime_registry,
            definition_id=CENSAL_PREPARE_OPERATION_DEFINITION_ID,
            operation_id=submission.receipt.operation_id,
            terminal_revision=observed.projection.revision,
            projection_type=CensalPrepareOperationProjection,
        )

    assert isinstance(prepared, CensalPrepareOperationProjection)
    assert prepared.profile_id == profile_id
    assert prepared.observation is None
    assert prepared.observation_state is CensalStoredObservationState.UNREADABLE
    assert damaged.read_text(encoding="utf-8") == "{"


def test_censal_preview_declares_that_its_remote_read_may_sign_in_to_aeat() -> None:
    """The preview reads AEAT through the profile's session, so its contract names every sign-in provider."""
    definition = build_censal_preview_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=unopened_browser_session_factory,
        operator_scope_ports=build_operator_scope_ports(),
        censal_fetch_port=unopened_censal_fetch,
        browser_resources_factory=_PreviewBrowserResources,
        provider_preflight=lambda _profile_id, _operation: None,
    )
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_censal_preview_operation_registration(definition),)
    )

    contract = registry.lookup_public_contract(CENSAL_PREVIEW_OPERATION_DEFINITION_ID)

    assert contract.aeat_sign_in == frozenset(AuthProviderKind)
    assert AEAT_SIGN_IN_PHASE_CODE in definition.phase_codes


def test_censal_preview_start_leaves_provider_readiness_to_the_worker_preflight() -> None:
    """A runtime START is admitted; the composed worker preflight owns provider readiness.

    A policy demanding the provider at START is refused ``provider_required``
    by the runtime before the worker could run the readiness probe.
    """
    profile_id = uuid4()
    definition = build_censal_preview_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=unopened_browser_session_factory,
        operator_scope_ports=build_operator_scope_ports(),
        censal_fetch_port=unopened_censal_fetch,
        browser_resources_factory=_PreviewBrowserResources,
        provider_preflight=lambda _profile_id, _operation: None,
    )
    registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_censal_preview_operation_registration(definition),)
    )
    request = OperationRequest(
        definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
        subject_ref=profile_operation_subject(str(profile_id)),
        payload=CensalPreviewOperationRequest(
            baseline=CensalProfileBaseline(profile_id=str(profile_id), record_revision=1, content_digest="a" * 64)
        ),
    )

    resolved = resolve_operation_access(
        registry=registry,
        request=request,
        context=operation_access_context(
            registry.lookup_public_contract(CENSAL_PREVIEW_OPERATION_DEFINITION_ID),
            profile_id=profile_id,
            action=AccessAction.START,
        ),
    )

    assert resolved.request.action is AccessAction.START
    assert resolved.policy.provider is Availability.NOT_REQUIRED


def test_a_profile_edited_during_the_preview_read_refuses_naming_the_current_revision(
    tmp_path: Path,
    operation: PinnedAuthorityOperation,
) -> None:
    observation = censal_operation_operand().observation

    async def acquire(authority: PinnedAuthorityOperation, _effect_guard: object, _on_session_write: object):
        # Another edit lands while the remote read is in flight.
        await asyncio.to_thread(
            apply_cotejo,
            None,
            adopted=(),
            divergences=(),
            profile_decode_context=authority.profile_decode_context(),
            authority=authority,
        )
        return observation

    definition = build_censal_preview_operation_definition(
        certificate_secret_backend_factory=InMemoryCertificateSecretBackendFactory(),
        browser_session_factory=unopened_browser_session_factory,
        operator_scope_ports=build_operator_scope_ports(),
        censal_fetch_port=unopened_censal_fetch,
        browser_resources_factory=_PreviewBrowserResources,
        provider_preflight=lambda _profile_id, _operation: None,
        acquire=acquire,
    )
    preview_registry = OperationRegistry(
        definitions=(definition,), public_registrations=(build_censal_preview_operation_registration(definition),)
    )
    cleanup = conformance.OperationRuntimeCloseWitness()

    with conformance.conformance_operation_runtime(
        tmp_path / "censal-preview-stale", cleanup=cleanup, registry=preview_registry
    ) as (driver, _runtime_registry, profile_id):
        subject_ref = profile_operation_subject(str(profile_id))
        with override_settings(cadrumo_active_profile=str(profile_id)):
            repository = ProfileRecordRepository.for_current_session(
                profile_id, profile_decode_context=operation.profile_decode_context()
            )
            before = repository.load(profile_id)
            submission, _observed = asyncio.run(
                driver.run(
                    definition_id=CENSAL_PREVIEW_OPERATION_DEFINITION_ID,
                    subject_ref=subject_ref,
                    payload=CensalPreviewOperationRequest(baseline=CensalProfileBaseline.from_record(before)),
                )
            )
            snapshot = asyncio.run(driver.services.submission.supervisor.inspect(submission.receipt.operation_id))
            after = repository.load(profile_id)

    receipt = snapshot.terminal_receipt
    assert receipt is not None
    assert receipt.condition is OperationTerminalCondition.REFUSED
    assert receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
    assert receipt.effect is OperationEffect.NONE
    assert after.record_revision == before.record_revision + 1
