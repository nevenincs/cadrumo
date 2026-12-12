"""The signed-in person's acts on the network door's switch: read it, and set it on or off, its bind and port.

Both are registered operations the person takes on the verified desktop
application in a ``HUMAN`` session, and nowhere else: no command line, TUI or
MCP surface offers one. The switch is one record per storage root, owned by the
runtime, which passes this worker its store; the record holds no private data.
Turning the switch off with nobody signed in is the runtime's own attach frame,
not an operation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Protocol
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from cadrumo_client.contracts.access_refusals import AccessDenialCode
from cadrumo_client.contracts.service_access import DOOR_PORT_MAXIMUM, DOOR_PORT_MINIMUM, DoorBind, DoorSwitch

from ...core.async_cleanup import await_cancellation_complete
from ...core.config_runtime_fields import LLAMA_SERVER_ADDRESS, LOCAL_AI_SERVER_ADDRESS
from ...core.errors.hierarchy import CadrumoError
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
from ..operations.models import OperationRequest, OperationTerminalReceipt, require_terminal_receipt_match
from ..operations.operation_definition import OperationDefinition, build_single_phase_definition
from ..operations.owner import OperationExecutorContext
from ..operations.person_act_declaration import OperationPersonAct
from ..operations.profile_guard import require_access_request_profile_payload, require_operation_profile
from ..operations.registry import OperationPublicDefinitionRegistrationV1
from ..operations.subject_reference import OperationSubjectReferenceV1
from .access_errors import ProfileAccessRefusedError

DOOR_SWITCH_READ_DEFINITION_ID: Final = "user-profile.door-switch.read"
DOOR_SWITCH_SET_DEFINITION_ID: Final = "user-profile.door-switch.set"

_RESERVED_PORTS: Final = frozenset(
    int(address.rsplit(":", 1)[1]) for address in (LOCAL_AI_SERVER_ADDRESS, LLAMA_SERVER_ADDRESS)
)
"""Cadrumo's own fixed ports, which the door never takes."""


class DoorSwitchRefusal(StrEnum):
    """Why a change to the switch was refused."""

    CHANGED = "changed"
    """The switch changed since the revision the person saw."""
    PORT_RESERVED = "port_reserved"
    """The port is one of Cadrumo's own fixed ports."""


class DoorSwitchError(CadrumoError):
    """A refused change to the switch, carrying only its reason."""

    def __init__(self, reason: DoorSwitchRefusal) -> None:
        """Retain only the reason."""
        self.reason = reason
        super().__init__(reason.value)


class DoorSwitchStorePort(Protocol):
    """The switch record of one storage root."""

    def read(self) -> DoorSwitch:
        """Return the record, or the default when none can be read."""
        ...

    def change(self, update: Callable[[DoorSwitch], DoorSwitch], *, expected_revision: int | None) -> DoorSwitch:
        """Apply ``update`` at the next revision, refusing with a ``changed`` error when the revision moved."""
        ...


type DoorSwitchStoreFactory = Callable[[Path], DoorSwitchStorePort]
"""The runtime's store for the switch of the given storage root."""


class DoorSwitchReadRequest(BaseModel):
    """Read the switch, as the person signed in to this profile."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID


class DoorSwitchSetRequest(BaseModel):
    """The switch as the person wants it, against the revision they saw."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    on: bool
    bind: DoorBind
    address: Annotated[str, Field(min_length=2, max_length=64)] | None = None
    port: Annotated[int, Field(ge=DOOR_PORT_MINIMUM, le=DOOR_PORT_MAXIMUM)]
    expected_revision: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _a_switch_record(self) -> DoorSwitchSetRequest:
        self.wanted()
        return self

    def wanted(self) -> DoorSwitch:
        """The switch this request asks for, held to the record's own rules for the bind and its address."""
        return DoorSwitch(
            on=self.on, bind=self.bind, address=self.address, port=self.port, revision=self.expected_revision
        )


class DoorSwitchResult(BaseModel):
    """The switch as it stands after the act."""

    model_config = STRICT_FROZEN_HIDDEN_INPUT_CONFIG

    profile_id: UUID
    on: bool
    bind: DoorBind
    address: str | None
    port: int
    revision: int


class DoorSwitchProjection(DoorSwitchResult):
    """The receipt-validated public switch."""


def _result(profile_id: UUID, switch: DoorSwitch) -> DoorSwitchResult:
    return DoorSwitchResult(
        profile_id=profile_id,
        on=switch.on,
        bind=switch.bind,
        address=switch.address,
        port=switch.port,
        revision=switch.revision,
    )


def _unavailable_store(root: Path) -> DoorSwitchStorePort:
    del root
    raise ProfileAccessRefusedError(AccessDenialCode.OPERATION_UNAVAILABLE)


