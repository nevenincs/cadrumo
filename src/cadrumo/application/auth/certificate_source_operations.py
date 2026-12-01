"""Operator-facing certificate-source registry verbs for the config CLI.

Wraps the pure :mod:`~application.auth.certificate_sources` state
transformations with the same active-bucket gating, secure-object
persistence, and typed bucket-event emission that
:func:`~application.auth.operator.configure_operator_auth` uses, so registering,
listing, selecting, or removing a named certificate source is exposed
through ``cadrumo-runtime config auth certificate ...`` with identical safety
guarantees.

:func:`~application.auth.certificate_source_operations.check_operator_certificate_sources` extends the registry with
expiry/rotation awareness: it re-runs the same local PKCS#12 health
probe the single-certificate ``auth test`` path already performs
(:mod:`~application.auth.operator_probes`) against every registered
source rather than only the active ``certificate_path``, so a representative
managing several apoderado certificates gets a renewal reminder for
each one individually.

See Also:
    :mod:`~application.auth.certificate_sources`
        Pure :class:`~application.workflow.state_models.WorkflowState` transformations
        this module persists.
    :func:`~application.auth.operator.configure_operator_auth`
        Sibling operator verb configuring the active auth *provider*;
        this module manages named certificate *sources* within the
        certificate provider.
    :func:`~application.auth.operator_probes.probe_certificate_bundle`
        Sibling single-certificate expiry probe this module's
        :func:`~application.auth.certificate_source_operations.check_operator_certificate_sources` reuses per named
        source.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from ...core.config import Settings, load_settings
from ...core.errors.hierarchy import CadrumoError, InternalInvariantError
from ...core.external_constants import UTF_8_ENCODING
from ...core.hashing import sha256_hex
from ...core.time.clock import now
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ..auth_credentials import (
    ActiveCertificateCredentials,
)
from .certificate_secret_backend import CertificateSecretBackend, CertificateSecretBackendFactory
from .certificate_sources import (
    active_certificate_source,
    auth_state,
    list_certificate_sources,
    register_certificate_source,
    remove_certificate_source,
    select_certificate_source,
)
from .credentials import resolve_certificate_source_secret
from .models import (
    CertificateSecretMutationEventKind,
    CertificateSecretMutationIntent,
)
from .mutation import AuthBucketEventSpec, build_auth_bucket_events
from .operator_probe_ports import OperatorProbePorts
from .operator_probes import probe_certificate_bundle
from .operator_results import (
    AuthConfigureDanglingActiveProfileError,
    AuthConfigureNoActiveBucketError,
    CertificateSourceCheckEntry,
    CertificateSourceCheckReport,
    CertificateSourceListResult,
    CertificateSourceMutationResult,
    CertificateSourceNotFoundError,
    CertificateSourcePayload,
    CertificateSourceSecretMutationResult,
)
from .operator_scope import (
    active_profile_storage_span,
    assert_auth_cleanup_not_in_progress,
    assert_auth_recovery_not_in_progress,
    assert_certificate_secret_mutation_not_in_progress,
    auth_mutation_span,
)
from .operator_scope_ports import OperatorScopePorts
from .probes import PROBE_RESULTS_NEEDING_ATTENTION

if TYPE_CHECKING:
    from datetime import datetime

    from ...domain.buckets.event import BucketEvent, BucketEventType
    from ..workflow.persistence import WorkflowStateRepository
    from ..workflow.state_models import WorkflowState


def _gate_active_bucket(*, operation: PinnedAuthorityOperation) -> str:
    """Resolve the active bucket id or raise the shared refusal errors.

    Mirrors the gating :func:`~application.auth.operator.configure_operator_auth`
    performs so a certificate-source mutation cannot land against a
    missing or dangling active profile.

    Returns:
        The active bucket id.
    """
    from ...core.bucket_pointer import resolve_active_bucket_id
    from ..workflow.persistence import workflow_state_repository
    from ..workflow.profile_health import RECORD_FAULT_STATUSES, assess_active_profile_health

    if resolve_active_bucket_id() is None:
        raise AuthConfigureNoActiveBucketError(
            translated_message="application.auth.operator.errors.no_active_bucket",
        )
    state_repo = workflow_state_repository()
    current_state = state_repo.load()
    profile_health = assess_active_profile_health(current_state, operation=operation)
    active_bucket_id = profile_health.active_profile
    if active_bucket_id is None:
        raise AuthConfigureNoActiveBucketError(
            translated_message="application.auth.operator.errors.no_active_bucket",
        )
    if profile_health.status == "dangling_pointer":
        raise AuthConfigureDanglingActiveProfileError(
            translated_message="application.auth.operator.errors.dangling_active_profile",
            context={"active_profile": active_bucket_id},
            precondition_verdict=profile_health.precondition_verdict,
        )
    if profile_health.status in RECORD_FAULT_STATUSES:
        raise AuthConfigureDanglingActiveProfileError(
            translated_message="application.auth.operator.errors.unreadable_active_profile",
            context={
                "active_profile": active_bucket_id,
                "status": profile_health.status,
            },
            precondition_verdict=profile_health.precondition_verdict,
        )
    return active_bucket_id


@contextmanager
def _certificate_mutation_span(
    *,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
    resume_certificate_secret: bool = False,
) -> Generator[str]:
    """Open the active bucket and serialize one certificate auth mutation."""
    settings = load_settings()
    with active_profile_storage_span(settings, operator_scope_ports=operator_scope_ports) as bucket_id:
        if bucket_id is None:
            raise AuthConfigureNoActiveBucketError(
                translated_message="application.auth.operator.errors.no_active_bucket",
            )
        with auth_mutation_span(
            settings=settings,
            bucket_id=bucket_id,
            operator_scope_ports=operator_scope_ports,
        ):
            active_bucket_id = _gate_active_bucket(operation=operation)
            from ..workflow.persistence import workflow_state_repository

            current = workflow_state_repository().load()
            if resume_certificate_secret:
                assert_auth_cleanup_not_in_progress(current)
            else:
                assert_auth_recovery_not_in_progress(current)
            yield active_bucket_id


def _persist_with_event(
    *,
    active_bucket_id: str,
    transform: Callable[[WorkflowState], WorkflowState],
    event_type: BucketEventType,
    object_id: str,
    payload: dict[str, str],
) -> WorkflowState:
    from ..workflow.persistence import workflow_state_repository

    occurred_at = now()
    state_repo = workflow_state_repository()
    return state_repo.update_with_bucket_events(
        lambda current: (
            transform(_state_without_pending_auth_recovery(current)),
            build_auth_bucket_events(
                bucket_id=active_bucket_id,
                events=(
                    AuthBucketEventSpec(
                        event_type,
                        object_id,
                        payload,
                        occurred_at,
                    ),
                ),
            ),
        ),
    )


def _state_without_pending_auth_recovery(state: WorkflowState) -> WorkflowState:
    """Return ``state`` only when no resumable auth operation owns the bucket."""
    assert_auth_recovery_not_in_progress(state)
    return state


def register_operator_certificate_source(
    *,
    name: str,
    certificate_path: Path,
    friendly_name: str | None = None,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
) -> CertificateSourceMutationResult:
    """Register (or re-point) a named certificate source for the active profile.

    Raises:
        AuthConfigureNoActiveBucketError: When no active profile bucket
            exists yet.
        AuthConfigureDanglingActiveProfileError: When the active-profile
            pointer does not resolve to a registered bucket.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceMutationResult`.
    """
    from ...domain.buckets.event import BucketEventType

    with _certificate_mutation_span(operation=operation, operator_scope_ports=operator_scope_ports) as active_bucket_id:
        _persist_with_event(
            active_bucket_id=active_bucket_id,
            transform=lambda state: register_certificate_source(
                state,
                name=name,
                certificate_path=certificate_path,
                friendly_name=friendly_name,
            ),
            event_type=BucketEventType.AUTH_CERTIFICATE_SOURCE_REGISTERED,
            object_id=name.strip(),
            payload={"name": name.strip(), "certificate_path": str(certificate_path)},
        )
    return CertificateSourceMutationResult(name=name.strip(), certificate_path=str(certificate_path))


def list_operator_certificate_sources(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_scope_ports: OperatorScopePorts,
    settings: Settings | None = None,
) -> CertificateSourceListResult:
    """Return every registered certificate source for the active profile.

    Whether a source holds a password is read from the same per-source secure
    store the password mutations write, under the source's name. A store that
    cannot be read fails the listing rather than reporting no password.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceListResult`.
    """
    from ..workflow.persistence import workflow_state_repository

    resolved_settings = settings or load_settings()
    with active_profile_storage_span(
        resolved_settings,
        operator_scope_ports=operator_scope_ports,
    ) as active_bucket_id:
        if active_bucket_id is None:
            return CertificateSourceListResult()
        state = workflow_state_repository().load()
        active_record = active_certificate_source(state)
        active_name = active_record.name if active_record is not None else None
        backend = certificate_secret_backend_factory(bucket_id=active_bucket_id, settings=resolved_settings)
        return CertificateSourceListResult(
            sources=tuple(
                CertificateSourcePayload(
                    name=record.name,
                    certificate_path=record.certificate_path,
                    friendly_name=record.friendly_name or "",
                    active=record.name == active_name,
                    registered_at=record.registered_at.isoformat(),
                    has_secret=backend.get(record.name) is not None,
                )
                for record in list_certificate_sources(state)
            ),
            active_source=active_name or "",
        )


def select_operator_certificate_source(
    *,
    name: str,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
) -> CertificateSourceMutationResult:
    """Mark ``name`` the active certificate source for the active profile.

    The canonical credential resolver reads the selected registry record
    directly; no duplicate path mirror is written.

    Raises:
        AuthConfigureNoActiveBucketError: When no active profile bucket
            exists yet.
        AuthConfigureDanglingActiveProfileError: When the active-profile
            pointer does not resolve to a registered bucket.
        CertificateSourceNotFoundError: When ``name`` is not registered.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceMutationResult`.
    """
    from ...domain.buckets.event import BucketEventType

    normalized_name = name.strip()
    with _certificate_mutation_span(operation=operation, operator_scope_ports=operator_scope_ports) as active_bucket_id:
        from ..workflow.persistence import workflow_state_repository

        current = workflow_state_repository().load()
        record = current.auth.certificate_sources.get(normalized_name)
        if record is None:
            raise CertificateSourceNotFoundError(
                translated_message="application.auth.operator.errors.certificate_source_not_found",
                context={"name": normalized_name},
            )
        next_state = _persist_with_event(
            active_bucket_id=active_bucket_id,
            transform=lambda state: select_certificate_source(state, name=normalized_name),
            event_type=BucketEventType.AUTH_CERTIFICATE_SOURCE_SELECTED,
            object_id=normalized_name,
            payload={"name": normalized_name, "certificate_path": record.certificate_path},
        )
        record = next_state.auth.certificate_sources[normalized_name]
    return CertificateSourceMutationResult(
        name=name.strip(),
        certificate_path=record.certificate_path,
        active=True,
    )


def remove_operator_certificate_source(
    *,
    name: str,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
) -> CertificateSourceMutationResult:
    """Remove the named certificate source from the active profile's registry.

    A ``name`` that is not registered is a no-op (``removed=False``), not
    an error, matching the idempotent-removal convention used elsewhere
    in the auth surface.

    Raises:
        AuthConfigureNoActiveBucketError: When no active profile bucket
            exists yet.
        AuthConfigureDanglingActiveProfileError: When the active-profile
            pointer does not resolve to a registered bucket.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceMutationResult`.
    """
    from ...domain.buckets.event import BucketEventType
    from ..workflow.persistence import workflow_state_repository

    normalized_name = name.strip()
    with _certificate_mutation_span(operation=operation, operator_scope_ports=operator_scope_ports) as active_bucket_id:
        current_state = workflow_state_repository().load()
        removed = normalized_name in current_state.auth.certificate_sources
        if removed:
            _persist_with_event(
                active_bucket_id=active_bucket_id,
                transform=lambda state: remove_certificate_source(state, name=normalized_name)[0],
                event_type=BucketEventType.AUTH_CERTIFICATE_SOURCE_REMOVED,
                object_id=normalized_name,
                payload={"name": normalized_name},
            )
    return CertificateSourceMutationResult(name=name.strip(), removed=removed)


def check_operator_certificate_sources(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_probe_ports: OperatorProbePorts,
    operator_scope_ports: OperatorScopePorts,
    settings: Settings | None = None,
) -> CertificateSourceCheckReport:
    """Classify expiry/rotation health for every registered certificate source.

    Reuses the same local PKCS#12 probe
    (:func:`~application.auth.operator_probes.probe_certificate_bundle`)
    the single-certificate ``auth test`` path already runs — classifying
    ``ok`` / ``expiring`` / ``expired`` / ``corrupt`` / ``unreadable`` /
    ``file_missing`` — but applies it to every named source in the
    registry rather than only the active ``certificate_path``. A representative
    with several apoderado certificates therefore gets one renewal
    reminder per entity, not only for whichever certificate happens to
    be selected.

    Every named source's passphrase resolves only through
    :func:`~application.auth.credentials.resolve_certificate_source_secret` (through the
    per-source secure-storage backend). An
    absent secret or secure-storage read failure is projected explicitly
    as ``None`` so the probe fails closed; a named source never inherits
    the global
    :attr:`~core.config.Settings.cadrumo_certificate_password_secret`.
    The unnamed Settings credential remains the supported single-certificate
    contract only when no named source is selected and therefore is never part
    of this registry-wide check.

    This is a pure read: it opens the explicit or active profile's storage
    session when needed, but it never mutates state or emits a bucket event.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceCheckReport` with one
        :class:`~application.auth.operator_results.CertificateSourceCheckEntry` per
        registered source, sorted by name (matching
        :func:`~application.auth.certificate_source_operations.list_operator_certificate_sources`).
    """
    from ..workflow.persistence import workflow_state_repository

    resolved_settings = settings or load_settings()
    with active_profile_storage_span(
        resolved_settings,
        operator_scope_ports=operator_scope_ports,
    ) as active_bucket_id:
        if active_bucket_id is None:
            return CertificateSourceCheckReport(entries=(), has_warnings=False)
        state = workflow_state_repository().load()
        active_record = active_certificate_source(state)
        active_name = active_record.name if active_record is not None else None
        sources = list_certificate_sources(state)
        entries: list[CertificateSourceCheckEntry] = []
        has_warnings = False
        for record in sources:
            try:
                per_source_secret = resolve_certificate_source_secret(
                    name=record.name,
                    bucket_id=active_bucket_id,
                    certificate_secret_backend_factory=certificate_secret_backend_factory,
                    settings=resolved_settings,
                )
            except (OSError, CadrumoError):
                per_source_secret = None
            credentials = ActiveCertificateCredentials(
                certificate_path=Path(record.certificate_path),
                password=per_source_secret,
                friendly_name=record.friendly_name,
                source_name=record.name,
            )
            outcome = probe_certificate_bundle(
                record.certificate_path,
                settings=resolved_settings,
                certificate_credentials=credentials,
                operator_probe_ports=operator_probe_ports,
            )
            if outcome.result in PROBE_RESULTS_NEEDING_ATTENTION:
                has_warnings = True
            entries.append(
                CertificateSourceCheckEntry(
                    name=record.name,
                    certificate_path=record.certificate_path,
                    friendly_name=record.friendly_name or "",
                    active=record.name == active_name,
                    result=outcome.result,
                    summary=outcome.summary,
                    days_until_expiry=outcome.days_until_expiry,
                ),
            )
        return CertificateSourceCheckReport(entries=tuple(entries), has_warnings=has_warnings)


def set_operator_certificate_source_secret(
    *,
    name: str,
    secret: SecretStr,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
) -> CertificateSourceSecretMutationResult:
    """Set (or rotate) the passphrase for a registered certificate source.

    The named source MUST already be registered
    (:func:`~application.auth.certificate_source_operations.register_operator_certificate_source`) — a secret is bound
    to an existing source, never freestanding. The secret always persists
    to the sole encrypted secure-storage backend; there is no backend
    choice. The secret itself is never persisted to
    :class:`~application.workflow.state_models.WorkflowState` or emitted in the mutation
    result; only whether one is now present.

    Raises:
        AuthConfigureNoActiveBucketError: When no active profile bucket
            exists yet.
        AuthConfigureDanglingActiveProfileError: When the active-profile
            pointer does not resolve to a registered bucket.
        CertificateSourceNotFoundError: When ``name`` is not registered.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceSecretMutationResult`.
    """
    from ..workflow.persistence import workflow_state_repository

    normalized_name = name.strip()
    with _certificate_mutation_span(
        operation=operation,
        operator_scope_ports=operator_scope_ports,
        resume_certificate_secret=True,
    ) as active_bucket_id:
        backend = certificate_secret_backend_factory(bucket_id=active_bucket_id, settings=load_settings())
        repository = workflow_state_repository()
        intent = _prepare_certificate_secret_mutation(
            repository=repository,
            backend=backend,
            active_bucket_id=active_bucket_id,
            source_name=normalized_name,
            removing=False,
            secret=secret,
        )
        if intent is None:
            raise InternalInvariantError("certificate secret set prepared no durable mutation intent")
        _complete_certificate_secret_mutation(
            repository=repository,
            backend=backend,
            intent=intent,
            secret=secret,
        )
        _finalize_certificate_secret_mutation(repository=repository, intent=intent)
    return CertificateSourceSecretMutationResult(
        name=normalized_name,
        has_secret=True,
        rotated=intent.event_kind is CertificateSecretMutationEventKind.ROTATED,
    )


def remove_operator_certificate_source_secret(
    *,
    name: str,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operation: PinnedAuthorityOperation,
    operator_scope_ports: OperatorScopePorts,
) -> CertificateSourceSecretMutationResult:
    """Remove the persisted passphrase for a registered certificate source.

    A ``name`` with no registered secret is a no-op (``removed=False``),
    matching the idempotent-removal convention used elsewhere on the
    auth surface. The removal always targets the sole encrypted
    secure-storage backend; there is no backend choice and no keyring
    cleanup path.

    Raises:
        AuthConfigureNoActiveBucketError: When no active profile bucket
            exists yet.
        AuthConfigureDanglingActiveProfileError: When the active-profile
            pointer does not resolve to a registered bucket.

    Returns:
        A :class:`~application.auth.operator_results.CertificateSourceSecretMutationResult`.
    """
    normalized_name = name.strip()
    with _certificate_mutation_span(
        operation=operation,
        operator_scope_ports=operator_scope_ports,
        resume_certificate_secret=True,
    ) as active_bucket_id:
        from ..workflow.persistence import workflow_state_repository

        backend = certificate_secret_backend_factory(bucket_id=active_bucket_id, settings=load_settings())
        repository = workflow_state_repository()
        intent = _prepare_certificate_secret_mutation(
            repository=repository,
            backend=backend,
            active_bucket_id=active_bucket_id,
            source_name=normalized_name,
            removing=True,
            secret=None,
        )
        if intent is not None:
            _complete_certificate_secret_mutation(
                repository=repository,
                backend=backend,
                intent=intent,
                secret=None,
            )
            _finalize_certificate_secret_mutation(repository=repository, intent=intent)
    return CertificateSourceSecretMutationResult(
        name=normalized_name,
        has_secret=False,
        removed=intent is not None and intent.prior_present,
    )


def _auth_state_certificate_sources(state: WorkflowState) -> dict[str, object]:
    return dict(auth_state(state).certificate_sources)


def _pending_intent_resumes(
    existing: CertificateSecretMutationIntent,
    *,
    backend: CertificateSecretBackend,
    source_name: str,
    removing: bool,
    secret: SecretStr | None,
) -> bool:
    """Report whether a durable pending intent is the one this call resumes.

    A resumable intent names the same source, carries the matching event kind
    for the requested direction, and — for a set or rotate — was requested with
    the same secret witness.
    """
    matching_kind = (
        existing.event_kind is CertificateSecretMutationEventKind.REMOVED
        if removing
        else existing.event_kind
        in {
            CertificateSecretMutationEventKind.SET,
            CertificateSecretMutationEventKind.ROTATED,
        }
    )
    matching_request = (
        True
        if removing
        else (secret is not None and existing.request_witness == backend.request_witness(source_name, secret))
    )
    return existing.source_name == source_name and matching_kind and matching_request


def _new_certificate_secret_mutation_intent(
    *,
    backend: CertificateSecretBackend,
    active_bucket_id: str,
    source_name: str,
    removing: bool,
    secret: SecretStr | None,
    prior_present: bool,
    started_at: datetime,
) -> CertificateSecretMutationIntent:
    """Build the secret-free durable intent for one certificate-secret mutation."""
    event_kind = (
        CertificateSecretMutationEventKind.REMOVED
        if removing
        else (CertificateSecretMutationEventKind.ROTATED if prior_present else CertificateSecretMutationEventKind.SET)
    )
    operation_material = "|".join(
        (
            active_bucket_id,
            source_name,
            event_kind.value,
            started_at.isoformat(),
        ),
    )
    return CertificateSecretMutationIntent(
        operation_id=sha256_hex(operation_material.encode(UTF_8_ENCODING)),
        bucket_id=active_bucket_id,
        source_name=source_name,
        event_kind=event_kind,
        started_at=started_at,
        prior_present=prior_present,
        request_witness=(None if secret is None else backend.request_witness(source_name, secret)),
    )


def _prepare_certificate_secret_mutation(
    *,
    repository: WorkflowStateRepository,
    backend: CertificateSecretBackend,
    active_bucket_id: str,
    source_name: str,
    removing: bool,
    secret: SecretStr | None,
) -> CertificateSecretMutationIntent | None:
    """Persist or resume the secret-free intent for one certificate-secret mutation."""
    started_at = now()

    def prepare(state: WorkflowState) -> WorkflowState:
        assert_auth_cleanup_not_in_progress(state)
        existing = state.auth.certificate_secret_mutation_intent
        if existing is not None:
            if not _pending_intent_resumes(
                existing,
                backend=backend,
                source_name=source_name,
                removing=removing,
                secret=secret,
            ):
                assert_certificate_secret_mutation_not_in_progress(state)
                raise AssertionError("pending certificate-secret intent did not refuse")
            return state
        if not removing and source_name not in _auth_state_certificate_sources(state):
            raise CertificateSourceNotFoundError(
                translated_message="application.auth.operator.errors.certificate_source_not_found",
                context={"name": source_name},
            )
        prior_present = backend.get(source_name) is not None
        if removing and not prior_present:
            return state
        intent = _new_certificate_secret_mutation_intent(
            backend=backend,
            active_bucket_id=active_bucket_id,
            source_name=source_name,
            removing=removing,
            secret=secret,
            prior_present=prior_present,
            started_at=started_at,
        )
        return state.model_copy(
            update={
                "auth": state.auth.model_copy(
                    update={"certificate_secret_mutation_intent": intent},
                ),
            },
        )

    prepared = repository.update(prepare)
    return prepared.auth.certificate_secret_mutation_intent


def _complete_certificate_secret_mutation(
    *,
    repository: WorkflowStateRepository,
    backend: CertificateSecretBackend,
    intent: CertificateSecretMutationIntent,
    secret: SecretStr | None,
) -> None:
    """Complete the secure-storage effect and persist its non-secret witness."""
    if intent.completion_witness is None:
        if intent.event_kind is CertificateSecretMutationEventKind.REMOVED:
            backend.remove(intent.source_name)
            completion_witness = f"secret-absent:{intent.operation_id}"
        else:
            if secret is None:
                raise InternalInvariantError("certificate secret set recovery requires the retried secret")
            if intent.request_witness != backend.request_witness(intent.source_name, secret):
                raise InternalInvariantError("certificate secret retry does not match durable intent")
            if backend.mutation_operation_id(intent.source_name) != intent.operation_id:
                backend.set(
                    intent.source_name,
                    secret,
                    operation_id=intent.operation_id,
                    occurred_at=intent.started_at,
                )
            completion_witness = f"secret-record:{intent.operation_id}"

        def mark_completed(state: WorkflowState) -> WorkflowState:
            current = state.auth.certificate_secret_mutation_intent
            if current is None or current.operation_id != intent.operation_id:
                raise InternalInvariantError("certificate-secret mutation intent changed during completion")
            if current.completion_witness is not None:
                return state
            completed = current.model_copy(
                update={"completion_witness": completion_witness},
            )
            return state.model_copy(
                update={
                    "auth": state.auth.model_copy(
                        update={"certificate_secret_mutation_intent": completed},
                    ),
                },
            )

        repository.update(mark_completed)


def _finalize_certificate_secret_mutation(
    *,
    repository: WorkflowStateRepository,
    intent: CertificateSecretMutationIntent,
) -> None:
    """Atomically append the original stable event and clear its durable intent."""
    from ...domain.buckets.event import BucketEventType

    event_types = {
        CertificateSecretMutationEventKind.SET: BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_SET,
        CertificateSecretMutationEventKind.ROTATED: BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_ROTATED,
        CertificateSecretMutationEventKind.REMOVED: BucketEventType.AUTH_CERTIFICATE_SOURCE_SECRET_REMOVED,
    }

    def finalize(state: WorkflowState) -> tuple[WorkflowState, tuple[BucketEvent, ...]]:
        current = state.auth.certificate_secret_mutation_intent
        if current is None or current.operation_id != intent.operation_id:
            raise InternalInvariantError("certificate-secret mutation intent changed during finalization")
        if current.completion_witness is None:
            raise InternalInvariantError("certificate-secret mutation has no completion witness")
        updated = state.model_copy(
            update={
                "auth": state.auth.model_copy(
                    update={"certificate_secret_mutation_intent": None},
                ),
            },
        )
        events = build_auth_bucket_events(
            bucket_id=current.bucket_id,
            events=(
                AuthBucketEventSpec(
                    event_types[current.event_kind],
                    current.source_name,
                    {
                        "name": current.source_name,
                        "operation_id": current.operation_id,
                    },
                    current.started_at,
                ),
            ),
        )
        return updated, events

    repository.update_with_bucket_events(finalize)


__all__ = [
    "check_operator_certificate_sources",
    "list_operator_certificate_sources",
    "register_operator_certificate_source",
    "remove_operator_certificate_source",
    "remove_operator_certificate_source_secret",
    "select_operator_certificate_source",
    "set_operator_certificate_source_secret",
]
