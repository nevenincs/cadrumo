"""The key-admitted sessions one profile holds, and the conditions each is evaluated on.

A key presented through the door admits a session for the key's profile with
nobody signed in. The session lives on one door connection of one runtime
boot. The door keeps nothing between requests: it presents the key again
before each request, and the runtime admits that request only when the
presented secret matched the stored verifier. A wrong secret refuses the
request and leaves the session standing, so a stranger who knows a key id
cannot end the session of the client holding the key.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from uuid import UUID

from cadrumo.application.user_profile.access_contracts import AccessSession, ProfileAccessBinding
from cadrumo.application.user_profile.api_key_store_port import ApiKeyVerification
from cadrumo_client.contracts.access_refusals import AccessDenialCode, AccessDenied, DoorGateFacts
from cadrumo_client.contracts.session_policy import (
    KeyAdmittedSession,
    StoredKey,
    evaluate_key_session_authority,
)

from ..application.session_authority_contracts import SessionAuthorityFacts
from ..application.session_authority_core import KeySessionRefusal

type KeyGate = Callable[[UUID, UUID], tuple[StoredKey | None, DoorGateFacts]]
"""Read, for a door connection and a key id, the stored key and the door's gate as they stand now."""

_STANDING_REFUSALS = frozenset({AccessDenialCode.KEY_STORE_UNAVAILABLE, AccessDenialCode.CLOCK_UNTRUSTED})
"""Refusals that end the use and not the session: each clears without anything changing in the key."""


@dataclass(slots=True)
class _HeldKeySession:
    session: KeyAdmittedSession
    presented_matches: bool


class HeldKeySessions:
    """One profile's key-admitted sessions, each with whether the secret last presented for it matched."""

    def __init__(self, gate: KeyGate | None) -> None:
        """Hold none; without ``gate`` every key-admitted session is refused as the door being unavailable."""
        self._gate = gate
        self._guard = Lock()
        self._held: dict[UUID, _HeldKeySession] = {}

    def hold(
        self,
        *,
        session_id: UUID,
        key: StoredKey,
        binding: ProfileAccessBinding,
        runtime_boot_id: UUID,
        connection_id: UUID,
        issued_at: datetime,
    ) -> None:
        """Hold a session a verified key is about to admit, its secret matched."""
        admitted = KeyAdmittedSession(
            session_id=session_id,
            key_id=key.key_id,
            binding=binding,
            runtime_boot_id=runtime_boot_id,
            door_connection_id=connection_id,
            scope=key.scope,
            issued_at=issued_at,
        )
        with self._guard:
            self._held[session_id] = _HeldKeySession(admitted, presented_matches=True)

    def release(self, session_id: UUID) -> None:
        """Forget a session that was retired or never published."""
        with self._guard:
            self._held.pop(session_id, None)

    def holder(self, key_id: UUID) -> tuple[UUID, UUID] | None:
        """Return the door connection and session holding ``key_id``, if one does."""
        with self._guard:
            for session_id, held in self._held.items():
                if held.session.key_id == key_id:
                    return held.session.door_connection_id, session_id
        return None

    def present(self, session_id: UUID, verification: ApiKeyVerification) -> bool:
        """Record whether a secret presented for the session matched its own key; return whether it did."""
        with self._guard:
            held = self._held.get(session_id)
            if held is None:
                return False
            held.presented_matches = (
                verification.secret_matches
                and verification.key is not None
                and verification.key.key_id == held.session.key_id
            )
            return held.presented_matches

    def check(self, session: AccessSession, facts: SessionAuthorityFacts) -> KeySessionRefusal | None:
        """Evaluate the key-admitted session's door, switch, key, custody and secret conditions now."""
        with self._guard:
            held = self._held.get(session.session_id)
        if held is None or self._gate is None:
            return KeySessionRefusal(AccessDenialCode.DOOR_UNAVAILABLE, retires=True)
        key, gate = self._gate(held.session.door_connection_id, held.session.key_id)
        # The secret is judged per request below, so one that did not match ends no session.
        decision = evaluate_key_session_authority(
            session=held.session,
            key=key,
            secret_matches=True,
            gate=gate,
            profile=facts.profile,
            context=facts.context,
        )
        if isinstance(decision, AccessDenied):
            return KeySessionRefusal(decision.code, retires=decision.code not in _STANDING_REFUSALS)
        if not held.presented_matches:
            return KeySessionRefusal(AccessDenialCode.KEY_INACTIVE, retires=False)
        return None
