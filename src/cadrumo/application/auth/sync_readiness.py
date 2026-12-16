"""Secret-free requirements for starting an exact-profile AEAT synchronization."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, model_validator

from ...core.auth_provider import AuthProviderKind, ClaveMovilRoute
from ...core.config import Settings, load_settings
from ...core.identity.tax_id import same_tax_identifier
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..user_profile.projections import record_to_path_values
from .certificate_secret_backend import CertificateSecretBackendFactory
from .credentials import ActiveAuthProjectionSnapshot, active_auth_projection_span
from .operator_probe_ports import ClaveIdentityFailure, ClaveIdentityObservation, OperatorProbePorts
from .operator_probes import probe_certificate_bundle
from .operator_scope_ports import OperatorScopePorts
from .probes import ProviderProbeResult
from .sessions import ClaveAuthFacts, ClaveCredentials, clave_auth_facts_from_profile_values, resolve_clave_credentials

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority import PinnedAuthorityOperation


class AuthSyncRequirement(BaseModel):
    """One required field or local condition; contains no credential value."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    field: str
    satisfied: bool
    reason: str
    secret: bool = False


class AuthSyncReadiness(BaseModel):
    """Method-specific requirements derived from the real credential resolvers."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG
    provider: str = ""
    route: str = ""
    ready: bool = False
    requirements: tuple[AuthSyncRequirement, ...] = ()

    @model_validator(mode="after")
    def _consistent_readiness(self) -> AuthSyncReadiness:
        """Refuse a readiness claim inconsistent with its requirements."""
        if self.ready != (bool(self.requirements) and all(item.satisfied for item in self.requirements)):
            raise ValueError("sync readiness disagrees with requirements")
        return self


def build_auth_sync_readiness(
    provider: str | None = None,
    *,
    certificate_secret_backend_factory: CertificateSecretBackendFactory,
    operator_probe_ports: OperatorProbePorts,
    operator_scope_ports: OperatorScopePorts,
    operation: PinnedAuthorityOperation,
    settings: Settings | None = None,
) -> AuthSyncReadiness:
    """Inspect saved profile credentials without contacting AEAT or exposing values."""
    resolved = settings or load_settings()
    with active_auth_projection_span(
        certificate_secret_backend_factory=certificate_secret_backend_factory,
        requested_provider=provider,
        operator_scope_ports=operator_scope_ports,
        operation=operation,
        settings=resolved,
    ) as snapshot:
        values = (
            record_to_path_values(snapshot.state.active_profile_record(operation=operation))
            if snapshot.state is not None
            else {}
        )
        return project_auth_sync_readiness(
            snapshot, values=values, settings=resolved, operator_probe_ports=operator_probe_ports, authority=operation
        )


def project_auth_sync_readiness(
    snapshot: ActiveAuthProjectionSnapshot,
    *,
    values: Mapping[str, str],
    settings: Settings,
    operator_probe_ports: OperatorProbePorts,
    authority: GovernedFactSource,
) -> AuthSyncReadiness:
    """Evaluate witnessed profile facts with the same credential rules used by login."""
    resolved = settings
    facts = clave_auth_facts_from_profile_values(values)
    kind = snapshot.provider
    requirements: list[AuthSyncRequirement] = []

    def require(field: str, satisfied: bool, reason: str, *, secret: bool = False) -> None:
        requirements.append(AuthSyncRequirement(field=field, satisfied=satisfied, reason=reason, secret=secret))

    require("identity.tax_id", bool(facts.tax_id), "profile_tax_id_required")
    require("auth.provider", kind is not None, "auth_method_required")
    route = ""
    if kind is AuthProviderKind.CERTIFICATE:
        _certificate_readiness(snapshot, resolved, operator_probe_ports, require)
    elif kind is AuthProviderKind.CLAVE_MOVIL or kind is AuthProviderKind.CLAVE_PERMANENTE:
        route = _clave_readiness(snapshot, kind, facts, resolved, operator_probe_ports, require, authority=authority)
    return AuthSyncReadiness(
        provider=kind.value if kind is not None else "",
        route=route,
        ready=all(item.satisfied for item in requirements),
        requirements=tuple(requirements),
    )


class _RequirementSink(Protocol):
    def __call__(self, field: str, satisfied: bool, reason: str, *, secret: bool = False) -> None: ...


def _certificate_readiness(
    snapshot: ActiveAuthProjectionSnapshot,
    resolved: Settings,
    operator_probe_ports: OperatorProbePorts,
    require: _RequirementSink,
) -> None:
    credentials = snapshot.certificate_credentials
    path = credentials.certificate_path if credentials is not None else None
    require("certificate.file", path is not None and path.is_file(), "certificate_file_required")
    probe = probe_certificate_bundle(
        "", settings=resolved, certificate_credentials=credentials, operator_probe_ports=operator_probe_ports
    )
    healthy = probe.result in {ProviderProbeResult.OK, ProviderProbeResult.EXPIRING}
    require(
        "certificate.passphrase",
        credentials is not None and credentials.password is not None and bool(credentials.password.get_secret_value()),
        "certificate_passphrase_required",
        secret=True,
    )
    require(
        "certificate.health",
        healthy,
        probe.result.value,
    )


def _clave_readiness(
    snapshot: ActiveAuthProjectionSnapshot,
    kind: AuthProviderKind,
    facts: ClaveAuthFacts,
    resolved: Settings,
    operator_probe_ports: OperatorProbePorts,
    require: _RequirementSink,
    *,
    authority: GovernedFactSource,
) -> str:
    route = ""
    credentials = resolve_clave_credentials(kind, settings=resolved, facts=facts)
    if credentials is None:
        raise ValueError("Cl@ve credential resolver returned no credentials")
    classification = operator_probe_ports.clave_identity.classify(credentials.dni_nie, authority=authority)
    valid_identity = bool(credentials.dni_nie) and not isinstance(classification, ClaveIdentityFailure)
    # The Cl@ve identity is the profile's tax identifier, so an absent identity
    # is the missing tax identifier already required above and is not asked for
    # a second time.
    if credentials.dni_nie:
        require("identity.tax_id", valid_identity, "clave_identity_required")
        require(
            "auth.identity_alignment",
            bool(facts.tax_id) and valid_identity and same_tax_identifier(facts.tax_id, credentials.dni_nie),
            "profile_identity_must_match",
        )
    if kind is AuthProviderKind.CLAVE_MOVIL:
        return _movil_route_requirements(credentials, facts, resolved, classification, require)
    else:
        password = snapshot.clave_permanente_password
        require(
            "auth.password",
            password is not None and bool(password.get_secret_value()),
            "clave_password_required",
            secret=True,
        )
    return route


def _movil_route_requirements(
    credentials: ClaveCredentials,
    facts: ClaveAuthFacts,
    resolved: Settings,
    classification: ClaveIdentityObservation | ClaveIdentityFailure,
    require: _RequirementSink,
) -> str:
    selected_route = facts.clave_movil_route or (
        ClaveMovilRoute.APP_REQUEST if resolved.cadrumo_clave_prefer_non_qr else ClaveMovilRoute.QR
    )
    route = selected_route.value
    if selected_route is ClaveMovilRoute.APP_REQUEST:
        is_nie = not isinstance(classification, ClaveIdentityFailure) and classification.kind == "NIE"
        require(
            "auth.numero_soporte" if is_nie else "auth.fecha_validez",
            bool(credentials.numero_soporte if is_nie else credentials.fecha_validez),
            "nie_support_required" if is_nie else "dni_validity_required",
        )
    return route
