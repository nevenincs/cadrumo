"""Real-storage proofs for auth CAS, cleanup recovery, and interleaving."""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier, Event

import pytest
from pydantic import SecretStr

from cadrumo.adapters.outbound.aeat.auth import session_store
from cadrumo.adapters.outbound.aeat.browser.factory import default_browser_session_factory
from cadrumo.adapters.persistence.profile.buckets import BucketEventHistoryRepository
from cadrumo.adapters.persistence.profile.tests.operator_projection_test_support import configure_operator_auth
from cadrumo.adapters.persistence.profile.tests.profile_registration import register_minimal_profile
from cadrumo.adapters.persistence.storage.bucket.directory_layout import bucket_paths
from cadrumo.adapters.persistence.storage.certificate_secret_backend import build_certificate_secret_backend
from cadrumo.adapters.persistence.storage.errors import RepositoryError
from cadrumo.adapters.persistence.storage.tests.profile_capsule_runtime import (
    open_test_profile_session,
    profile_authority_contexts,
)
from cadrumo.adapters.persistence.storage.tests.secure_sql import (
    isolated_profile_storage_root,
    isolated_runtime_profile,
)
from cadrumo.application.auth.acquisition_lock import acquire_auth_acquisition_lock
from cadrumo.application.auth.actions import update_auth
from cadrumo.application.auth.certificate_source_operations import (
    register_operator_certificate_source,
    remove_operator_certificate_source_secret,
    set_operator_certificate_source_secret,
)
from cadrumo.application.auth.credentials import resolve_certificate_source_secret
from cadrumo.application.auth.models import AuthCleanupOperationKind, CertificateSecretMutationEventKind
from cadrumo.application.auth.operator_cleanup import build_auth_cleanup_intent
from cadrumo.application.auth.operator_results import (
    AuthCleanupInProgressError,
    CertificateSecretMutationInProgressError,
)
from cadrumo.application.auth.operator_revocation import logout_operator_auth, reset_operator_auth
from cadrumo.application.auth.operator_scope import auth_mutation_span
from cadrumo.application.auth.sessions import ensure_authenticated_aeat_session, storage_state_paths
from cadrumo.application.tests.operator_scope_fakes import (
    build_inward_operator_scope_ports_for_active_route,
)
from cadrumo.application.user_profile.profile_keys import profile_keys
from cadrumo.application.workflow.persistence import WorkflowStateRepository, workflow_state_repository
from cadrumo.application.workflow.state_models import WorkflowState
from cadrumo.core.auth_provider import AuthProviderKind
from cadrumo.core.config import load_settings
from cadrumo.domain.buckets.event import BucketEvent, BucketEventType
from cadrumo.domain.calculations.registry.authority import (
    bundled_indexed_authority,
)

_OPERATOR_SCOPE_PORTS = build_inward_operator_scope_ports_for_active_route()


def _workflow_database_path(storage_root: Path, bucket_id: str) -> Path:
    """Return the bucket database the workflow state is committed to."""
    return bucket_paths(storage_root, bucket_id).database_file


pytestmark = [pytest.mark.integration, pytest.mark.hex_persistence_adapter]

_BUCKET_ID = "33333333-3333-4333-8333-333333333333"
_STARTED_AT = datetime(2026, 7, 16, 17, 0, tzinfo=UTC)


def _create_profile(*, provider: str) -> None:
    with bundled_indexed_authority().operation() as _profile_authority_operation_for_test:
        assert profile_keys(_profile_authority_operation_for_test)
    with open_test_profile_session(_BUCKET_ID):
        register_minimal_profile(profile_id=_BUCKET_ID)
        configure_operator_auth(provider, operator_scope_ports=_OPERATOR_SCOPE_PORTS)


def _seed_cleanup_intent(*, operation_kind: AuthCleanupOperationKind) -> None:
    settings = load_settings()
    repository = workflow_state_repository()

    def prepare(state: WorkflowState) -> WorkflowState:
        intent = build_auth_cleanup_intent(
            certificate_secret_backend_factory=build_certificate_secret_backend,
            settings=settings,
            bucket_id=_BUCKET_ID,
            auth=state.auth,
            provider_ids=(AuthProviderKind.CERTIFICATE.value,),
            all_providers=False,
            operation_kind=operation_kind,
            started_at=_STARTED_AT,
        )
        return state.model_copy(
            update={"auth": state.auth.model_copy(update={"cleanup_intent": intent})},
        )

    repository.update(prepare)


