"""Canonical registered auth operations composed from existing authorities."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, model_validator

from ...core.async_cleanup import await_cancellation_complete
from ...core.auth_provider import AuthProviderKind, ClaveMovilRoute
from ...core.bucket_pointer import require_active_bucket_id
from ...core.hashing import reject_duplicate_json_members, reject_json_constant
from ...core.hex import Hex64Str
from ...core.models import STRICT_FROZEN_CONFIG, STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    EFFECTS_WITHOUT_PARTIAL_COMMIT,
    OperationCancellation,
    OperationClosePolicy,
    OperationDeadline,
    OperationDurability,
    OperationEffect,
    OperationInteractionKind,
    profile_id_of_operation_subject,
    profile_operation_subject,
)
from ...core.operator_progress import AEAT_SIGN_IN_PHASE_CODE
from ...core.time.clock import now
from ..operations.capabilities import (
    OperationBaselinePolicy,
    OperationCapabilities,
    OperationConflictScope,
    OperationReplayPolicy,
    OperationRequestStoragePolicy,
    OperationSensitiveInputPolicy,
)
from ..operations.models import OperationIdentity, OperationRequest
from ..operations.operation_definition import OperationDefinition, OperationExecutorFactory
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.registry import (
    OperationPublicDefinitionRegistrationV1,
    OperationReconciliationPolicy,
    OperationSchemaBindingV1,
)
from ..operations.secret_submission import OperationEphemeralSecretDeclaration
from ..operations.subject_reference import OperationSubjectReferenceV1
from ..user_profile.capsule_record import ProfileRecordConflictError
from ..user_profile.passphrase_rotation import (
    ProfilePassphraseRotationError,
    ProfilePassphraseRotationOutcome,
    rotate_profile_passphrase,
)
from ..user_profile.stale_revision import profile_stale_revision_refusal
from .certificate_secret_backend import CertificateSecretBackendFactory
from .credential_operations import (
    AUTH_CREDENTIAL_INPUT_KIND,
    AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
    AuthCredentialSaveExecutor,
    AuthCredentialSaveRequest,
    AuthCredentialSaveResult,
    resolve_auth_credential_access,
)
from .operator_probe_ports import OperatorProbePorts
from .operator_results import AuthConfigureResult, AuthLoginResult, AuthLogoutResult, AuthResetResult
from .operator_scope_ports import OperatorScopePorts
from .protocols import BrowserSessionFactoryPort

AUTH_CONFIGURE_OPERATION_DEFINITION_ID = "auth.provider.configure"
AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID = "auth.session.acquire"
AUTH_LOGOUT_OPERATION_DEFINITION_ID = "auth.session.logout"
AUTH_RESET_OPERATION_DEFINITION_ID = "auth.session.reset"
PROFILE_ROTATION_OPERATION_DEFINITION_ID = "auth.profile.passphrase-rotate"
_PROFILE_ROTATION_KIND = "profile.passphrase.rotation"
#: Outer finalizers receive only the invocation identity, never the executor's
#: supervisor-owned capabilities.
type ProfileRotationFinalizer = Callable[[OperationIdentity, ProfilePassphraseRotationOutcome], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class AuthOperationPorts:
    """Outer capabilities the auth executors reach local custody and AEAT through."""

    certificate_secret_backend_factory: CertificateSecretBackendFactory
    browser_session_factory: BrowserSessionFactoryPort
    operator_probe_ports: OperatorProbePorts
    operator_scope_ports: OperatorScopePorts


class AuthConfigureOperationRequest(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    provider: AuthProviderKind
    certificate_path: Path | None = None
    clave_movil_route: ClaveMovilRoute | None = None
    expected_profile_revision: int | None = Field(default=None, ge=0)
    expected_profile_digest: Hex64Str | None = None

    @model_validator(mode="after")
    def _complete_baseline(self) -> AuthConfigureOperationRequest:
        if (self.expected_profile_revision is None) != (self.expected_profile_digest is None):
            raise ValueError("authentication edit requires a complete baseline")
        if self.clave_movil_route is not None and self.provider is not AuthProviderKind.CLAVE_MOVIL:
            raise ValueError("Cl@ve Móvil route requires the Cl@ve Móvil provider")
        return self


class AuthSessionAcquireOperationRequest(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    provider: AuthProviderKind | None = None
    fresh: bool = False
    reset_lock: bool = False


class AuthTeardownOperationRequest(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    provider: AuthProviderKind | None = None
    all_providers: bool = False


class ProfilePassphraseRotationOperationRequest(BaseModel):
    model_config = STRICT_FROZEN_CONFIG

    profile_id: UUID


class _PassphraseRotationSecret(BaseModel):
    """Runtime-only JSON carried solely by the one-shot broker."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    current_passphrase: SecretStr
    new_passphrase: SecretStr
    new_passphrase_confirmation: SecretStr


