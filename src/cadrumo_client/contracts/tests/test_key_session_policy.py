"""A key-admitted session is decided by exactly its own conditions, and the lock-down still holds for the others."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import BaseModel

from cadrumo.application.user_profile.access_contracts import (
    AccessEvaluationContext,
    AccessSession,
    ClockState,
    KeyState,
    KeyStoreState,
    LoginEligibility,
    OsLoginContext,
    ProfileAccessBinding,
    ProfileAccessState,
    SessionKind,
    SessionState,
)
from cadrumo_client.contracts.access_refusals import (
    AccessAllowed,
    AccessDenialCode,
    AccessDenied,
    DoorGateFacts,
)
from cadrumo_client.contracts.access_vocabulary import AccessAction, AccessScope, Availability
from cadrumo_client.contracts.service_access import PeerClass
from cadrumo_client.contracts.session_policy import (
    KeyAdmittedSession,
    KeySessionAllowed,
    KeySessionDecision,
    StoredKey,
    evaluate_key_session_authority,
    evaluate_session_authority,
)

pytestmark = [pytest.mark.unit, pytest.mark.hex_application]

NOW = datetime(1980, 10, 10, 12, tzinfo=UTC)
READ = "user-profile.read"
WRITE = "user-profile.field-mutation"


def changed[T: BaseModel](model: T, **updates: object) -> T:
    """Revalidate modified facts instead of bypassing validation with model_copy."""
    model_type = model.__class__
    return model_type.model_validate({**{name: getattr(model, name) for name in model_type.model_fields}, **updates})


def scope(*operations: str, actions: frozenset[AccessAction] | None = None) -> AccessScope:
    return AccessScope(
        operations=frozenset(operations),
        actions=frozenset(AccessAction) if actions is None else actions,
        disclosures=frozenset(),
        periods=None,
        allow_period_independent=True,
        allow_delegation=False,
    )


@dataclass(frozen=True)
class KeyCase:
    session: KeyAdmittedSession
    key: StoredKey | None
    secret_matches: bool
    gate: DoorGateFacts
    profile: ProfileAccessState
    context: AccessEvaluationContext
    requested_scope: AccessScope | None = None

    def evaluate(self) -> KeySessionDecision:
        return evaluate_key_session_authority(
            session=self.session,
            key=self.key,
            secret_matches=self.secret_matches,
            gate=self.gate,
            profile=self.profile,
            context=self.context,
            requested_scope=self.requested_scope,
        )


def _binding() -> ProfileAccessBinding:
    return ProfileAccessBinding(
        profile_id=uuid4(),
        installation_id=uuid4(),
        os_owner_id="owner-a",
        custody_generation=1,
        dek_epoch=uuid4(),
    )


@pytest.fixture
def admitted() -> KeyCase:
    """Every condition holds; the profile is otherwise as unfavourable to the old kinds as it can be."""
    binding = _binding()
    boot, connection, key_id = uuid4(), uuid4(), uuid4()
    return KeyCase(
        session=KeyAdmittedSession(
            session_id=uuid4(),
            key_id=key_id,
            binding=binding,
            runtime_boot_id=boot,
            door_connection_id=connection,
            scope=scope(READ),
            issued_at=NOW - timedelta(minutes=1),
        ),
        key=StoredKey(
            key_id=key_id,
            binding=binding,
            scope=scope(READ, WRITE),
            expires_at=NOW + timedelta(days=30),
            state=KeyState.USABLE,
        ),
        secret_matches=True,
        gate=DoorGateFacts(door_live=True, switch_on=True, clock=ClockState.TRUSTED, key_store=KeyStoreState.AVAILABLE),
        profile=ProfileAccessState(
            binding=binding,
            lock_generation=7,
            globally_locked=False,
            automation_enabled=True,
            scope=scope(),
            storage=Availability.AVAILABLE,
            automation_custody=Availability.AVAILABLE,
        ),
        context=AccessEvaluationContext(
            now=NOW,
            monotonic_now=100.0,
            clock_rollback_detected=False,
            runtime_boot_id=boot,
            connection_id=connection,
            authenticated_client_id=uuid4(),
            login_contexts=(),
            private_work_available=True,
            peer_class=PeerClass.LOCAL_CLIENT,
        ),
        requested_scope=scope(READ),
    )


def test_a_key_admitted_session_with_every_condition_is_admitted_until_its_key_expires(admitted: KeyCase) -> None:
    decision = admitted.evaluate()
    assert isinstance(decision, KeySessionAllowed)
    assert admitted.key is not None
    assert decision.profile_id == admitted.session.binding.profile_id
    assert decision.session_id == admitted.session.session_id
    assert decision.key_id == admitted.key.key_id
    assert decision.key_expires_at == admitted.key.expires_at


type Flip = Callable[[KeyCase], KeyCase]


def _gate(**updates: object) -> Flip:
    return lambda case: replace(case, gate=changed(case.gate, **updates))


def _key(**updates: object) -> Flip:
    def flip(case: KeyCase) -> KeyCase:
        assert case.key is not None
        return replace(case, key=changed(case.key, **updates))

    return flip


def _session(**updates: object) -> Flip:
    return lambda case: replace(case, session=changed(case.session, **updates))


def _context(**updates: object) -> Flip:
    return lambda case: replace(case, context=changed(case.context, **updates))


def _profile(**updates: object) -> Flip:
    return lambda case: replace(case, profile=changed(case.profile, **updates))


def _password_changed(case: KeyCase) -> KeyCase:
    moved = changed(case.profile.binding, custody_generation=case.profile.binding.custody_generation + 1)
    return replace(case, profile=changed(case.profile, binding=moved))


def _key_binding(**updates: object) -> Flip:
    def flip(case: KeyCase) -> KeyCase:
        assert case.key is not None
        return replace(case, key=changed(case.key, binding=changed(case.key.binding, **updates)))

    return flip


def _other_profile(case: KeyCase) -> KeyCase:
    return replace(case, profile=changed(case.profile, binding=_binding()))


# Each row flips exactly one fact of an admitted case; each condition of the
# key-admitted session is therefore shown necessary on its own.
NECESSARY_CONDITIONS: dict[str, tuple[Flip, AccessDenialCode]] = {
    "door class not live": (_gate(door_live=False), AccessDenialCode.DOOR_UNAVAILABLE),
    "switch off": (_gate(switch_on=False), AccessDenialCode.DOOR_SWITCHED_OFF),
    "key absent": (lambda case: replace(case, key=None), AccessDenialCode.KEY_INACTIVE),
    "stored key is another key": (_key(key_id=uuid4()), AccessDenialCode.KEY_INACTIVE),
    "secret does not match": (
        lambda case: replace(case, secret_matches=False),
        AccessDenialCode.KEY_INACTIVE,
    ),
    "key marked expired": (_key(state=KeyState.EXPIRED), AccessDenialCode.KEY_EXPIRED),
    "key expiry reached": (_key(expires_at=NOW), AccessDenialCode.KEY_EXPIRED),
    "clock untrusted for a dated key": (
        _gate(clock=ClockState.CLOCK_UNTRUSTED),
        AccessDenialCode.CLOCK_UNTRUSTED,
    ),
    "session scope beyond the key": (
        _session(scope=scope(READ, "user-profile.other")),
        AccessDenialCode.PRIVILEGE_EXPANSION,
    ),
    "session actions beyond the key": (
        _key(scope=scope(READ, WRITE, actions=frozenset({AccessAction.OBSERVE}))),
        AccessDenialCode.PRIVILEGE_EXPANSION,
    ),
    "requested operation outside the key": (
        lambda case: replace(case, requested_scope=scope("user-profile.other")),
        AccessDenialCode.PRIVILEGE_EXPANSION,
    ),
    "key store unavailable": (
        _gate(key_store=KeyStoreState.KEY_STORE_UNAVAILABLE),
        AccessDenialCode.KEY_STORE_UNAVAILABLE,
    ),
    "key wraps another DEK epoch": (_key_binding(dek_epoch=uuid4()), AccessDenialCode.CUSTODY_CHANGED),
    "key of another installation": (_key_binding(installation_id=uuid4()), AccessDenialCode.CUSTODY_CHANGED),
    "key of another OS owner": (_key_binding(os_owner_id="owner-b"), AccessDenialCode.CUSTODY_CHANGED),
    "session of another profile": (_other_profile, AccessDenialCode.PROFILE_MISMATCH),
    "profile storage unavailable": (_profile(storage=Availability.UNAVAILABLE), AccessDenialCode.STORAGE_UNAVAILABLE),
    "another runtime boot": (_context(runtime_boot_id=uuid4()), AccessDenialCode.RUNTIME_CHANGED),
    "another door connection": (_context(connection_id=uuid4()), AccessDenialCode.CONNECTION_MISMATCH),
}


@pytest.mark.parametrize("name", list(NECESSARY_CONDITIONS))
def test_each_condition_of_a_key_admitted_session_is_necessary(admitted: KeyCase, name: str) -> None:
    flip, code = NECESSARY_CONDITIONS[name]
    assert isinstance(admitted.evaluate(), KeySessionAllowed)
    assert flip(admitted).evaluate() == AccessDenied(code=code)


def _signed_out(case: KeyCase) -> KeyCase:
    return replace(case, context=changed(case.context, login_contexts=()))


def _logins_ineligible(case: KeyCase) -> KeyCase:
    login = OsLoginContext(
        login_id="login-a",
        os_owner_id="owner-a",
        active=False,
        unattended=LoginEligibility.INELIGIBLE,
        credential_facilities=Availability.UNAVAILABLE,
    )
    return replace(case, context=changed(case.context, login_contexts=(login,)))


# Each row changes one fact that decides the old session kinds; none decides a
# key-admitted session. There is no screen-lock row: the policy reads no screen lock.
IRRELEVANT_FACTS: dict[str, Flip] = {
    "nobody signed in": _signed_out,
    "only an inactive, ineligible login": _logins_ineligible,
    "profile locked down": _profile(globally_locked=True),
    "lock-down generation moved": _profile(lock_generation=8),
    "automation switched off": _profile(automation_enabled=False),
    "old automation custody unavailable": _profile(automation_custody=Availability.UNAVAILABLE),
    "profile ceiling grants nothing": _profile(scope=scope()),
    "rollback latch set": _context(clock_rollback_detected=True),
    "private-work fence closed": _context(private_work_available=False),
    "another authenticated client": _context(authenticated_client_id=uuid4()),
    "monotonic clock reset": _context(monotonic_now=0.0),
    "password changed (custody generation moved)": _password_changed,
    "clock untrusted for a key with no expiry": lambda case: _gate(clock=ClockState.CLOCK_UNTRUSTED)(
        _key(expires_at=None)(case)
    ),
}


@pytest.mark.parametrize("name", list(IRRELEVANT_FACTS))
def test_sign_in_lock_down_and_old_conditions_change_nothing_for_a_key_admitted_session(
    admitted: KeyCase, name: str
) -> None:
    decision = IRRELEVANT_FACTS[name](admitted).evaluate()
    assert isinstance(decision, KeySessionAllowed)


def test_every_irrelevant_fact_at_once_changes_nothing(admitted: KeyCase) -> None:
    case = admitted
    for flip in IRRELEVANT_FACTS.values():
        case = flip(case)
    assert isinstance(case.evaluate(), KeySessionAllowed)


def test_verification_names_no_operation_and_judges_the_session_scope(admitted: KeyCase) -> None:
    assert isinstance(replace(admitted, requested_scope=None).evaluate(), KeySessionAllowed)


def test_a_key_with_no_expiry_admits_with_no_expiry(admitted: KeyCase) -> None:
    decision = _key(expires_at=None)(admitted).evaluate()
    assert isinstance(decision, KeySessionAllowed)
    assert decision.key_expires_at is None


def _person_and_service_tree(case: KeyCase) -> tuple[AccessSession, AccessSession]:
    """A person's session and the attended child the service tree is issued from it."""
    person = AccessSession(
        session_id=uuid4(),
        binding=case.profile.binding,
        profile_lock_generation=case.profile.lock_generation,
        runtime_boot_id=case.context.runtime_boot_id,
        connection_id=case.context.connection_id,
        client_id=case.context.authenticated_client_id,
        kind=SessionKind.HUMAN,
        originating_login_id="login-a",
        state=SessionState.ACTIVE,
        scope=changed(scope(READ), allow_delegation=True),
        issued_at=NOW - timedelta(minutes=2),
        expires_at=NOW + timedelta(hours=1),
        issued_monotonic=10.0,
    )
    tree = AccessSession(
        session_id=uuid4(),
        binding=case.profile.binding,
        profile_lock_generation=case.profile.lock_generation,
        runtime_boot_id=case.context.runtime_boot_id,
        connection_id=case.context.connection_id,
        client_id=case.context.authenticated_client_id,
        kind=SessionKind.ATTENDED,
        originating_login_id="login-a",
        state=SessionState.ACTIVE,
        scope=scope(READ),
        parent_session_id=person.session_id,
        issued_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(minutes=3),
        issued_monotonic=20.0,
    )
    return person, tree