@contextmanager
def _blocking_workflow_update_trigger(db_path: Path):
    trigger_name = "fail_auth_cleanup_finalize"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE UPDATE ON secure_objects
            WHEN OLD.namespace = 'cadrumo.workflow'
            BEGIN
                SELECT RAISE(ABORT, 'auth cleanup finalize blocked');
            END
            """,
        )
        connection.commit()
    try:
        yield
    finally:
        with sqlite3.connect(db_path) as connection:
            connection.execute(f"DROP TRIGGER IF EXISTS {trigger_name}")
            connection.commit()


@contextmanager
def _blocking_bucket_event_write_trigger(db_path: Path):
    # An event is stored as an object of its own, so recording one inserts a row; a writer
    # that stores the whole history updates one. Either is refused.
    triggers = {
        "fail_certificate_secret_event_update": ("UPDATE", "OLD"),
        "fail_certificate_secret_event_insert": ("INSERT", "NEW"),
    }
    with sqlite3.connect(db_path) as connection:
        for trigger_name, (statement, row) in triggers.items():
            connection.execute(
                f"""
                CREATE TRIGGER {trigger_name}
                BEFORE {statement} ON secure_objects
                WHEN {row}.namespace = 'cadrumo.domain.buckets.event_history'
                BEGIN
                    SELECT RAISE(ABORT, 'certificate secret event finalize blocked');
                END
                """,
            )
        connection.commit()
    try:
        yield
    finally:
        with sqlite3.connect(db_path) as connection:
            for trigger_name in triggers:
                connection.execute(f"DROP TRIGGER IF EXISTS {trigger_name}")
            connection.commit()


def _event_count(event_type: BucketEventType) -> int:
    return sum(event.event_type is event_type for event in BucketEventHistoryRepository().load().events.values())


def _events(event_type: BucketEventType) -> tuple[BucketEvent, ...]:
    return tuple(
        event for event in BucketEventHistoryRepository().load().events.values() if event.event_type is event_type
    )


def test_workflow_state_update_retries_real_revision_conflict_without_losing_change(
    tmp_path: Path,
) -> None:
    """A nested real write forces CAS retry and both independent changes survive."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        outer = WorkflowStateRepository(objects=profile.repository)
        concurrent = WorkflowStateRepository(objects=profile.repository)
        first_attempt = True

        def transform(state: WorkflowState) -> WorkflowState:
            nonlocal first_attempt
            if first_attempt:
                first_attempt = False
                concurrent.update(lambda current: update_auth(current, provider="clave_movil"))
            return state.model_copy(
                update={
                    "auth": state.auth.model_copy(
                        update={"certificate_path": str(tmp_path / "operator.p12")},
                    ),
                },
            )

        updated = outer.update(transform)

        assert first_attempt is False
        assert updated.auth.provider == "clave_movil"
        assert updated.auth.certificate_path == str(tmp_path / "operator.p12")
        assert outer.load().auth == updated.auth


def test_concurrent_first_workflow_writers_retry_absent_row_collision(
    tmp_path: Path,
) -> None:
    """Two first writers observe absence, then the CAS loser retries cleanly."""
    with isolated_runtime_profile(tmp_path=tmp_path) as profile:
        barrier = Barrier(2)
        provider_repository = WorkflowStateRepository(objects=profile.repository)
        certificate_repository = WorkflowStateRepository(objects=profile.repository)

        def provider_write() -> None:
            first_attempt = True

            def transform(state: WorkflowState) -> WorkflowState:
                nonlocal first_attempt
                if first_attempt:
                    first_attempt = False
                    barrier.wait(timeout=10)
                return update_auth(state, provider="clave_movil")

            provider_repository.update(transform)

        def certificate_write() -> None:
            first_attempt = True

            def transform(state: WorkflowState) -> WorkflowState:
                nonlocal first_attempt
                if first_attempt:
                    first_attempt = False
                    barrier.wait(timeout=10)
                return update_auth(
                    state,
                    certificate_path=str(tmp_path / "operator.p12"),
                )

            certificate_repository.update(transform)

        contexts = (copy_context(), copy_context())
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = (
                executor.submit(contexts[0].run, provider_write),
                executor.submit(contexts[1].run, certificate_write),
            )
            for future in futures:
                future.result(timeout=30)

        final = provider_repository.load()
        assert final.auth.provider == "clave_movil"
        assert final.auth.certificate_path == str(tmp_path / "operator.p12")


