"""An authentication edit against a profile another write moved on is refused naming its current revision."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cadrumo.adapters.outbound.aeat.auth.certificate import CertificateHealthProbeAdapter
from cadrumo.adapters.outbound.aeat.auth.clave_movil_support import ClaveIdentityProbeAdapter
from cadrumo.adapters.outbound.aeat.browser.factory import default_browser_session_factory
from cadrumo.adapters.persistence.operations.journal import OperationJournalRepository
from cadrumo.adapters.persistence.operations.lease import OperationLeaseFilesystemRepository
from cadrumo.adapters.persistence.operations.secure_references import operation_secure_reference_repository
from cadrumo.adapters.persistence.operations.tests.supervision_support import run_to_settlement
from cadrumo.adapters.persistence.storage.certificate_secret_backend import build_certificate_secret_backend
from cadrumo.adapters.persistence.storage.master_key.active_session import ActiveProfileSessionPresenceAdapter
from cadrumo.adapters.persistence.storage.operator_scope import build_operator_scope_ports
from cadrumo.adapters.persistence.storage.sql.secure_objects import SecureObjectRepository
from cadrumo.adapters.persistence.storage.tests.secure_sql import isolated_runtime_profile
from cadrumo.application.auth.operation_definitions import (
    AUTH_CONFIGURE_OPERATION_DEFINITION_ID,
    AuthConfigureOperationRequest,
    AuthOperationPorts,
    build_auth_operation_definitions,
    build_auth_operation_registrations,
)
from cadrumo.application.auth.operator_probe_ports import OperatorProbePorts
from cadrumo.application.operations.models import OperationRequest
from cadrumo.application.operations.registry import OperationRegistry
from cadrumo.application.operations.supervisor import OperationSupervisor
from cadrumo.application.user_profile.profile_record_repository import ProfileRecordRepository
from cadrumo.application.workflow.persistence import workflow_state_repository
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.operations import OperationEffect, OperationTerminalCondition
from cadrumo.domain.calculations.registry.authority import PinnedAuthorityOperation
from cadrumo.domain.user_profile.values import UserProfileRecord

pytestmark = [pytest.mark.integration, pytest.mark.hex_entrypoint]


def _supervisor(root: Path, *, operation: PinnedAuthorityOperation, objects: SecureObjectRepository):
    definitions = build_auth_operation_definitions(
        ports=AuthOperationPorts(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            browser_session_factory=default_browser_session_factory,
            operator_probe_ports=OperatorProbePorts(
                active_profile_session=ActiveProfileSessionPresenceAdapter(),
                certificate_health=CertificateHealthProbeAdapter(),
                clave_identity=ClaveIdentityProbeAdapter(),
            ),
            operator_scope_ports=build_operator_scope_ports(),
        ),
    )
    journal = OperationJournalRepository(storage_root=root)
    return OperationSupervisor(
        authority_operation=operation,
        registry=OperationRegistry(
            definitions=definitions,
            public_registrations=build_auth_operation_registrations(definitions),
        ),
        journal=journal,
        event_stream=journal,
        leases=OperationLeaseFilesystemRepository(storage_root=root),
        operands=operation_secure_reference_repository(objects=objects),
        owner_id="1" * 64,
        lease_token_factory=lambda: "2" * 64,
        clock=lambda: datetime.now(UTC),
        lease_duration=timedelta(minutes=6),
    )


def _configure(
    supervisor: OperationSupervisor,
    *,
    subject_ref: str,
    provider: AuthProviderKind,
    baseline: UserProfileRecord,
    operation_id: str,
):
    submitted = asyncio.run(
        supervisor.submit(
            OperationRequest(
                definition_id=AUTH_CONFIGURE_OPERATION_DEFINITION_ID,
                subject_ref=subject_ref,
                payload=AuthConfigureOperationRequest(
                    provider=provider,
                    expected_profile_revision=baseline.record_revision,
                    expected_profile_digest=baseline.content_digest,
                ),
            ),
            operation_id=operation_id,
        )
    )
    return asyncio.run(run_to_settlement(supervisor, submitted))


def test_an_auth_edit_on_a_moved_profile_is_refused_with_nothing_written(
    tmp_path: Path, operation: PinnedAuthorityOperation
) -> None:
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        supervisor = _supervisor(profile.storage_root, operation=operation, objects=profile.repository)
        subject_ref = f"profile:{profile.bucket_id}"
        records = ProfileRecordRepository.for_current_session(
            profile.bucket_id, profile_decode_context=operation.profile_decode_context()
        )
        before = records.load(profile.bucket_id)

        first = _configure(
            supervisor,
            subject_ref=subject_ref,
            provider=AuthProviderKind.CERTIFICATE,
            baseline=before,
            operation_id="6" * 64,
        )
        assert first.terminal_condition is OperationTerminalCondition.SUCCEEDED
        moved = records.load(profile.bucket_id)
        assert moved.record_revision == before.record_revision + 1

        # A second client still holding the first baseline loses to the edit that already landed.
        stale = _configure(
            supervisor,
            subject_ref=subject_ref,
            provider=AuthProviderKind.CLAVE_PERMANENTE,
            baseline=before,
            operation_id="7" * 64,
        )

        assert stale.terminal_condition is OperationTerminalCondition.REFUSED
        assert stale.terminal_receipt is not None
        assert stale.terminal_receipt.refusal_ref == "REFUSED_PROFILE_STALE_REVISION"
        assert stale.effect is OperationEffect.NONE
        assert records.load(profile.bucket_id) == moved
        assert workflow_state_repository().load().auth.provider == AuthProviderKind.CERTIFICATE.value
