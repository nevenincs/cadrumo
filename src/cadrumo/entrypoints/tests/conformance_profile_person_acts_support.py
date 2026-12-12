"""Registered-executor conformance scenarios for the person's key, door-switch and creation-finish acts.

The tax product composes these acts without the runtime host's doors: no
profile data-key lender, no secret reply and no door-switch store. Here each
act therefore runs as this composition defines it. The key list and a removal
read the real installed key store, and every act that needs a missing door
refuses before it declares any effect. Finishing a creation that was never
left unresolved is refused before the selection moves. The acts with the
host's doors are proved where the runtime composes them.
"""

from __future__ import annotations

from uuid import UUID

from cadrumo_client.contracts.service_access import DOOR_PORT_DEFAULT, DoorBind

from ...adapters.persistence.storage.custody.api_key_store import ApiKeyCustodyStore
from ...adapters.persistence.storage.custody.automation_store_composition import installed_automation_secret_store
from ...application.user_profile.api_key_administration import (
    API_KEY_ADD_DEFINITION_ID,
    API_KEY_DISPLAY_DEFINITION_ID,
    API_KEY_LIST_DEFINITION_ID,
    API_KEY_REMOVE_DEFINITION_ID,
    ApiKeyAddRequest,
    ApiKeyDisplayRequest,
    ApiKeyListProjection,
    ApiKeyProfileRequest,
    ApiKeyRemoveProjection,
    ApiKeyRequest,
)
from ...application.user_profile.creation_finish_operation import (
    CREATION_FINISH_OPERATION_DEFINITION_ID,
    CREATION_FINISH_PHASE_EXECUTE,
    CreationFinishRequest,
)
from ...application.user_profile.door_switch_administration import (
    DOOR_SWITCH_READ_DEFINITION_ID,
    DOOR_SWITCH_SET_DEFINITION_ID,
    DoorSwitchReadRequest,
    DoorSwitchSetRequest,
)
from ...application.user_profile.profile_pointer import observe_active_profile_pointer
from ...core.operations import OperationEffect, OperationTerminalCondition, profile_operation_subject
from ...core.paths import effective_storage_root
from .conformance_family_contract import (
    ConformanceFamily,
    ConformanceFamilyContext,
    ConformanceOutcome,
    ConformancePreparation,
    RegisteredExecutorConformanceCase,
)

# A key this profile never held; removing it reads the store and changes nothing.
_ABSENT_KEY_ID = UUID("6f1c2a3b-4d5e-4f60-8a71-92b3c4d5e6f7")
_ACCESS_REFUSED = "REFUSED_PROFILE_ACCESS"
_CREATION_NOT_UNRESOLVED = "REFUSED_PROFILE_CREATION_NOT_UNRESOLVED"


def _key_store() -> ApiKeyCustodyStore:
    return ApiKeyCustodyStore(root=effective_storage_root(), wrap_store=installed_automation_secret_store)


def _require_no_keys(profile_id: UUID) -> None:
    assert _key_store().keys(profile_id) == ()


def _subject(context: ConformanceFamilyContext) -> str:
    return profile_operation_subject(str(context.profile_id))


def _prepare_list(context: ConformanceFamilyContext) -> ConformancePreparation:
    _require_no_keys(context.profile_id)
    return ConformancePreparation(
        subject_ref=_subject(context),
        request=ApiKeyProfileRequest(profile_id=context.profile_id),
        expected_result=ApiKeyListProjection(profile_id=context.profile_id, keys=()),
    )


def _prepare_remove(context: ConformanceFamilyContext) -> ConformancePreparation:
    _require_no_keys(context.profile_id)
    return ConformancePreparation(
        subject_ref=_subject(context),
        request=ApiKeyRequest(profile_id=context.profile_id, key_id=_ABSENT_KEY_ID),
        expected_result=ApiKeyRemoveProjection(profile_id=context.profile_id, key_id=_ABSENT_KEY_ID, removed=False),
        verify=lambda _outcome: _require_no_keys(context.profile_id),
    )


def _prepare_add(context: ConformanceFamilyContext) -> ConformancePreparation:
    _require_no_keys(context.profile_id)
    return ConformancePreparation(
        subject_ref=_subject(context),
        request=ApiKeyAddRequest(profile_id=context.profile_id, label="Conformance agent key"),
        # Refused before any key is minted: the store holds none afterwards.
        verify=lambda _outcome: _require_no_keys(context.profile_id),
    )