def test_concurrent_auth_writers_are_serialized_without_losing_events(
    tmp_path: Path,
) -> None:
    """Two real writer threads preserve both workflow and durable events.

    Both writers run under the one unlocked session the process holds, as two
    operations of one runtime do. The record authority is process-wide, so a
    session opened and closed per thread would zeroise the key the other
    writer is still using whenever the first one finished mid-write.
    """
    with isolated_profile_storage_root(tmp_path=tmp_path), open_test_profile_session(_BUCKET_ID):
        _create_profile(provider="clave_movil")
        certificate_path = tmp_path / "operator.p12"
        certificate_path.write_bytes(b"certificate")
        barrier = Barrier(2)

        def configure(provider: str, path: Path | None) -> None:
            barrier.wait(timeout=10)
            configure_operator_auth(provider, certificate_path=path, operator_scope_ports=_OPERATOR_SCOPE_PORTS)

        contexts = (copy_context(), copy_context())
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = (
                executor.submit(
                    contexts[0].run,
                    configure,
                    "certificate",
                    certificate_path,
                ),
                executor.submit(
                    contexts[1].run,
                    configure,
                    "clave_movil",
                    None,
                ),
            )
            for future in futures:
                future.result(timeout=30)

        final = workflow_state_repository().load()
        durable = BucketEventHistoryRepository().load()

        configured_workflow_objects = {
            event.object_id for event in final.bucket_events if event.action == "auth.provider.configured"
        }
        configured_durable_objects = {
            event.object_id
            for event in durable.events.values()
            if event.event_type is BucketEventType.AUTH_PROVIDER_CONFIGURED
        }
        assert final.auth.provider in {"certificate", "clave_movil"}
        assert configured_workflow_objects == {"certificate", "clave_movil"}
        assert configured_durable_objects == {"certificate", "clave_movil"}