def _old_kind_decisions(case: KeyCase, profile: ProfileAccessState) -> tuple[object, object]:
    """Decide the person's and the service tree's sessions, issued on ``case``, against ``profile``."""
    login = OsLoginContext(
        login_id="login-a",
        os_owner_id="owner-a",
        active=True,
        unattended=LoginEligibility.UNKNOWN,
        credential_facilities=Availability.AVAILABLE,
    )
    context = changed(case.context, login_contexts=(login,))
    person, tree = _person_and_service_tree(case)
    return (
        evaluate_session_authority(
            session=person, ancestors=(), grant=None, key=None, profile=profile, context=context
        ),
        evaluate_session_authority(
            session=tree, ancestors=(person,), grant=None, key=None, profile=profile, context=context
        ),
    )


def test_a_person_and_a_service_tree_session_are_admitted_on_an_open_profile(admitted: KeyCase) -> None:
    person_decision, tree_decision = _old_kind_decisions(admitted, admitted.profile)
    assert isinstance(person_decision, AccessAllowed)
    assert isinstance(tree_decision, AccessAllowed)


@pytest.mark.parametrize(
    "flip",
    [_profile(globally_locked=True), _profile(lock_generation=8)],
    ids=["locked down", "lock-down generation moved"],
)
def test_a_locked_down_profile_still_refuses_person_and_service_tree_sessions(admitted: KeyCase, flip: Flip) -> None:
    locked = flip(admitted)
    refused = AccessDenied(code=AccessDenialCode.PROFILE_LOCKED)
    assert _old_kind_decisions(admitted, locked.profile) == (refused, refused)
    assert isinstance(locked.evaluate(), KeySessionAllowed)
