"""The signed-in person's acts on their profile's outside-agent keys: add, list, display and remove.

Each is a registered operation the person takes on the verified desktop
application in a ``HUMAN`` session of that exact profile, and nowhere else: no
command line, TUI or MCP surface offers one, and none asks for a password. A
key's string leaves the worker only on the one-shot secret reply to that
desktop session, at add and at display, together with ready-made outside-agent
client configurations for the network door at the address the person names and
the switch's port; no request, result, journal entry or log carries it. The
journal records each display with its time, key id and session, as it records
every operation.

A new key covers every operation an outside agent may run for the profile,
with record changes, network effects and all three disclosure categories, unless
the person names the operations it is narrowed to. Its expiry is fixed at add:
thirty days unless the person chooses another number of days, a date, or none.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final, Literal
from uuid import UUID, uuid4

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, StringConstraints, field_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.access_vocabulary import (
    AccessAction,
    AccessScope,
    DisclosureCategory,
    DisclosureCategoryGrant,
    OperationsMode,
)
from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT

from ...core.async_cleanup import await_cancellation_complete
from ...core.models import STRICT_FROZEN_HIDDEN_INPUT_CONFIG
from ...core.operations import (
    OperationEffect,
    OperationFrontendProjection,
    OperationTerminalCondition,
    profile_operation_subject,
)
from ...core.time.clock import now
from ..operations.access_resolution import (
    HUMAN_SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS,
    OperationAccessContext,
    ResolvedOperationAccess,
    bind_operation_access_profile,
    require_declared_action,
)
from ..operations.capabilities import (
    RECORDED_IDEMPOTENT_SECURE_STORED_READ_CAPABILITIES,
    RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES,
)
from ..operations.models import (
    OperationDefinitionId,
    OperationIdentity,
    OperationRequest,
    OperationTerminalReceipt,
    require_terminal_receipt_match,
)
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.person_acts import operation_is_persons_act
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.secret_reply import OperationSecretReplyOpener
from ..operations.subject_reference import OperationSubjectReferenceV1
from .access_contracts import ProfileAccessBinding
from .access_errors import ProfileAccessRefusedError
from .agent_client_configurations import DOOR_DEFAULT_ADDRESS, canonical_door_address, client_configurations_member
from .api_key_store_port import (
    API_KEY_LABEL_MAXIMUM_LENGTH,
    ApiKeyEntry,
    ApiKeyMetadata,
    ApiKeyStoreError,
    ApiKeyStorePort,
    ApiKeyStoreRefusal,
)

API_KEY_ADD_DEFINITION_ID: Final = "user-profile.api-key.add"
API_KEY_LIST_DEFINITION_ID: Final = "user-profile.api-key.list"
API_KEY_DISPLAY_DEFINITION_ID: Final = "user-profile.api-key.display"
API_KEY_REMOVE_DEFINITION_ID: Final = "user-profile.api-key.remove"

API_KEY_DEFAULT_EXPIRY_DAYS: Final = 30
API_KEY_MAXIMUM_EXPIRY_DAYS: Final = 3650

type _DoorAddress = Annotated[str, AfterValidator(canonical_door_address)]
"""The IP address the ready-made client configurations name for the door."""

type DoorPortReader = Callable[[], int]
"""Read the port the network door's switch names now."""

type _Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=API_KEY_LABEL_MAXIMUM_LENGTH)
]


@dataclass(frozen=True, slots=True)
class ProfileDataKeyLoan:
    """The worker's binding and data key, lent for one key act and never kept."""

    binding: ProfileAccessBinding
    dek: bytes = field(repr=False)


type ProfileDataKeyLender = Callable[[OperationIdentity, UUID], AbstractContextManager[ProfileDataKeyLoan]]
"""The worker host's door to the profile data key, for the desktop person's session that admitted the act."""


class ApiKeyExpiryDays(BaseModel):
    """Expire a whole number of days after the key is added."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["days"] = "days"
    days: Annotated[int, Field(ge=1, le=API_KEY_MAXIMUM_EXPIRY_DAYS)]


class ApiKeyExpiryDate(BaseModel):
    """Expire at a chosen instant, which must be later than the add."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["date"] = "date"
    expires_at: AwareDatetime


