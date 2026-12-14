"""Resolve the active certificate credential from settings and workflow state."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from ...core.auth_provider import AuthProviderKind
from ...core.config import Settings, load_settings, override_settings
from ...core.errors.hierarchy import CadrumoError
from ..auth_credentials import (
    ActiveCertificateCredentials,
    unnamed_certificate_credentials,
)
from ..workflow.persistence import workflow_state_repository
from ..workflow.profile_bucket_scan import resolve_profile_bucket
from ..workflow.state_models import WorkflowState
from .certificate_secret_backend import CertificateSecretBackendFactory
from .certificate_sources import active_certificate_source
from .operator_scope import active_profile_storage_span
from .operator_scope_ports import OperatorScopePorts
from .preferences import profile_auth_provider

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation

CLAVE_PERMANENTE_PASSWORD_SECRET_NAME = "auth-provider:clave-permanente:password"  # noqa: S105 - storage key
UNNAMED_CERTIFICATE_PASSWORD_SECRET_NAME = "auth-provider:certificate:password"  # noqa: S105 - storage key


def resolve_certificate_source_secret(
    *,
    name: str,
    bucket_id: str,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings | None = None,
) -> SecretStr | None:
    """Return the passphrase registered for certificate source ``name``."""
    resolved_settings = settings or load_settings()
    return certificate_secret_backend_factory(bucket_id=bucket_id, settings=resolved_settings).get(name)


def _resolve_named_certificate_source_secret(
    *,
    name: str,
    bucket_id: str,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings,
) -> SecretStr | None:
    """Resolve one named secret through secure storage, failing closed on read errors."""
    try:
        return resolve_certificate_source_secret(
            name=name,
            bucket_id=bucket_id,
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            settings=settings,
        )
    except (OSError, CadrumoError):
        return None


@dataclass(frozen=True, slots=True)
class ActiveAuthProjectionSnapshot:
    """Route-witnessed workflow state and certificate credential projection."""

    bucket_id: str | None
    state: WorkflowState | None
    provider: AuthProviderKind | None
    certificate_credentials: ActiveCertificateCredentials | None
    clave_permanente_password: SecretStr | None = None


def _project_provider_kind(provider: str | None) -> AuthProviderKind | None:
    """Convert one selected provider id into the canonical closed kind."""
    normalized = (provider or "").strip().lower()
    if not normalized:
        return None
    try:
        return AuthProviderKind(normalized)
    except ValueError:
        return None


def _resolve_witnessed_certificate_credentials(
    state: WorkflowState,
    *,
    bucket_id: str,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings,
) -> ActiveCertificateCredentials:
    """Bind a secret to certificate metadata loaded from the witnessed bucket."""
    credentials = project_active_certificate_credentials(state, settings=settings)
    if credentials.source_name is None:
        password = resolve_certificate_source_secret(
            name=UNNAMED_CERTIFICATE_PASSWORD_SECRET_NAME,
            bucket_id=bucket_id,
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            settings=settings,
        )
        return credentials.model_copy(update={"password": password or credentials.password})
    password = _resolve_named_certificate_source_secret(
        name=credentials.source_name,
        bucket_id=bucket_id,
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        settings=settings,
    )
    return credentials.model_copy(update={"password": password})


def _bucket_has_a_committed_capsule(bucket_id: str) -> bool:
    """Report whether ``bucket_id`` resolves to a committed profile capsule.

    The same resolution the profile-health assessment uses, so a projection and
    the verdict it carries cannot disagree about whether the pointer resolves.
    """
    return resolve_profile_bucket(bucket_id) is not None


def _stateless_auth_projection_snapshot(
    *,
    bucket_id: str | None,
    provider_name: str | None,
    settings: Settings,
) -> ActiveAuthProjectionSnapshot:
    """Build the no-workflow-state snapshot used for absent or dangling routes."""
    provider = _project_provider_kind(provider_name)
    return ActiveAuthProjectionSnapshot(
        bucket_id=bucket_id,
        state=None,
        provider=provider,
        certificate_credentials=(
            unnamed_certificate_credentials(settings) if provider is AuthProviderKind.CERTIFICATE else None
        ),
    )


def _witnessed_auth_projection_snapshot(
    state: WorkflowState,
    *,
    bucket_id: str,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    requested_provider: str | None,
    fallback_provider: str | None,
    settings: Settings,
    operation: PinnedAuthorityOperation,
) -> ActiveAuthProjectionSnapshot:
    """Build a credential projection from state loaded inside the active route."""
    from ..user_profile.projections import record_to_path_values

    record = state.active_profile_record(operation=operation)
    preference = profile_auth_provider(record_to_path_values(record))
    persisted = state.auth.provider
    # A persisted selection the projection cannot honour stays unconfigured;
    # the deployment default only stands in when nothing was ever selected.
    provider = _project_provider_kind(
        requested_provider or (preference.value if preference is not None else None) or persisted or fallback_provider
    )
    credentials = (
        _resolve_witnessed_certificate_credentials(
            state,
            bucket_id=bucket_id,
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            settings=settings,
        )
        if provider is AuthProviderKind.CERTIFICATE
        else None
    )
    return ActiveAuthProjectionSnapshot(
        bucket_id=bucket_id,
        state=state,
        provider=provider,
        certificate_credentials=credentials,
        clave_permanente_password=(
            resolve_certificate_source_secret(
                name=CLAVE_PERMANENTE_PASSWORD_SECRET_NAME,
                bucket_id=bucket_id,
                certificate_secret_backend_factory=certificate_secret_backend_factory,
                settings=settings,
            )
            or settings.cadrumo_clave_permanente_password
            if provider is AuthProviderKind.CLAVE_PERMANENTE
            else None
        ),
    )


@contextmanager
def active_auth_projection_span(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings | None = None,
    requested_provider: str | None = None,
    fallback_provider: str | None = None,
    operator_scope_ports: OperatorScopePorts,
    operation: PinnedAuthorityOperation,
) -> Generator[ActiveAuthProjectionSnapshot]:
    """Pin one active route while loading state, provider, credentials, and consumers.

    ``requested_provider`` has explicit operator precedence. ``fallback_provider``
    applies only when neither the operator nor the witnessed profile has
    selected a provider. Status/test callers omit the fallback so they never
    invent configuration; login/preflight can apply their established default
    without reopening the route.
    """
    resolved = settings or load_settings()
    with active_profile_storage_span(resolved, operator_scope_ports=operator_scope_ports) as bucket_id:
        if bucket_id is None:
            yield _stateless_auth_projection_snapshot(
                bucket_id=None,
                provider_name=requested_provider or fallback_provider,
                settings=resolved,
            )
            return
        if not _bucket_has_a_committed_capsule(bucket_id):
            # An active-profile pointer whose bucket carries no committed
            # capsule is a state the health assessment is built to REPORT --
            # it declares a dangling-pointer status for exactly this. Reading
            # workflow state to describe it would open that bucket's database,
            # which the storage layer refuses because a bucket exists only once
            # its capsule is published, so the surface asking the question
            # would raise instead of answering it. The stateless snapshot below
            # is the same shape already used when no profile resolves at all;
            # the bucket id is retained so the verdict can still name it.
            yield _stateless_auth_projection_snapshot(
                bucket_id=bucket_id,
                provider_name=requested_provider or fallback_provider,
                settings=resolved,
            )
            return
        with override_settings(cadrumo_active_profile=bucket_id):
            state = workflow_state_repository().load()
            snapshot = _witnessed_auth_projection_snapshot(
                state,
                bucket_id=bucket_id,
                certificate_secret_backend_factory=certificate_secret_backend_factory,
                requested_provider=requested_provider,
                fallback_provider=fallback_provider,
                settings=resolved,
                operation=operation,
            )
            with override_settings(cadrumo_clave_permanente_password=snapshot.clave_permanente_password):
                yield snapshot


def resolve_active_provider_kind(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings | None = None,
    requested_provider: str | None = None,
    fallback_provider: str | None = None,
    operator_scope_ports: OperatorScopePorts,
    operation: PinnedAuthorityOperation,
) -> AuthProviderKind | None:
    """Resolve the provider kind the operator's persisted selection names.

    This is the one reader of "which provider is configured", shared by the
    operator login surface and the live-read session bring-up so the two
    cannot disagree: the precedence is an explicit ``requested_provider``,
    then the encrypted profile preference written by authentication configuration, then
    ``fallback_provider``. :class:`Settings` is a fallback, never an
    override, because the persisted selection is the operator's recorded
    decision while a settings value is only a deployment default.

    Failures are not swallowed: a locked or unreadable bucket propagates
    rather than falling through to the fallback, because silently resolving
    a provider the operator did not choose is the defect this reader exists
    to remove.
    """
    with active_auth_projection_span(
        settings=settings or load_settings(),
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        requested_provider=requested_provider,
        fallback_provider=fallback_provider,
        operator_scope_ports=operator_scope_ports,
        operation=operation,
    ) as snapshot:
        return snapshot.provider


def resolve_active_certificate_credentials(
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    settings: Settings | None = None,
    operator_scope_ports: OperatorScopePorts,
    operation: PinnedAuthorityOperation,
) -> ActiveCertificateCredentials:
    """Resolve the exact certificate credential selected for the active profile."""
    resolved = settings or load_settings()
    try:
        with active_auth_projection_span(
            certificate_secret_backend_factory=certificate_secret_backend_factory,
            settings=resolved,
            requested_provider="certificate",
            operator_scope_ports=operator_scope_ports,
            operation=operation,
        ) as snapshot:
            if snapshot.state is None:
                return unnamed_certificate_credentials(resolved)
            return snapshot.certificate_credentials or ActiveCertificateCredentials()
    except (OSError, CadrumoError):
        return ActiveCertificateCredentials()


def project_active_certificate_credentials(
    state: WorkflowState,
    *,
    settings: Settings,
) -> ActiveCertificateCredentials:
    """Project selected certificate metadata without reading secure storage.

    Caller-supplied workflow state carries no storage-route provenance.  This
    boundary therefore never accepts a bucket identifier and always leaves a
    selected named source's password absent.  Secret-bearing credentials must
    be obtained through :func:`resolve_active_certificate_credentials`, which
    loads the workflow state inside its own witnessed active-profile span.
    """
    active_record = active_certificate_source(state)
    if active_record is None:
        certificate_path = settings.cadrumo_certificate_path
        if certificate_path is None and (state.auth.certificate_path is not None and state.auth.certificate_path):
            certificate_path = Path(state.auth.certificate_path)
        credentials = unnamed_certificate_credentials(settings)
        return credentials.model_copy(update={"certificate_path": certificate_path})
    return ActiveCertificateCredentials(
        certificate_path=Path(active_record.certificate_path),
        password=None,
        friendly_name=active_record.friendly_name,
        source_name=active_record.name,
    )


__all__ = [
    "ActiveAuthProjectionSnapshot",
    "active_auth_projection_span",
    "project_active_certificate_credentials",
    "resolve_active_certificate_credentials",
    "resolve_active_provider_kind",
    "resolve_certificate_source_secret",
]