def _require_profile_subject[PayloadT: BaseModel](request: OperationRequest[PayloadT], profile_id: UUID) -> None:
    if request.subject_ref != profile_operation_subject(str(profile_id)):
        raise ValueError("auth operation subject does not match its exact profile")


def _require_active_profile_subject[PayloadT: BaseModel](request: OperationRequest[PayloadT]) -> str:
    """Bind active-profile authorities to the operation's exact profile subject."""
    profile_id = profile_id_of_operation_subject(request.subject_ref)
    if profile_id is None:
        raise ValueError("auth operation subject is not a canonical profile reference")
    if require_active_bucket_id() != str(profile_id):
        raise ValueError("auth operation requires its profile to be active")
    return str(profile_id)


async def _result_reference(result: BaseModel, context: OperationExecutorContext) -> str:
    """Persist the result in the operation's encrypted custody."""
    return await context.operands.put(result, written_at=now())


def _parse_rotation_secret(secret: memoryview) -> _PassphraseRotationSecret:
    """Decode the one-shot frame without exposing rejected input in a refusal."""
    try:
        document = json.loads(
            bytes(secret).decode("utf-8"),
            object_pairs_hook=reject_duplicate_json_members,
            parse_constant=reject_json_constant,
        )
        return _PassphraseRotationSecret.model_validate(document, strict=True)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        # Leave the validation exception's scope before raising: it may retain
        # the rejected secret even when its display is suppressed.
        pass
    raise ProfilePassphraseRotationError("Invalid protected passphrase rotation input")


def _require_rotation_outcome(value: object, *, profile_id: UUID) -> ProfilePassphraseRotationOutcome:
    """Revalidate even a constructed model before recording a completed write."""
    if type(value) is ProfilePassphraseRotationOutcome:
        try:
            outcome = ProfilePassphraseRotationOutcome.model_validate(
                value.model_dump(mode="python", warnings=False), strict=True
            )
        except (ValueError, TypeError):
            # An invalid constructed model may carry arbitrary values in the
            # validation error; do not retain that exception on the refusal.
            pass
        else:
            if outcome.profile_id == str(profile_id):
                return outcome
    raise ValueError("passphrase rotation returned an invalid profile outcome")