class ApiKeyExpiryNone(BaseModel):
    """Never expire; the person removes the key when it is no longer wanted."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    kind: Literal["none"] = "none"


type ApiKeyExpiry = Annotated[ApiKeyExpiryDays | ApiKeyExpiryDate | ApiKeyExpiryNone, Field(discriminator="kind")]


class ApiKeyAddRequest(BaseModel):
    """A new key for the bound profile; the key itself is minted by the store, never sent in."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    label: _Label
    expiry: ApiKeyExpiry = ApiKeyExpiryDays(days=API_KEY_DEFAULT_EXPIRY_DAYS)
    operations: frozenset[OperationDefinitionId] | None = None
    """``None`` covers every operation an outside agent may run, now and after an upgrade; a set narrows to it."""
    address: _DoorAddress = DOOR_DEFAULT_ADDRESS
    """The address the reply's client configurations reach the door at; this computer unless named."""

    @field_validator("label", mode="after")
    @classmethod
    def _printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("a key label is printable text")
        return value


class ApiKeyProfileRequest(BaseModel):
    """The bound profile whose keys are listed."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID


class ApiKeyRequest(BaseModel):
    """One key of the bound profile, named by its key id."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    key_id: UUID


class ApiKeyDisplayRequest(BaseModel):
    """One key of the bound profile to display, with the address its client configurations name."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    key_id: UUID
    address: _DoorAddress = DOOR_DEFAULT_ADDRESS


class ApiKeySummary(BaseModel):
    """What the person sees of one key: never its string or verifier."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    key_id: UUID
    label: str
    created_at: AwareDatetime
    expires_at: AwareDatetime | None
    all_eligible: bool
    operations: frozenset[OperationDefinitionId]
    """Empty for a key of every eligible operation."""


class ApiKeyAddResult(BaseModel):
    """The key just added; its string went only to the secret reply."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    key: ApiKeySummary


class ApiKeyListResult(BaseModel):
    """Every key of the profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    keys: tuple[ApiKeySummary, ...]


class ApiKeyDisplayResult(BaseModel):
    """A display taken: the key went only to the secret reply."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    key_id: UUID
    displayed_at: AwareDatetime


class ApiKeyRemoveResult(BaseModel):
    """A removal settled: whether a stored key was removed."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    key_id: UUID
    removed: bool


class ApiKeyAddProjection(ApiKeyAddResult):
    """The receipt-validated public outcome of an add."""


class ApiKeyListProjection(ApiKeyListResult):
    """The receipt-validated public list."""


class ApiKeyDisplayProjection(ApiKeyDisplayResult):
    """The receipt-validated public outcome of a display."""


class ApiKeyRemoveProjection(ApiKeyRemoveResult):
    """The receipt-validated public outcome of a removal."""


def default_api_key_scope(operations: frozenset[OperationDefinitionId] | None) -> AccessScope:
    """The scope of a new key: every eligible operation, or the ones named, with every disclosure category.

    The destination of released values is whoever presents the key; one
    destination id stands for it, fresh for each key.
    """
    destination_id = uuid4()
    return AccessScope(
        operations=frozenset() if operations is None else operations,
        actions=frozenset(AccessAction),
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
        disclosure_categories=frozenset(
            DisclosureCategoryGrant(destination_id=destination_id, category=category) for category in DisclosureCategory
        ),
        allow_changes_records=True,
        allow_network=True,
        operations_mode=OperationsMode.ALL_ELIGIBLE if operations is None else OperationsMode.LISTED,
    )


def _expires_at(expiry: ApiKeyExpiryDays | ApiKeyExpiryDate | ApiKeyExpiryNone, added: datetime) -> datetime | None:
    if isinstance(expiry, ApiKeyExpiryNone):
        return None
    if isinstance(expiry, ApiKeyExpiryDays):
        return added + timedelta(days=expiry.days)
    if expiry.expires_at <= added:
        raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
    return expiry.expires_at.astimezone(UTC)


def _summary(entry: ApiKeyEntry) -> ApiKeySummary:
    scope = entry.metadata.scope
    return ApiKeySummary(
        key_id=entry.key.key_id,
        label=entry.metadata.label,
        created_at=entry.metadata.created_at,
        expires_at=entry.metadata.expires_at,
        all_eligible=scope.operations_mode is OperationsMode.ALL_ELIGIBLE,
        operations=scope.operations,
    )