class DoorSwitchAdministrationExecutor:
    """Run one switch act inside the worker of the signed-in profile."""

    def __init__(self, *, store: Callable[[], DoorSwitchStorePort]) -> None:
        """Bind the store of the runtime's switch record."""
        self._store = store

    async def execute(self, request: OperationRequest[BaseModel], context: OperationExecutorContext) -> str:
        """Dispatch on the definition; every act is bound to the worker's own profile first."""
        payload = request.payload
        if not isinstance(payload, DoorSwitchReadRequest | DoorSwitchSetRequest):
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        require_operation_profile(request, context, payload.profile_id)
        await context.events.phase(request.definition_id)
        if request.definition_id == DOOR_SWITCH_READ_DEFINITION_ID and isinstance(payload, DoorSwitchReadRequest):
            act = self._read(payload, context)
        elif request.definition_id == DOOR_SWITCH_SET_DEFINITION_ID and isinstance(payload, DoorSwitchSetRequest):
            act = self._set(payload, context)
        else:
            raise ProfileAccessRefusedError(AccessDenialCode.PROFILE_MISMATCH)
        return await await_cancellation_complete(act, task_name=request.definition_id)

    async def _read(self, payload: DoorSwitchReadRequest, context: OperationExecutorContext) -> str:
        switch = await asyncio.to_thread(lambda: self._store().read())
        await context.events.effect(OperationEffect.NONE)
        return await context.operands.put(_result(payload.profile_id, switch), written_at=now())

    async def _set(self, payload: DoorSwitchSetRequest, context: OperationExecutorContext) -> str:
        if payload.port in _RESERVED_PORTS:
            raise DoorSwitchError(DoorSwitchRefusal.PORT_RESERVED)
        wanted = payload.wanted()
        # The store is opened before the effect is declared: a runtime with no store
        # refuses with nothing changed, never with an effect left unknown.
        store = self._store()

        def change() -> DoorSwitch:
            return store.change(lambda _current: wanted, expected_revision=payload.expected_revision)

        async with context.cancellation.irreversible_section():
            await context.events.effect(OperationEffect.UNKNOWN)
            switch = await asyncio.to_thread(change)
            await context.events.effect(OperationEffect.UPDATED)
            return await context.operands.put(_result(payload.profile_id, switch), written_at=now())


@dataclass(frozen=True, slots=True)
class _SwitchAct:
    definition_id: str
    request_type: type[DoorSwitchReadRequest | DoorSwitchSetRequest]
    writes: bool


_ACTS: Final = (
    _SwitchAct(DOOR_SWITCH_READ_DEFINITION_ID, DoorSwitchReadRequest, writes=False),
    _SwitchAct(DOOR_SWITCH_SET_DEFINITION_ID, DoorSwitchSetRequest, writes=True),
)


def _resolver(
    act: _SwitchAct,
) -> Callable[[OperationRequest[BaseModel], OperationAccessContext], ResolvedOperationAccess]:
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


def _projector(act: _SwitchAct) -> Callable[[BaseModel, OperationTerminalReceipt], BaseModel]:
    def project(result: BaseModel, receipt: OperationTerminalReceipt, /) -> BaseModel:
        """Release the result only against the successful receipt of its own profile and effect."""
        message = "a switch act's result contradicts its terminal receipt"
        if type(result) is not DoorSwitchResult:
            raise ValueError(message)
        require_terminal_receipt_match(
            receipt,
            definition_id=act.definition_id,
            subject_ref=profile_operation_subject(str(result.profile_id)),
            condition=OperationTerminalCondition.SUCCEEDED,
            effect=OperationEffect.UPDATED if act.writes else OperationEffect.NONE,
            message=message,
        )
        return DoorSwitchProjection.model_validate_json(result.model_dump_json(), strict=True)

    return project


def door_switch_operations(
    *, root: Callable[[], Path], store: DoorSwitchStoreFactory | None
) -> tuple[tuple[OperationDefinition, ...], tuple[OperationPublicDefinitionRegistrationV1, ...]]:
    """Declare the two switch acts; without the runtime's store every act is refused.

    ``root`` names the storage root when an act runs, so a composition holds no storage location.
    """
    factory = store or _unavailable_store

    def build() -> DoorSwitchAdministrationExecutor:
        return DoorSwitchAdministrationExecutor(store=lambda: factory(root()))

    definitions = tuple(
        build_single_phase_definition(
            person_act=OperationPersonAct.DESKTOP_PERSONS,
            definition_id=act.definition_id,
            request_type=act.request_type,
            subject_reference=OperationSubjectReferenceV1.profile(),
            result_type=DoorSwitchResult,
            executor_type=DoorSwitchAdministrationExecutor,
            build=build,
            capabilities=(
                RECORDED_IDEMPOTENT_SECURE_STORED_UPDATE_CAPABILITIES
                if act.writes
                else RECORDED_IDEMPOTENT_SECURE_STORED_READ_CAPABILITIES
            ),
            public_error_detail=True,
        )
        for act in _ACTS
    )
    registrations = tuple(
        OperationPublicDefinitionRegistrationV1.compose_request_result(
            definition=definition,
            public_result_type=DoorSwitchProjection,
            result_projector=_projector(act),
            access_resolver=_resolver(act),
        )
        for definition, act in zip(definitions, _ACTS, strict=True)
    )
    return definitions, registrations