class ProfilePassphraseRotationOperationExecutor:
    def __init__(
        self,
        *,
        rotate_passphrase: Callable[..., ProfilePassphraseRotationOutcome] = rotate_profile_passphrase,
        finalize_rotation: ProfileRotationFinalizer | None = None,
    ) -> None:
        self._rotate_passphrase = rotate_passphrase
        self._finalize_rotation = finalize_rotation

    async def execute(
        self,
        request: OperationRequest[ProfilePassphraseRotationOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        _require_profile_subject(request, request.payload.profile_id)
        await context.events.phase("auth.passphrase.secret-consume")
        async with context.ephemeral_secret.consume() as secret:
            parsed = _parse_rotation_secret(secret)
            current = parsed.current_passphrase.get_secret_value()
            replacement = parsed.new_passphrase.get_secret_value()
            confirmation = parsed.new_passphrase_confirmation.get_secret_value()
            try:
                await context.events.phase("auth.passphrase.execute")
                decode = context.authority_operation.profile_decode_context()

                async def publish() -> str:
                    async with context.cancellation.irreversible_section():
                        await context.events.effect(OperationEffect.UNKNOWN)
                        try:
                            result = await asyncio.to_thread(
                                self._rotate_passphrase,
                                profile_id=request.payload.profile_id,
                                current_passphrase=current,
                                new_passphrase=replacement,
                                new_passphrase_confirmation=confirmation,
                                profile_decode_context=decode,
                            )
                        except ProfilePassphraseRotationError:
                            await context.events.effect(OperationEffect.NONE)
                            raise
                        result = _require_rotation_outcome(result, profile_id=request.payload.profile_id)
                        await context.events.effect(OperationEffect.UPDATED)
                        result_ref = await context.operands.put(result, written_at=now())
                        if self._finalize_rotation is not None:
                            await self._finalize_rotation(context.identity, result)
                        await context.events.phase("auth.passphrase.settlement")
                        return result_ref

                return await await_cancellation_complete(publish(), task_name="profile-passphrase-rotation-publication")
            finally:
                current = replacement = confirmation = ""
                del parsed


class AuthConfigureOperationExecutor:
    def __init__(
        self,
        *,
        ports: AuthOperationPorts,
        configure: Callable[..., AuthConfigureResult] | None = None,
    ) -> None:
        if configure is None:
            from .operator import configure_operator_auth

            configure = configure_operator_auth
        self._ports = ports
        self._configure = configure

    async def execute(
        self,
        request: OperationRequest[AuthConfigureOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        profile_id = _require_active_profile_subject(request)
        await context.events.phase("auth.configure.preflight")

        async def publish() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                await context.events.phase("auth.configure.execute")
                try:
                    result = await asyncio.to_thread(
                        self._configure,
                        request.payload.provider.value,
                        certificate_path=request.payload.certificate_path,
                        clave_movil_route=request.payload.clave_movil_route,
                        expected_profile_revision=request.payload.expected_profile_revision,
                        expected_profile_digest=request.payload.expected_profile_digest,
                        operator_scope_ports=self._ports.operator_scope_ports,
                        operation=context.authority_operation,
                    )
                except ProfileRecordConflictError as conflict:
                    # A refused profile write aborts the auth state update with it: nothing was written.
                    await context.events.effect(OperationEffect.NONE)
                    expected_revision = request.payload.expected_profile_revision
                    if expected_revision is None:
                        # No revision was expected, so none can be named as moved past.
                        raise
                    raise await profile_stale_revision_refusal(
                        conflict,
                        profile_id=UUID(profile_id),
                        expected_revision=expected_revision,
                        profile_decode_context=context.authority_operation.profile_decode_context(),
                    ) from conflict
                if type(result) is not AuthConfigureResult:
                    raise ValueError("provider configuration returned an invalid result")
                result = AuthConfigureResult.model_validate_json(result.model_dump_json(), strict=True)
                if result.provider != request.payload.provider.value:
                    raise ValueError("provider configuration returned a different provider")
                # Selecting the provider and route already configured writes nothing.
                await context.events.effect(OperationEffect.UPDATED if result.changed else OperationEffect.NONE)
                await context.events.phase("auth.configure.settlement")
                return await _result_reference(result, context)

        return await await_cancellation_complete(publish(), task_name="auth-configure-publication")


class AuthSessionAcquireOperationExecutor:
    def __init__(
        self,
        *,
        ports: AuthOperationPorts,
        acquire: Callable[..., Awaitable[AuthLoginResult]] | None = None,
    ) -> None:
        if acquire is None:
            from .operator import login_operator_auth

            acquire = login_operator_auth
        self._ports = ports
        self._acquire = acquire

    async def execute(
        self,
        request: OperationRequest[AuthSessionAcquireOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        _require_active_profile_subject(request)
        await context.events.phase("auth.acquire.preflight")
        await context.events.phase("auth.acquire.execute")
        effect_started = False

        @asynccontextmanager
        async def guarded_effect() -> AsyncGenerator[None]:
            nonlocal effect_started
            async with context.cancellation.irreversible_section():
                if not effect_started:
                    await context.events.effect(OperationEffect.UNKNOWN)
                    effect_started = True
                yield

        async def acquire_and_settle() -> str:
            result = await self._acquire(
                request.payload.provider.value if request.payload.provider is not None else None,
                fresh=request.payload.fresh,
                reset_lock=request.payload.reset_lock,
                certificate_secret_backend_factory=self._ports.certificate_secret_backend_factory,
                browser_session_factory=self._ports.browser_session_factory,
                operator_probe_ports=self._ports.operator_probe_ports,
                operator_scope_ports=self._ports.operator_scope_ports,
                effect_guard=guarded_effect,
                authority_operation=context.authority_operation,
            )
            if (
                type(result) is not AuthLoginResult
                or not result.authenticated
                or result.removed_sessions < 0
                or (request.payload.provider is not None and result.provider != request.payload.provider.value)
            ):
                raise ValueError("provider acquisition returned an invalid result")
            result = AuthLoginResult.model_validate_json(result.model_dump_json(), strict=True)
            async with guarded_effect():
                await context.events.effect(OperationEffect.UPDATED)
                await context.events.phase("auth.acquire.settlement")
                return await _result_reference(result, context)

        return await await_cancellation_complete(acquire_and_settle(), task_name="auth-acquire-publication")


class AuthLogoutOperationExecutor:
    def __init__(
        self,
        *,
        ports: AuthOperationPorts,
        logout: Callable[..., AuthLogoutResult] | None = None,
    ) -> None:
        if logout is None:
            from .operator_revocation import logout_operator_auth

            logout = logout_operator_auth
        self._ports = ports
        self._logout = logout

    async def execute(
        self,
        request: OperationRequest[AuthTeardownOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        target_bucket_id = _require_active_profile_subject(request)
        await context.events.phase("auth.logout.preflight")

        async def publish() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                await context.events.phase("auth.logout.execute")
                result = await asyncio.to_thread(
                    self._logout,
                    provider=request.payload.provider.value if request.payload.provider is not None else None,
                    all_providers=request.payload.all_providers,
                    target_bucket_id=target_bucket_id,
                    certificate_secret_backend_factory=self._ports.certificate_secret_backend_factory,
                    operator_scope_ports=self._ports.operator_scope_ports,
                )
                result = AuthLogoutResult.model_validate_json(result.model_dump_json(), strict=True)
                if result.bucket_id != target_bucket_id or result.removed_sessions < 0:
                    raise ValueError("invalid provider logout outcome")
                changed = result.removed_sessions or result.cleared_session_state
                await context.events.effect(OperationEffect.UPDATED if changed else OperationEffect.NONE)
                await context.events.phase("auth.logout.settlement")
                return await _result_reference(result, context)

        return await await_cancellation_complete(publish(), task_name="auth-logout-publication")


class AuthResetOperationExecutor:
    def __init__(
        self,
        *,
        ports: AuthOperationPorts,
        reset: Callable[..., AuthResetResult] | None = None,
    ) -> None:
        if reset is None:
            from .operator_revocation import reset_operator_auth

            reset = reset_operator_auth
        self._ports = ports
        self._reset = reset

    async def execute(
        self,
        request: OperationRequest[AuthTeardownOperationRequest],
        context: OperationExecutorContext,
    ) -> str:
        target_bucket_id = _require_active_profile_subject(request)
        await context.events.phase("auth.reset.preflight")

        async def publish() -> str:
            async with context.cancellation.irreversible_section():
                await context.events.effect(OperationEffect.UNKNOWN)
                await context.events.phase("auth.reset.execute")
                result = await asyncio.to_thread(
                    self._reset,
                    provider=request.payload.provider.value if request.payload.provider is not None else None,
                    all_providers=request.payload.all_providers,
                    target_bucket_id=target_bucket_id,
                    certificate_secret_backend_factory=self._ports.certificate_secret_backend_factory,
                    operator_scope_ports=self._ports.operator_scope_ports,
                    operation=context.authority_operation,
                )
                result = AuthResetResult.model_validate_json(result.model_dump_json(), strict=True)
                if (
                    result.bucket_id != target_bucket_id
                    or min(
                        result.removed_sessions,
                        result.cleared_locks,
                        result.removed_certificate_sources,
                        result.removed_certificate_secrets,
                    )
                    < 0
                ):
                    raise ValueError("invalid provider reset outcome")
                changed = any(
                    (
                        result.removed_sessions,
                        result.cleared_provider_configuration,
                        result.cleared_locks,
                        result.removed_certificate_sources,
                        result.removed_certificate_secrets,
                    )
                )
                await context.events.effect(OperationEffect.UPDATED if changed else OperationEffect.NONE)
                await context.events.phase("auth.reset.settlement")
                return await _result_reference(result, context)

        return await await_cancellation_complete(publish(), task_name="auth-reset-publication")


def _definition(
    *,
    definition_id: str,
    request_type: type[BaseModel],
    result_type: type[BaseModel],
    executor_type: type[object],
    build: Callable[[], object],
    phases: tuple[str, ...],
    person_act: OperationPersonAct,
    secret_kind: str | None = None,
    request_storage: OperationRequestStoragePolicy = OperationRequestStoragePolicy.CREDENTIAL_FREE_JOURNAL,
    public_error_detail: bool = False,
    signs_in_to_aeat: bool = False,
) -> OperationDefinition:
    return OperationDefinition(
        person_act=person_act,
        definition_id=definition_id,
        request_type=request_type,
        subject_reference=OperationSubjectReferenceV1.profile(),
        result_type=result_type,
        executor_factory=OperationExecutorFactory(
            request_type=request_type,
            executor_type=executor_type,
            build=build,
        ),
        phase_codes=(*phases, AEAT_SIGN_IN_PHASE_CODE) if signs_in_to_aeat else phases,
        aeat_sign_in=frozenset(AuthProviderKind) if signs_in_to_aeat else frozenset(),
        interaction_kinds=frozenset[OperationInteractionKind](),
        capabilities=OperationCapabilities(
            durability=OperationDurability.RECORDED,
            cancellation=OperationCancellation.UNSUPPORTED,
            deadline=OperationDeadline.ABSENT,
            replay=OperationReplayPolicy.IDEMPOTENT_SUBMIT,
            baseline=OperationBaselinePolicy.NONE,
            request_storage=request_storage,
            sensitive_input=OperationSensitiveInputPolicy.NONE,
            conflict_scope=OperationConflictScope.DEFINITION_SUBJECT,
            owned_resources=frozenset(),
            permitted_effects=EFFECTS_WITHOUT_PARTIAL_COMMIT,
            close_policy=OperationClosePolicy.DETACH_ALLOWED,
        ),
        reconciliation_policy=OperationReconciliationPolicy.INTERRUPT,
        ephemeral_secret=(
            None
            if secret_kind is None
            else OperationEphemeralSecretDeclaration(
                secret_kind=secret_kind,
                lifetime=timedelta(minutes=5),
            )
        ),
        public_error_detail=public_error_detail,
    )


def build_auth_operation_definitions(
    *,
    ports: AuthOperationPorts,
    rotate_passphrase: Callable[..., ProfilePassphraseRotationOutcome] = rotate_profile_passphrase,
    finalize_rotation: ProfileRotationFinalizer | None = None,
    configure: Callable[..., AuthConfigureResult] | None = None,
    acquire: Callable[..., Awaitable[AuthLoginResult]] | None = None,
    logout: Callable[..., AuthLogoutResult] | None = None,
    reset: Callable[..., AuthResetResult] | None = None,
) -> tuple[OperationDefinition, ...]:
    """Build the owner registrations over the composed outer authority ports."""
    # The runtime and clients import these request schemas and identities too.
    # Only composing auth execution needs the operator's service graph; resolve
    # it here, before an executor enters any operation effect or storage lock.
    if configure is None or acquire is None or logout is None or reset is None:
        from .operator import configure_operator_auth, login_operator_auth
        from .operator_revocation import logout_operator_auth, reset_operator_auth

        configure = configure_operator_auth if configure is None else configure
        acquire = login_operator_auth if acquire is None else acquire
        logout = logout_operator_auth if logout is None else logout
        reset = reset_operator_auth if reset is None else reset
    return (
        _definition(
            definition_id=AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.PERSONS,
            request_type=AuthCredentialSaveRequest,
            result_type=AuthCredentialSaveResult,
            executor_type=AuthCredentialSaveExecutor,
            build=lambda: AuthCredentialSaveExecutor(ports=ports),
            phases=("auth.credential.secret-consume", "auth.credential.execute", "auth.credential.settlement"),
            secret_kind=AUTH_CREDENTIAL_INPUT_KIND,
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        ),
        _definition(
            definition_id=AUTH_CONFIGURE_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.NONE,
            request_type=AuthConfigureOperationRequest,
            result_type=AuthConfigureResult,
            executor_type=AuthConfigureOperationExecutor,
            build=lambda: AuthConfigureOperationExecutor(ports=ports, configure=configure),
            phases=("auth.configure.preflight", "auth.configure.execute", "auth.configure.settlement"),
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        ),
        _definition(
            definition_id=AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.NONE,
            request_type=AuthSessionAcquireOperationRequest,
            result_type=AuthLoginResult,
            executor_type=AuthSessionAcquireOperationExecutor,
            build=lambda: AuthSessionAcquireOperationExecutor(ports=ports, acquire=acquire),
            phases=("auth.acquire.preflight", "auth.acquire.execute", "auth.acquire.settlement"),
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
            public_error_detail=True,
            signs_in_to_aeat=True,
        ),
        _definition(
            definition_id=AUTH_LOGOUT_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.NONE,
            request_type=AuthTeardownOperationRequest,
            result_type=AuthLogoutResult,
            executor_type=AuthLogoutOperationExecutor,
            build=lambda: AuthLogoutOperationExecutor(ports=ports, logout=logout),
            phases=("auth.logout.preflight", "auth.logout.execute", "auth.logout.settlement"),
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        ),
        _definition(
            definition_id=AUTH_RESET_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.NONE,
            request_type=AuthTeardownOperationRequest,
            result_type=AuthResetResult,
            executor_type=AuthResetOperationExecutor,
            build=lambda: AuthResetOperationExecutor(ports=ports, reset=reset),
            phases=("auth.reset.preflight", "auth.reset.execute", "auth.reset.settlement"),
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        ),
        _definition(
            definition_id=PROFILE_ROTATION_OPERATION_DEFINITION_ID,
            person_act=OperationPersonAct.PERSONS,
            request_type=ProfilePassphraseRotationOperationRequest,
            result_type=ProfilePassphraseRotationOutcome,
            executor_type=ProfilePassphraseRotationOperationExecutor,
            build=lambda: ProfilePassphraseRotationOperationExecutor(
                rotate_passphrase=rotate_passphrase,
                finalize_rotation=finalize_rotation,
            ),
            phases=("auth.passphrase.secret-consume", "auth.passphrase.execute", "auth.passphrase.settlement"),
            secret_kind=_PROFILE_ROTATION_KIND,
            request_storage=OperationRequestStoragePolicy.SECURE_REFERENCE,
        ),
    )


def build_auth_operation_registrations(
    definitions: tuple[OperationDefinition, ...],
) -> tuple[OperationPublicDefinitionRegistrationV1, ...]:
    """Bind the auth-owned definitions to their stable public schemas."""
    from .passphrase_operation_access import (
        PROFILE_ROTATION_RESULT_SCHEMA_ID,
        ProfilePassphraseRotationResultProjection,
        project_profile_rotation_result,
        resolve_profile_rotation_access,
    )
    from .provider_configure_operation_access import (
        AUTH_CONFIGURE_RESULT_SCHEMA_ID,
        AuthConfigurePublicResultV2,
        project_auth_configure_result,
        resolve_auth_configure_access,
    )
    from .session_acquire_operation_access import (
        AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID,
        AuthSessionAcquireOperationProjection,
        project_auth_session_acquire_result,
        resolve_auth_session_acquire_access,
    )
    from .teardown_operation_access import resolve_auth_teardown_access

    def registration(definition: OperationDefinition) -> OperationPublicDefinitionRegistrationV1:
        if definition.definition_id == PROFILE_ROTATION_OPERATION_DEFINITION_ID:
            return OperationPublicDefinitionRegistrationV1.compose(
                definition=definition,
                request_schema=OperationSchemaBindingV1.bind(
                    schema_id=f"{definition.definition_id}.request",
                    schema_version=1,
                    model_type=definition.request_type,
                ),
                result_schema=OperationSchemaBindingV1.bind(
                    schema_id=PROFILE_ROTATION_RESULT_SCHEMA_ID,
                    schema_version=1,
                    model_type=ProfilePassphraseRotationResultProjection,
                ),
                result_projector=project_profile_rotation_result,
                access_resolver=resolve_profile_rotation_access,
            )
        if definition.definition_id == AUTH_CONFIGURE_OPERATION_DEFINITION_ID:
            return OperationPublicDefinitionRegistrationV1.compose(
                definition=definition,
                request_schema=OperationSchemaBindingV1.bind(
                    schema_id=f"{definition.definition_id}.request",
                    schema_version=1,
                    model_type=AuthConfigureOperationRequest,
                ),
                result_schema=OperationSchemaBindingV1.bind(
                    schema_id=AUTH_CONFIGURE_RESULT_SCHEMA_ID, schema_version=2, model_type=AuthConfigurePublicResultV2
                ),
                result_projector=project_auth_configure_result,
                access_resolver=resolve_auth_configure_access,
            )
        if definition.definition_id == AUTH_SESSION_ACQUIRE_OPERATION_DEFINITION_ID:
            return OperationPublicDefinitionRegistrationV1.compose(
                definition=definition,
                request_schema=OperationSchemaBindingV1.bind(
                    schema_id=f"{definition.definition_id}.request",
                    schema_version=1,
                    model_type=AuthSessionAcquireOperationRequest,
                ),
                result_schema=OperationSchemaBindingV1.bind(
                    schema_id=AUTH_SESSION_ACQUIRE_RESULT_SCHEMA_ID,
                    schema_version=1,
                    model_type=AuthSessionAcquireOperationProjection,
                ),
                result_projector=project_auth_session_acquire_result,
                access_resolver=resolve_auth_session_acquire_access,
            )
        if definition.definition_id in {AUTH_LOGOUT_OPERATION_DEFINITION_ID, AUTH_RESET_OPERATION_DEFINITION_ID}:
            return OperationPublicDefinitionRegistrationV1.compose_request_result(
                definition=definition,
                public_result_type=AuthLogoutResult
                if definition.definition_id == AUTH_LOGOUT_OPERATION_DEFINITION_ID
                else AuthResetResult,
                access_resolver=resolve_auth_teardown_access,
            )
        if definition.definition_id == AUTH_CREDENTIAL_SAVE_OPERATION_DEFINITION_ID:
            return OperationPublicDefinitionRegistrationV1.compose_request_result(
                definition=definition,
                public_result_type=AuthCredentialSaveResult,
                access_resolver=resolve_auth_credential_access,
            )
        return OperationPublicDefinitionRegistrationV1.compose_request_only(
            definition=definition, request_schema_id=f"{definition.definition_id}.request"
        )

    return tuple(
        sorted(
            (registration(definition) for definition in definitions),
            key=lambda item: item.contract.definition_id,
        )
    )


__all__ = [
    "AuthOperationPorts",
    "ProfileRotationFinalizer",
    "build_auth_operation_definitions",
    "build_auth_operation_registrations",
]