def _secret_reply(key_id: UUID, key: bytes, *, address: str, port: int) -> bytearray:
    """Encode the reply document, sorted as canonical JSON, without a string copy of the key.

    The key string is URL-safe ASCII, so it needs no escaping. The ready-made
    client configurations for the door at ``address`` and ``port`` lead it.
    """
    reply = bytearray(b"{")
    configurations = client_configurations_member(key, address=address, port=port)
    try:
        reply += configurations
    finally:
        configurations[:] = bytes(len(configurations))
    reply += b',"key":"'
    reply += key
    reply += b'","key_id":"' + str(key_id).encode("ascii") + b'","kind":"api_key"}'
    return reply


def _unavailable_lender(identity: OperationIdentity, profile_id: UUID) -> AbstractContextManager[ProfileDataKeyLoan]:
    del identity, profile_id
    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


def _unavailable_opener(identity: OperationIdentity) -> Callable[[bytearray], None]:
    del identity
    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


class ApiKeyAdministrationExecutor:
    """Run one key act inside the worker of the bound profile."""

    def __init__(
        self,
        *,
        store: ApiKeyStorePort,
        data_key: ProfileDataKeyLender,
        secret_reply: OperationSecretReplyOpener,
        door_port: DoorPortReader = lambda: DOOR_PORT_DEFAULT,
    ) -> None:
        """Bind the key store and the worker host's doors to the data key, the secret reply and the door's port."""
        self._store = store
        self._data_key = data_key
        self._secret_reply = secret_reply
        self._door_port = door_port

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        """Dispatch on the definition; every act is bound to the worker's own profile first."""
        payload = request.payload
        if not isinstance(payload, ApiKeyAddRequest | ApiKeyProfileRequest | ApiKeyRequest | ApiKeyDisplayRequest):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(request.definition_id)
        if request.definition_id == API_KEY_ADD_DEFINITION_ID and isinstance(payload, ApiKeyAddRequest):
            act = self._add(payload, context)
        elif request.definition_id == API_KEY_LIST_DEFINITION_ID and type(payload) is ApiKeyProfileRequest:
            act = self._list(payload, context)
        elif request.definition_id == API_KEY_DISPLAY_DEFINITION_ID and isinstance(payload, ApiKeyDisplayRequest):
            act = self._display(payload, context)
        elif request.definition_id == API_KEY_REMOVE_DEFINITION_ID and isinstance(payload, ApiKeyRequest):
            act = self._remove(payload, context)
        else:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return await await_cancellation_complete(act, task_name=request.definition_id)

    async def _add(self, payload: ApiKeyAddRequest, context: OperationExecutorContext) -> str:
        if payload.operations is not None and any(
            operation_is_persons_act(operation, ephemeral_secret_required=False) for operation in payload.operations
        ):
            # A person's own act is never an outside agent's, whatever a key names.
            raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
        added = now()
        metadata = ApiKeyMetadata(
            label=payload.label,
            scope=default_api_key_scope(payload.operations),
            expires_at=_expires_at(payload.expiry, added),
            created_at=added,
        )
        # The reply is bound to the person's desktop session before any key exists.
        deliver = self._secret_reply(context.identity)

        def issue() -> tuple[ApiKeyEntry | None, bytearray]:
            with self._data_key(context.identity, payload.profile_id) as loan:
                issued = self._store.issue(binding=loan.binding, dek=loan.dek, metadata=metadata)
            reply = _secret_reply(
                issued.key_id, issued.secret.get_secret_value(), address=payload.address, port=self._door_port()
            )
            entries = self._store.keys(payload.profile_id)
            return next((item for item in entries if item.key.key_id == issued.key_id), None), reply

        async with context.cancellation.irreversible_section():
            await context.events.effect(OperationEffect.UNKNOWN)
            entry, reply = await asyncio.to_thread(issue)
            try:
                await context.events.effect(OperationEffect.UPDATED)
                deliver(reply)
            finally:
                reply[:] = bytes(len(reply))
            if entry is None:
                raise ApiKeyStoreError(ApiKeyStoreRefusal.INVALID)
            result = ApiKeyAddResult(profile_id=payload.profile_id, key=_summary(entry))
            return await context.operands.put(result, written_at=now())

    async def _list(self, payload: ApiKeyProfileRequest, context: OperationExecutorContext) -> str:
        entries = await asyncio.to_thread(self._store.keys, payload.profile_id)
        result = ApiKeyListResult(profile_id=payload.profile_id, keys=tuple(_summary(entry) for entry in entries))
        await context.events.effect(OperationEffect.NONE)
        return await context.operands.put(result, written_at=now())

    async def _display(self, payload: ApiKeyDisplayRequest, context: OperationExecutorContext) -> str:
        deliver = self._secret_reply(context.identity)

        def reveal() -> bytearray:
            with self._data_key(context.identity, payload.profile_id) as loan:
                key = self._store.reveal(profile_id=payload.profile_id, key_id=payload.key_id, dek=loan.dek)
            return _secret_reply(
                payload.key_id, key.get_secret_value(), address=payload.address, port=self._door_port()
            )

        reply = await asyncio.to_thread(reveal)
        try:
            deliver(reply)
        finally:
            reply[:] = bytes(len(reply))
        result = ApiKeyDisplayResult(profile_id=payload.profile_id, key_id=payload.key_id, displayed_at=now())
        await context.events.effect(OperationEffect.NONE)
        return await context.operands.put(result, written_at=now())

    async def _remove(self, payload: ApiKeyRequest, context: OperationExecutorContext) -> str:
        def remove() -> bool:
            held = any(entry.key.key_id == payload.key_id for entry in self._store.keys(payload.profile_id))
            # The one place a removal happens; ending the key's live sessions hooks here.
            self._store.remove(profile_id=payload.profile_id, key_id=payload.key_id)
            return held

        async with context.cancellation.irreversible_section():
            await context.events.effect(OperationEffect.UNKNOWN)
            removed = await asyncio.to_thread(remove)
            await context.events.effect(OperationEffect.UPDATED if removed else OperationEffect.NONE)
            result = ApiKeyRemoveResult(profile_id=payload.profile_id, key_id=payload.key_id, removed=removed)
            return await context.operands.put(result, written_at=now())