def _prepare_display(context: ConformanceFamilyContext) -> ConformancePreparation:
    return ConformancePreparation(
        subject_ref=_subject(context),
        request=ApiKeyDisplayRequest(profile_id=context.profile_id, key_id=_ABSENT_KEY_ID),
    )


def _prepare_switch_read(context: ConformanceFamilyContext) -> ConformancePreparation:
    return ConformancePreparation(
        subject_ref=_subject(context), request=DoorSwitchReadRequest(profile_id=context.profile_id)
    )


def _prepare_switch_set(context: ConformanceFamilyContext) -> ConformancePreparation:
    return ConformancePreparation(
        subject_ref=_subject(context),
        request=DoorSwitchSetRequest(
            profile_id=context.profile_id,
            on=False,
            bind=DoorBind.THIS_COMPUTER_ONLY,
            port=DOOR_PORT_DEFAULT,
            expected_revision=0,
        ),
    )


def _prepare_creation_finish(context: ConformanceFamilyContext) -> ConformancePreparation:
    selection = observe_active_profile_pointer()

    def verify(_outcome: ConformanceOutcome) -> None:
        # The refusal leaves the selection exactly as the operator found it.
        assert observe_active_profile_pointer() == selection

    return ConformancePreparation(
        subject_ref=_subject(context),
        request=CreationFinishRequest(profile_id=context.profile_id),
        verify=verify,
    )


_PREPARERS = {
    API_KEY_LIST_DEFINITION_ID: _prepare_list,
    API_KEY_REMOVE_DEFINITION_ID: _prepare_remove,
    API_KEY_ADD_DEFINITION_ID: _prepare_add,
    API_KEY_DISPLAY_DEFINITION_ID: _prepare_display,
    DOOR_SWITCH_READ_DEFINITION_ID: _prepare_switch_read,
    DOOR_SWITCH_SET_DEFINITION_ID: _prepare_switch_set,
    CREATION_FINISH_OPERATION_DEFINITION_ID: _prepare_creation_finish,
}


def _prepare(context: ConformanceFamilyContext) -> ConformancePreparation:
    preparer = _PREPARERS.get(context.definition.definition_id)
    if preparer is None:
        raise AssertionError(f"no person-act conformance scenario for {context.definition.definition_id}")
    return preparer(context)


def _succeeded(definition_id: str) -> RegisteredExecutorConformanceCase:
    return RegisteredExecutorConformanceCase(
        definition_id, OperationTerminalCondition.SUCCEEDED, OperationEffect.NONE, (definition_id,)
    )


def _refused(definition_id: str, phases: tuple[str, ...], refusal: str) -> RegisteredExecutorConformanceCase:
    return RegisteredExecutorConformanceCase(
        definition_id, OperationTerminalCondition.REFUSED, OperationEffect.NONE, phases, expected_refusal_ref=refusal
    )


PROFILE_PERSON_ACTS_CONFORMANCE_FAMILY = ConformanceFamily(
    cases=(
        _succeeded(API_KEY_LIST_DEFINITION_ID),
        # A key the store never held is not removed, so the act settles with no effect.
        _succeeded(API_KEY_REMOVE_DEFINITION_ID),
        _refused(API_KEY_ADD_DEFINITION_ID, (API_KEY_ADD_DEFINITION_ID,), _ACCESS_REFUSED),
        _refused(API_KEY_DISPLAY_DEFINITION_ID, (API_KEY_DISPLAY_DEFINITION_ID,), _ACCESS_REFUSED),
        _refused(DOOR_SWITCH_READ_DEFINITION_ID, (DOOR_SWITCH_READ_DEFINITION_ID,), _ACCESS_REFUSED),
        _refused(DOOR_SWITCH_SET_DEFINITION_ID, (DOOR_SWITCH_SET_DEFINITION_ID,), _ACCESS_REFUSED),
        _refused(CREATION_FINISH_OPERATION_DEFINITION_ID, (CREATION_FINISH_PHASE_EXECUTE,), _CREATION_NOT_UNRESOLVED),
    ),
    prepare=_prepare,
)