def test_certificate_secret_set_event_failure_resumes_original_set_once(
    tmp_path: Path,
) -> None:
    """A failed event commit preserves SET classification and a secret-free intent."""
    with (
        bundled_indexed_authority().operation() as _certificate_authority_operation_for_test,
        isolated_profile_storage_root(tmp_path=tmp_path) as storage_root,
    ):
        certificate_path = tmp_path / "operator.p12"
        certificate_path.write_bytes(b"certificate")
        blocked_path = tmp_path / "blocked.p12"
        blocked_path.write_bytes(b"blocked")
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            register_operator_certificate_source(
                name="personal",
                certificate_path=certificate_path,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )
            repository = workflow_state_repository()
            db_path = _workflow_database_path(storage_root, _BUCKET_ID)

            with _blocking_bucket_event_write_trigger(db_path), pytest.raises(RepositoryError):
                set_operator_certificate_source_secret(
                    name="personal",
                    secret=SecretStr("first-private-passphrase"),
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )

            pending = repository.load().auth.certificate_secret_mutation_intent
            resolved_after_failure = resolve_certificate_source_secret(
                name="personal",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            assert pending is not None
            assert pending.event_kind is CertificateSecretMutationEventKind.SET
            assert pending.prior_present is False
            assert pending.completion_witness == f"secret-record:{pending.operation_id}"
            assert "first-private-passphrase" not in pending.model_dump_json()
            assert resolved_after_failure is not None
            assert resolved_after_failure.get_secret_value() == "first-private-passphrase"
            assert _event_count(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_SET) == 0

            with pytest.raises(CertificateSecretMutationInProgressError) as blocked_error:
                configure_operator_auth("clave_movil", operator_scope_ports=_OPERATOR_SCOPE_PORTS)
            assert "first-private-passphrase" not in repr(blocked_error.value)
            with pytest.raises(CertificateSecretMutationInProgressError):
                register_operator_certificate_source(
                    name="blocked",
                    certificate_path=blocked_path,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                )
            with (
                pytest.raises(CertificateSecretMutationInProgressError),
                bundled_indexed_authority().operation() as operation,
            ):
                reset_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                )
            with pytest.raises(CertificateSecretMutationInProgressError):
                set_operator_certificate_source_secret(
                    name="personal",
                    secret=SecretStr("different-retry-passphrase"),
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )
            unchanged = resolve_certificate_source_secret(
                name="personal",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            assert unchanged is not None
            assert unchanged.get_secret_value() == "first-private-passphrase"

            resumed = set_operator_certificate_source_secret(
                name="personal",
                secret=SecretStr("first-private-passphrase"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            final = repository.load()
            events = _events(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_SET)

        assert resumed.rotated is False
        assert resumed.has_secret is True
        assert final.auth.certificate_secret_mutation_intent is None
        assert len(events) == 1
        assert events[0].occurred_at == pending.started_at
        assert events[0].payload["operation_id"] == pending.operation_id
        assert "first-private-passphrase" not in events[0].model_dump_json()


def test_certificate_secret_rotation_event_failure_resumes_original_rotation_once(
    tmp_path: Path,
) -> None:
    """A failed event commit cannot reclassify a rotation as another mutation."""
    with (
        bundled_indexed_authority().operation() as _certificate_authority_operation_for_test,
        isolated_profile_storage_root(tmp_path=tmp_path) as storage_root,
    ):
        certificate_path = tmp_path / "operator.p12"
        certificate_path.write_bytes(b"certificate")
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            register_operator_certificate_source(
                name="personal",
                certificate_path=certificate_path,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )
            set_operator_certificate_source_secret(
                name="personal",
                secret=SecretStr("original-passphrase"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            repository = workflow_state_repository()
            db_path = _workflow_database_path(storage_root, _BUCKET_ID)

            with _blocking_bucket_event_write_trigger(db_path), pytest.raises(RepositoryError):
                set_operator_certificate_source_secret(
                    name="personal",
                    secret=SecretStr("rotated-passphrase"),
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )

            pending = repository.load().auth.certificate_secret_mutation_intent
            assert pending is not None
            assert pending.event_kind is CertificateSecretMutationEventKind.ROTATED
            assert pending.prior_present is True
            assert _event_count(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_ROTATED) == 0

            resumed = set_operator_certificate_source_secret(
                name="personal",
                secret=SecretStr("rotated-passphrase"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            resolved = resolve_certificate_source_secret(
                name="personal",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            events = _events(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_ROTATED)

        assert resumed.rotated is True
        assert resolved is not None
        assert resolved.get_secret_value() == "rotated-passphrase"
        assert len(events) == 1
        assert events[0].occurred_at == pending.started_at
        assert events[0].payload["operation_id"] == pending.operation_id


def test_certificate_secret_remove_event_failure_reports_original_removal_once(
    tmp_path: Path,
) -> None:
    """A failed event commit resumes an already-completed removal truthfully."""
    with (
        bundled_indexed_authority().operation() as _certificate_authority_operation_for_test,
        isolated_profile_storage_root(tmp_path=tmp_path) as storage_root,
    ):
        certificate_path = tmp_path / "operator.p12"
        certificate_path.write_bytes(b"certificate")
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            register_operator_certificate_source(
                name="personal",
                certificate_path=certificate_path,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )
            set_operator_certificate_source_secret(
                name="personal",
                secret=SecretStr("private-passphrase"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            repository = workflow_state_repository()
            db_path = _workflow_database_path(storage_root, _BUCKET_ID)

            with _blocking_bucket_event_write_trigger(db_path), pytest.raises(RepositoryError):
                remove_operator_certificate_source_secret(
                    name="personal",
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )

            pending = repository.load().auth.certificate_secret_mutation_intent
            assert pending is not None
            assert pending.event_kind is CertificateSecretMutationEventKind.REMOVED
            assert pending.prior_present is True
            assert pending.completion_witness == f"secret-absent:{pending.operation_id}"
            assert (
                resolve_certificate_source_secret(
                    name="personal",
                    bucket_id=_BUCKET_ID,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )
                is None
            )
            assert _event_count(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_REMOVED) == 0

            resumed = remove_operator_certificate_source_secret(
                name="personal",
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            repeated = remove_operator_certificate_source_secret(
                name="personal",
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            final = repository.load()
            events = _events(BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_REMOVED)

        assert resumed.removed is True
        assert repeated.removed is False
        assert final.auth.certificate_secret_mutation_intent is None
        assert len(events) == 1
        assert events[0].occurred_at == pending.started_at
        assert events[0].payload["operation_id"] == pending.operation_id


def test_logout_write_failure_resumes_cleanup_and_emits_session_event_once(
    tmp_path: Path,
) -> None:
    """A real SQLite abort after session deletion leaves a resumable intent."""
    with isolated_profile_storage_root(tmp_path=tmp_path) as storage_root:
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            repository = workflow_state_repository()
            repository.update(
                lambda state: state.model_copy(
                    update={
                        "auth": state.auth.model_copy(
                            update={"authenticated_at": _STARTED_AT, "subject": "operator"},
                        ),
                    },
                ),
            )
            session_path = storage_state_paths(AuthProviderKind.CERTIFICATE).storage_state
            session_store.save(
                session_path,
                storage_state={},
                metadata={"provider_kind": "certificate"},
            )
            _seed_cleanup_intent(operation_kind=AuthCleanupOperationKind.LOGOUT)
            db_path = _workflow_database_path(storage_root, _BUCKET_ID)

            with _blocking_workflow_update_trigger(db_path), pytest.raises(RepositoryError):
                logout_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                )

            interrupted = repository.load()
            assert interrupted.auth.cleanup_intent is not None
            assert session_store.exists(session_path) is False
            assert _event_count(BucketEventType.AUTH_SESSION_CLEARED) == 0

            resumed = logout_operator_auth(
                provider="certificate",
                certificate_secret_backend_factory=build_certificate_secret_backend,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            )
            rerun = logout_operator_auth(
                provider="certificate",
                certificate_secret_backend_factory=build_certificate_secret_backend,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
            )
            final = repository.load()
            durable_event_count = _event_count(BucketEventType.AUTH_SESSION_CLEARED)

        assert resumed.removed_sessions == 1
        assert resumed.cleared_session_state is True
        assert rerun.removed_sessions == 0
        assert rerun.cleared_session_state is False
        assert final.auth.cleanup_intent is None
        assert final.auth.provider == "certificate"
        assert final.auth.authenticated_at is None
        assert durable_event_count == 1
        assert sum(event.action == "auth.session.cleared" for event in final.bucket_events) == 1


def test_reset_write_failure_resumes_real_cleanup_and_emits_effects_once(
    tmp_path: Path,
) -> None:
    """Secrets, sessions, and locks remain truthfully accounted after retry."""
    with (
        bundled_indexed_authority().operation() as _certificate_authority_operation_for_test,
        isolated_profile_storage_root(tmp_path=tmp_path) as storage_root,
    ):
        cert_path = tmp_path / "operator.p12"
        cert_path.write_bytes(b"certificate")
        _create_profile(provider="certificate")
        settings = load_settings()
        with (
            open_test_profile_session(_BUCKET_ID),
            acquire_auth_acquisition_lock(
                settings,
                AuthProviderKind.CERTIFICATE,
                ttl_seconds=60,
                operation="reset-recovery-test",
            ),
        ):
            register_operator_certificate_source(
                name="personal",
                certificate_path=cert_path,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )
            set_operator_certificate_source_secret(
                name="personal",
                secret=SecretStr("private"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            session_path = storage_state_paths(AuthProviderKind.CERTIFICATE).storage_state
            session_store.save(
                session_path,
                storage_state={},
                metadata={"provider_kind": "certificate"},
            )
            _seed_cleanup_intent(operation_kind=AuthCleanupOperationKind.RESET)
            db_path = _workflow_database_path(storage_root, _BUCKET_ID)

            with (
                _blocking_workflow_update_trigger(db_path),
                pytest.raises(RepositoryError),
                bundled_indexed_authority().operation() as operation,
            ):
                reset_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                )

            interrupted = workflow_state_repository().load()
            assert interrupted.auth.cleanup_intent is not None
            assert session_store.exists(session_path) is False
            assert (
                resolve_certificate_source_secret(
                    name="personal",
                    bucket_id=_BUCKET_ID,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )
                is None
            )
            assert _event_count(BucketEventType.AUTH_PROVIDER_CLEARED) == 0

            with bundled_indexed_authority().operation() as operation:
                resumed = reset_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                )
            with bundled_indexed_authority().operation() as operation:
                rerun = reset_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                )
            final = workflow_state_repository().load()
            durable_event_counts = {
                event_type: _event_count(event_type)
                for event_type in (
                    BucketEventType.AUTH_PROVIDER_CLEARED,
                    BucketEventType.AUTH_SESSION_CLEARED,
                    BucketEventType.AUTH_LOCK_CLEARED,
                    BucketEventType.AUTH_CERTIFICATE_SOURCE_REMOVED,
                    BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_REMOVED,
                )
            }

        assert resumed.removed_sessions == 1
        assert resumed.cleared_locks == 1
        assert resumed.removed_certificate_sources == 1
        assert resumed.removed_certificate_secrets == 1
        assert rerun.removed_sessions == 0
        assert rerun.cleared_locks == 0
        assert final.auth.cleanup_intent is None
        assert final.auth.provider is None
        assert durable_event_counts[BucketEventType.AUTH_PROVIDER_CLEARED] == 1
        assert durable_event_counts[BucketEventType.AUTH_SESSION_CLEARED] == 1
        assert durable_event_counts[BucketEventType.AUTH_LOCK_CLEARED] == 1
        assert durable_event_counts[BucketEventType.AUTH_CERTIFICATE_SOURCE_REMOVED] == 1
        assert durable_event_counts[BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_REMOVED] == 1


def test_pending_cleanup_refuses_new_auth_configuration_source_and_secret_writes(
    tmp_path: Path,
) -> None:
    """Pending cleanup owns auth custody until the matching reset resumes."""
    with (
        bundled_indexed_authority().operation() as _certificate_authority_operation_for_test,
        isolated_profile_storage_root(tmp_path=tmp_path),
    ):
        old_path = tmp_path / "old.p12"
        blocked_path = tmp_path / "blocked.p12"
        old_path.write_bytes(b"old")
        blocked_path.write_bytes(b"blocked")
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            register_operator_certificate_source(
                name="old",
                certificate_path=old_path,
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
            )
            set_operator_certificate_source_secret(
                name="old",
                secret=SecretStr("old-secret"),
                operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                operation=_certificate_authority_operation_for_test,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            _seed_cleanup_intent(operation_kind=AuthCleanupOperationKind.RESET)

            with pytest.raises(AuthCleanupInProgressError):
                configure_operator_auth("clave_movil", operator_scope_ports=_OPERATOR_SCOPE_PORTS)
            with pytest.raises(AuthCleanupInProgressError):
                register_operator_certificate_source(
                    name="blocked",
                    certificate_path=blocked_path,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                )
            with pytest.raises(AuthCleanupInProgressError):
                set_operator_certificate_source_secret(
                    name="old",
                    secret=SecretStr("replacement"),
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=_certificate_authority_operation_for_test,
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                )

            blocked = workflow_state_repository().load()
            old_secret = resolve_certificate_source_secret(
                name="old",
                bucket_id=_BUCKET_ID,
                certificate_secret_backend_factory=build_certificate_secret_backend,
            )
            with bundled_indexed_authority().operation() as operation:
                result = reset_operator_auth(
                    provider="certificate",
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    operation=operation,
                )
            final = workflow_state_repository().load()

        assert result.removed_certificate_sources == 1
        assert blocked.auth.provider == "certificate"
        assert set(blocked.auth.certificate_sources) == {"old"}
        assert old_secret is not None
        assert old_secret.get_secret_value() == "old-secret"
        assert final.auth.provider is None
        assert final.auth.certificate_sources == {}


@pytest.mark.asyncio
async def test_pending_cleanup_refuses_central_live_session_writer(
    tmp_path: Path,
) -> None:
    """Backend live reads cannot recreate session custody during reset recovery."""
    with isolated_profile_storage_root(tmp_path=tmp_path):
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            _seed_cleanup_intent(operation_kind=AuthCleanupOperationKind.RESET)

            with (
                pytest.raises(AuthCleanupInProgressError),
                bundled_indexed_authority().operation() as authority_operation,
            ):
                _profile_create_context_for_test, profile_decode_context_for_test = profile_authority_contexts()
                await ensure_authenticated_aeat_session(
                    load_settings(),
                    certificate_secret_backend_factory=build_certificate_secret_backend,
                    kind=AuthProviderKind.CERTIFICATE,
                    browser_session_factory=default_browser_session_factory,
                    operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                    profile_decode_context=profile_decode_context_for_test,
                    authority_operation=authority_operation,
                )

            pending = workflow_state_repository().load()

        assert pending.auth.cleanup_intent is not None


def test_failed_reset_serializes_and_refuses_concurrent_central_session_writer(
    tmp_path: Path,
) -> None:
    """A real reset failure leaves intent that the queued live writer must honor."""
    with isolated_profile_storage_root(tmp_path=tmp_path) as storage_root:
        _create_profile(provider="certificate")
        with open_test_profile_session(_BUCKET_ID):
            _seed_cleanup_intent(operation_kind=AuthCleanupOperationKind.RESET)

        db_path = _workflow_database_path(storage_root, _BUCKET_ID)
        reset_locked = Event()
        continue_reset = Event()
        writer_started = Event()

        def failing_reset() -> None:
            with open_test_profile_session(_BUCKET_ID):
                settings = load_settings()
                with auth_mutation_span(
                    settings=settings, bucket_id=_BUCKET_ID, operator_scope_ports=_OPERATOR_SCOPE_PORTS
                ):
                    reset_locked.set()
                    assert continue_reset.wait(timeout=10)
                    with bundled_indexed_authority().operation() as operation:
                        reset_operator_auth(
                            provider="certificate",
                            certificate_secret_backend_factory=build_certificate_secret_backend,
                            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                            operation=operation,
                        )

        def central_session_writer() -> None:
            """The second actor, authenticated to the same profile as the first.

            It opens its own custody session because that is what a real
            concurrent writer holds: an auth operation may not borrow another
            context's session, so without one this thread would be refused for
            missing custody long before it could meet the cleanup intent this
            test is about.
            """
            with bundled_indexed_authority().operation() as authority_operation:
                _profile_create_context_for_test, profile_decode_context_for_test = profile_authority_contexts()
                with open_test_profile_session(_BUCKET_ID):
                    writer_started.set()
                    asyncio.run(
                        ensure_authenticated_aeat_session(
                            load_settings(),
                            certificate_secret_backend_factory=build_certificate_secret_backend,
                            kind=AuthProviderKind.CERTIFICATE,
                            fresh=True,
                            browser_session_factory=default_browser_session_factory,
                            operator_scope_ports=_OPERATOR_SCOPE_PORTS,
                            profile_decode_context=profile_decode_context_for_test,
                            authority_operation=authority_operation,
                        ),
                    )

        contexts = (copy_context(), copy_context())
        with (
            _blocking_workflow_update_trigger(db_path),
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            reset_future = executor.submit(contexts[0].run, failing_reset)
            assert reset_locked.wait(timeout=10)
            writer_future = executor.submit(contexts[1].run, central_session_writer)
            assert writer_started.wait(timeout=10)
            assert writer_future.done() is False
            continue_reset.set()

            with pytest.raises(RepositoryError):
                reset_future.result(timeout=30)
            with pytest.raises(AuthCleanupInProgressError):
                writer_future.result(timeout=30)

        with open_test_profile_session(_BUCKET_ID):
            pending = workflow_state_repository().load()
        assert pending.auth.cleanup_intent is not None