@dataclass(frozen=True, slots=True)
class _KeyAct:
    definition_id: str
    request_type: type[ApiKeyAddRequest | ApiKeyProfileRequest | ApiKeyRequest | ApiKeyDisplayRequest]
    result_type: type[BaseModel]
    projection_type: type[BaseModel]
    writes: bool


_ACTS: Final = (
    _KeyAct(API_KEY_ADD_DEFINITION_ID, ApiKeyAddRequest, ApiKeyAddResult, ApiKeyAddProjection, writes=True),
    _KeyAct(API_KEY_LIST_DEFINITION_ID, ApiKeyProfileRequest, ApiKeyListResult, ApiKeyListProjection, writes=False),
    _KeyAct(
        API_KEY_DISPLAY_DEFINITION_ID, ApiKeyDisplayRequest, ApiKeyDisplayResult, ApiKeyDisplayProjection, writes=False
    ),
    _KeyAct(API_KEY_REMOVE_DEFINITION_ID, ApiKeyRequest, ApiKeyRemoveResult, ApiKeyRemoveProjection, writes=True),
)


def _resolver(act: _KeyAct) -> Callable[[OperationRequest[BaseModel], OperationAccessContext], ResolvedOperationAccess]:
    def resolve(request: OperationRequest[BaseModel], context: OperationAccessContext, /) -> ResolvedOperationAccess:
        """Admit the act only on the desktop, for a person, for the request's own profile."""
        if context.frontend is not OperationFrontendProjection.DESKTOP:
            raise ProfileAccessRefusedError(AccessDenialCode.FRONTEND_DENIED)
        payload = require_access_request_profile_payload(
            request,
            definition_id=act.definition_id,
            payload_type=act.request_type,
            access_profile_id=context.profile_id,
        )
        access = HUMAN_SINGLE_RUN_COMMITTING_PERIOD_INDEPENDENT_DEFINITION_RESULT_PROFILE_VALUES_ACCESS
        require_declared_action(context, actions=access.actions)
        return bind_operation_access_profile(
            context, access, profile_id=payload.profile_id, definition_id=request.definition_id, periods=frozenset()
        )

    return resolve


