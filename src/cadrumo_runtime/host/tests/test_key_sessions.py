"""A key-admitted session is kept or ended on its door, switch, key and per-request secret alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from cadrumo.application.user_profile.access_contracts import (
    AccessEvaluationContext,
    AccessSession,
    ClockState,
    KeyState,
    KeyStoreState,
    ProfileAccessBinding,
    ProfileAccessState,
    SessionKind,
    SessionState,
    is_key_admitted,
)
from cadrumo.application.user_profile.api_key_store_port import ApiKeyVerification
from cadrumo_client.contracts.access_refusals import (
    AccessAllowed,
    AccessDenialCode,
    DoorGateFacts,
    KeyVerificationOutcome,
)
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, Availability, OperationsMode
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.session_policy import StoredKey, evaluate_session_authority, session_requires_grant
from cadrumo_runtime.application.session_authority_contracts import SessionAuthorityFacts
from cadrumo_runtime.application.session_authority_core import KeySessionRefusal
from cadrumo_runtime.host.key_sessions import HeldKeySessions

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

NOW = datetime(1980, 10, 10, 12, tzinfo=UTC)
SCOPE = AccessScope(
    operations=frozenset(),
    actions=frozenset(AccessAction),
    disclosures=frozenset(),
    periods=None,
    allow_period_independent=True,
    allow_delegation=False,
    operations_mode=OperationsMode.ALL_ELIGIBLE,
)
BINDING = ProfileAccessBinding(
    profile_id=uuid4(), installation_id=uuid4(), os_owner_id="owner-a", custody_generation=1, dek_epoch=uuid4()
)
BOOT, DOOR_CONNECTION, KEY_ID = uuid4(), uuid4(), uuid4()
OPEN_GATE = DoorGateFacts(door_live=True, switch_on=True, clock=ClockState.TRUSTED, key_store=KeyStoreState.AVAILABLE)


def _key(**updates: object) -> StoredKey:
    values: dict[str, object] = {
        "key_id": KEY_ID,
        "binding": BINDING,
        "scope": SCOPE,
        "expires_at": NOW + timedelta(days=30),
        "state": KeyState.USABLE,
    }
    return StoredKey.model_validate({**values, **updates})


def _lease(*, locked: bool = False) -> tuple[AccessSession, SessionAuthorityFacts]:
    session = AccessSession(
        session_id=uuid4(),
        binding=BINDING,
        profile_lock_generation=0,
        runtime_boot_id=BOOT,
        connection_id=DOOR_CONNECTION,
        client_id=uuid4(),
        kind=SessionKind.API_KEY,
        state=SessionState.ACTIVE,
        scope=SCOPE,
        key_id=KEY_ID,
        key_generation=1,
        issued_at=NOW - timedelta(hours=2),
        expires_at=NOW + timedelta(days=30),
        issued_monotonic=1.0,
    )
    profile = ProfileAccessState(
        binding=BINDING,
        lock_generation=4 if locked else 0,
        globally_locked=locked,
        automation_enabled=False,
        scope=SCOPE,
        storage=Availability.AVAILABLE,
        automation_custody=Availability.UNAVAILABLE,
    )
    context = AccessEvaluationContext(
        now=NOW,
        monotonic_now=7201.0,
        clock_rollback_detected=False,
        runtime_boot_id=BOOT,
        connection_id=DOOR_CONNECTION,
        authenticated_client_id=session.client_id,
        login_contexts=(),
        private_work_available=True,
        peer_class=PeerClass.DOOR,
    )
    return session, SessionAuthorityFacts(profile, context)


def _held(key: StoredKey | None, gate: DoorGateFacts, session_id: UUID) -> HeldKeySessions:
    held = HeldKeySessions(lambda _connection, _key_id: (key, gate))
    held.hold(
        session_id=session_id,
        key=_key(),
        binding=BINDING,
        runtime_boot_id=BOOT,
        connection_id=DOOR_CONNECTION,
        issued_at=NOW - timedelta(hours=2),
    )
    return held


def test_a_key_session_needs_no_grant_and_outlives_the_lease_and_the_lock_down() -> None:
    session, facts = _lease(locked=True)
    assert is_key_admitted(session)
    assert not session_requires_grant(session)
    decision = evaluate_session_authority(
        session=session, ancestors=(), grant=None, key=None, profile=facts.profile, context=facts.context
    )
    assert isinstance(decision, AccessAllowed)


def test_a_held_key_session_with_every_condition_and_a_matching_secret_is_admitted() -> None:
    session, facts = _lease()
    assert _held(_key(), OPEN_GATE, session.session_id).check(session, facts) is None


@pytest.mark.parametrize(
    ("key", "gate", "expected"),
    [
        (
            _key(),
            OPEN_GATE.model_copy(update={"switch_on": False}),
            KeySessionRefusal(AccessDenialCode.DOOR_SWITCHED_OFF, retires=True),
        ),
        (
            _key(),
            OPEN_GATE.model_copy(update={"door_live": False}),
            KeySessionRefusal(AccessDenialCode.DOOR_UNAVAILABLE, retires=True),
        ),
        (None, OPEN_GATE, KeySessionRefusal(AccessDenialCode.KEY_INACTIVE, retires=True)),
        (
            _key(),
            OPEN_GATE.model_copy(update={"key_store": KeyStoreState.KEY_STORE_UNAVAILABLE}),
            KeySessionRefusal(AccessDenialCode.KEY_STORE_UNAVAILABLE, retires=False),
        ),
    ],
    ids=["switch-off", "door-lost", "key-removed", "key-store-locked"],
)
def test_a_lasting_condition_ends_the_session_and_an_unreadable_store_only_refuses(
    key: StoredKey | None, gate: DoorGateFacts, expected: KeySessionRefusal
) -> None:
    session, facts = _lease()
    assert _held(key, gate, session.session_id).check(session, facts) == expected


def test_a_wrong_secret_refuses_the_request_without_ending_the_session_and_the_right_one_admits_again() -> None:
    session, facts = _lease()
    held = _held(_key(), OPEN_GATE, session.session_id)
    wrong = ApiKeyVerification(outcome=KeyVerificationOutcome.KEY_MISMATCH, key=_key(), secret_matches=False)
    assert not held.present(session.session_id, wrong)
    assert held.check(session, facts) == KeySessionRefusal(AccessDenialCode.KEY_INACTIVE, retires=False)
    right = ApiKeyVerification(outcome=KeyVerificationOutcome.VERIFIED, key=_key(), secret_matches=True)
    assert held.present(session.session_id, right)
    assert held.check(session, facts) is None


def test_another_keys_secret_does_not_admit_a_request_of_this_session() -> None:
    session, facts = _lease()
    held = _held(_key(), OPEN_GATE, session.session_id)
    other = ApiKeyVerification(outcome=KeyVerificationOutcome.VERIFIED, key=_key(key_id=uuid4()), secret_matches=True)
    assert not held.present(session.session_id, other)
    assert held.check(session, facts) == KeySessionRefusal(AccessDenialCode.KEY_INACTIVE, retires=False)


def test_a_session_no_longer_held_is_refused_and_ended() -> None:
    session, facts = _lease()
    held = _held(_key(), OPEN_GATE, session.session_id)
    held.release(session.session_id)
    assert held.check(session, facts) == KeySessionRefusal(AccessDenialCode.DOOR_UNAVAILABLE, retires=True)
    assert held.holder(KEY_ID) is None