def _receipt_effect(result: BaseModel) -> OperationEffect:
    if isinstance(result, ApiKeyAddResult):
        return OperationEffect.UPDATED
    if isinstance(result, ApiKeyRemoveResult) and result.removed:
        return OperationEffect.UPDATED
    return OperationEffect.NONE


def _projector(act: _KeyAct) -> Callable[[BaseModel, OperationTerminalReceipt], BaseModel]:
    def project(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
        """Release the result only against the successful receipt of its own profile and effect."""
        message = "a key act's result contradicts its terminal receipt"
        if type(result) is not act.result_type:
            raise ValueError(message)
        profile_id = getattr(result, "profile_id", None)
        if not isinstance(profile_id, UUID):
            raise ValueError(message)
        require_terminal_receipt_match(
            receipt,
            definition_id=act.definition_id,
            subject_ref=profile_operation_subject(str(profile_id)),
            condition=OperationTerminalCondition.SUCCEEDED,
            effect=_receipt_effect(result),
            message=message,
        )
        return act.projection_type.model_validate_json(result.model_dump_json(), strict=True)

    return project


def api_key_operations(
    *,
    store: Callable[[], ApiKeyStorePort],
    data_key: ProfileDataKeyLender | None,
    secret_reply: OperationSecretReplyOpener | None,
    door_port: DoorPortReader | None = None,
) -> tuple[tuple[OperationDefinition, ...], tuple[OperationPublicDefinitionRegistrationV1, ...]]:
    """Declare the four key acts; without the worker host's doors every add and display is refused.

    ``store`` opens the key store when an act runs, so a composition holds no
    storage location. ``door_port`` reads the switch's port for the client
    configurations; without it they name the door's default port.
    """

    def build() -> ApiKeyAdministrationExecutor:
        return ApiKeyAdministrationExecutor(
            store=store(),
            data_key=data_key or _unavailable_lender,
            secret_reply=secret_reply or _unavailable_opener,
            door_port=door_port or (lambda: DOOR_PORT_DEFAULT),
        )

    definitions = tuple(
        build_single_phase_definition(
            person_act=OperationPersonAct.DESKTOP_PERSONS,
            definition_id=act.definition_id,
            request_type=act.request_type,
            subject_reference=OperationSubjectReferenceV1.profile(),
            result_type=act.result_type,
            executor_type=ApiKeyAdministrationExecutor,
            build=build,
            capabilities=(
                RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES
                if act.writes
                else RECORDED_IDEMPOTENT_SECURE_STORED_READ_CAPABILITIES
            ),
            # A key-store refusal is told apart by its catalogue key, which names no key.
            public_error_detail=True,
        )
        for act in _ACTS
    )
    registrations = tuple(
        OperationPublicDefinitionRegistrationV1.compose_request_result(
            definition=definition,
            public_result_type=act.projection_type,
            result_projector=_projector(act),
            access_resolver=_resolver(act),
        )
        for definition, act in zip(definitions, _ACTS, strict=True)
    )
    return definitions, registrations


__all__ = [
    "API_KEY_ADD_DEFINITION_ID",
    "API_KEY_DEFAULT_EXPIRY_DAYS",
    "API_KEY_DISPLAY_DEFINITION_ID",
    "API_KEY_LIST_DEFINITION_ID",
    "API_KEY_REMOVE_DEFINITION_ID",
    "ApiKeyAddProjection",
    "ApiKeyAddRequest",
    "ApiKeyAddResult",
    "ApiKeyAdministrationExecutor",
    "ApiKeyDisplayProjection",
    "ApiKeyDisplayRequest",
    "ApiKeyDisplayResult",
    "ApiKeyExpiryDate",
    "ApiKeyExpiryDays",
    "ApiKeyExpiryNone",
    "ApiKeyListProjection",
    "ApiKeyListResult",
    "ApiKeyProfileRequest",
    "ApiKeyRemoveProjection",
    "ApiKeyRemoveResult",
    "ApiKeyRequest",
    "ApiKeySummary",
    "DoorPortReader",
    "ProfileDataKeyLender",
    "ProfileDataKeyLoan",
    "api_key_operations",
    "default_api_key_scope",
]
