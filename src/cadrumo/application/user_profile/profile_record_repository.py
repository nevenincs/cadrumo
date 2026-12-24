"""Session-bound read authority for the capsule-resident current record.

This is intentionally not a generic persistence repository.  It cannot create
rows, save arbitrary aggregates, delete, tombstone, or reactivate anything.
The physical capsule lifecycle stages and publishes bytes; this narrow owner
only authenticates the one exact current fact record for an already-bound
session.

Core types:
:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING
from uuid import UUID

from ...core.paths import effective_storage_root
from ...core.process_binding import ProcessScopedBinding
from ...core.reading_process import refuse_migration_in_reading_process
from ...core.time.clock import now as clock_utc_now
from ...domain.buckets.event import BucketEventType
from ...domain.user_profile.errors import ProfileNotFoundError
from ...domain.user_profile.schema_migration import (
    ascendant_disability_rows_pending,
    pending_cleared_payer_fact_paths,
    rental_tier_finding_pending,
)
from ...domain.user_profile.values import (
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
    create_user_profile_record,
)
from .capsule_record import (
    ProfileRecordCommandEvent,
    ProfileRecordConflictError,
    ProfileRecordIntegrityError,
    ProfileRecordMigrationRequiredError,
    ProfileRecordSession,
    ProfileRecordStore,
)
from .custody_ports import (
    profile_custody_record_session_material,
)
from .login_session_port import profile_current_bucket_session, profile_session_serves_bucket
from .profile_schema_migration import migrate_profile_record_on_open

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource


@dataclass(frozen=True, slots=True)
class ProfileRecordAuthority:
    """The current record authority together with how it became current.

    The two ways an authority becomes current are not the same kind of fact.
    One is DERIVED: a login opens a custody session and the authority is
    minted from it, so the session is what makes the authority true and the
    authority cannot outlive it. The other is BOUND: a caller holding a record
    session it opened itself installs it explicitly, and owns its lifetime end
    to end.

    Only the derived kind is retired by the disappearance of a custody
    session, which is why the distinction is recorded rather than inferred --
    inferring it from "is a custody session live?" alone would revoke every
    explicitly bound authority the moment no profile happened to be logged in.

    Session and provenance travel as one value so they cannot drift: an
    authority whose flag said "explicitly bound" while its session was minted
    by a login would survive that login's logout, which is the exact state
    this pairing makes unrepresentable.
    """

    session: ProfileRecordSession
    session_derived: bool


ACTIVE_RECORD_AUTHORITY: ProcessScopedBinding[ProfileRecordAuthority] = ProcessScopedBinding(
    "active_profile_record_authority"
)
"""The authenticated record authority this PROCESS currently holds.

Process-wide for the same reason the custody session it is minted beside is:
one profile is unlocked per process, and a credential surface that
authenticates inside its own event loop or on a thread worker must be
observable from the surface that reads facts afterwards.
"""

_RECORD_AUTHORITY_TRANSITION = RLock()
"""Makes choosing and replacing the process's record authority one step.

Installing an authority closes the one it replaces. Two threads that both find
none, as a background reader and the first operation after a sign-in do, would
otherwise each derive their own, and the second install would close the first
while its holder is about to decrypt with it.

Derivation runs under this lock and takes only the custody session's own inner
locks. The worker's custody lock may be held when this one is taken, never the
other way round.
"""


_NO_INVOCATION_PROFILE_SCOPE = object()
_EMPTY_INVOCATION_PROFILE_RECORD = object()
_INVOCATION_PROFILE_RECORD: ContextVar[UserProfileRecord | object] = ContextVar(
    "invocation_profile_record",
    default=_NO_INVOCATION_PROFILE_SCOPE,
)


@contextmanager
def invocation_profile_record_handoff() -> Generator[None]:
    """Scope one authenticated profile record to one CLI invocation.

    CLI composition reads the selected profile once to snapshot its output
    language. A calculation command can consume that exact authenticated
    record as its initial profile load. The :class:`ContextVar` is entered by
    the CLI root and reset when Click closes the invocation, so a live profile
    session cannot carry plaintext record data into a later command.
    """
    token = _INVOCATION_PROFILE_RECORD.set(_EMPTY_INVOCATION_PROFILE_RECORD)
    try:
        yield
    finally:
        _INVOCATION_PROFILE_RECORD.reset(token)


def publish_invocation_profile_record(record: UserProfileRecord) -> None:
    """Offer a :class:`~cadrumo.domain.user_profile.values.UserProfileRecord` to its current CLI invocation."""
    if _INVOCATION_PROFILE_RECORD.get() is not _NO_INVOCATION_PROFILE_SCOPE:
        _INVOCATION_PROFILE_RECORD.set(record)


def take_invocation_profile_record(profile_id: str | UUID) -> UserProfileRecord | None:
    """Consume the invocation record when it belongs to ``profile_id``."""
    record = _INVOCATION_PROFILE_RECORD.get()
    if not isinstance(record, UserProfileRecord) or record.profile_id != str(profile_id):
        return None
    _INVOCATION_PROFILE_RECORD.set(_EMPTY_INVOCATION_PROFILE_RECORD)
    return record


def _active_record_session() -> ProfileRecordSession | None:
    """Return the currently installed record session, whatever installed it."""
    authority = ACTIVE_RECORD_AUTHORITY.get()
    return None if authority is None else authority.session


def activate_profile_record_session(session: ProfileRecordSession) -> None:
    """Install the authenticated record authority for the active process session.

    The caller has already authenticated and bound the matching custody DEK.  A
    later login must retire the old record authority before publishing the new
    one, so a profile switch cannot leave facts decryptable through a prior
    session.
    """
    with _RECORD_AUTHORITY_TRANSITION:
        previous = active_profile_record_session()
        if previous is not None and previous is not session:
            previous.close()
        ACTIVE_RECORD_AUTHORITY.bind(ProfileRecordAuthority(session=session, session_derived=True))


def bind_active_profile_record_session(session: ProfileRecordSession) -> ProfileRecordSession | None:
    """Bind a candidate record authority without retiring the prior session.

    Returning the prior authority leaves its lifetime with the caller. The
    candidate's record authority is derived from the live custody session that
    the caller binds for the same profile.
    """
    with _RECORD_AUTHORITY_TRANSITION:
        previous = active_profile_record_session()
        # A session-derived authority remains readable only while the matching
        # custody session is live, as with the activating door.
        ACTIVE_RECORD_AUTHORITY.bind(ProfileRecordAuthority(session=session, session_derived=True))
        return previous


def active_profile_record_session() -> ProfileRecordSession | None:
    """Return the record session this process currently holds, whatever installed it."""
    return _active_record_session()


def _stale_record_conflict(
    current: UserProfileRecord, *, expected_revision: int, expected_digest: str
) -> ProfileRecordConflictError:
    """The compare-and-swap refusal naming revisions only, never values or content hashes."""
    return ProfileRecordConflictError(
        "profile record revision compare-and-swap failed",
        context={
            "expected_revision": expected_revision,
            "current_revision": current.record_revision,
            "digest_matches": current.content_digest == expected_digest,
        },
    )


def close_active_profile_record_session() -> None:
    """Zeroise and clear the process-local record authority."""
    with _RECORD_AUTHORITY_TRANSITION:
        session = active_profile_record_session()
        if session is not None:
            session.close()
        ACTIVE_RECORD_AUTHORITY.bind(None)


def profile_record_session_if_authenticated(
    profile_id: str | UUID,
    *,
    profile_decode_context: ProfileDecodeContext,
) -> ProfileRecordSession | None:
    """Return the record authority serving this UUID, or ``None`` when none is live.

    This is the structural answer to "is this profile unlocked?", and callers
    that need to tell a LOCKED profile from a broken one ask it here rather
    than inferring the answer from a refusal message.  An absent session is an
    ordinary, expected state -- the operator has simply not logged in -- so it
    is reported as an absence rather than raised;
    :func:`require_profile_record_session` converts it for the callers whose
    contract is a session or nothing.

    The installed authority is process-local, so a second profile becoming
    the live custody session in the same process would otherwise be read
    through the first profile's latched authority -- or, because the identity
    guard refuses that, not be readable at all until the process restarts.
    An authority that does not serve the requested UUID is therefore re-derived
    rather than refused outright.

    Re-derivation stays as narrow as the first derivation: it succeeds only
    from the requested profile's already-open custody session, so an
    unauthenticated profile remains unreadable, and installing the derived
    authority retires the one it replaces so a switch cannot leave facts
    decryptable through a prior session.

    A latched authority must be LIVE as well as correctly addressed. Retirement
    zeroises the key in place and leaves the object latched, so the identity
    check alone cannot tell a retired authority from a working one: a span that
    binds a session, has it retired under it, and then restores its own prior
    binding on exit hands the next caller a UUID-matching authority with no key
    behind it. That reached the caller as an integrity error from deep inside
    the decrypt, blaming the read for a decision made when the session was
    reused.

    A retired authority is therefore treated exactly as an absent one -- it
    carries no authority, so it is re-derived where a live custody session
    exists and reported absent where none does. Nothing is unbound on the
    declining path: a read that declines should not mutate process state, and a
    successful later derivation replaces the dead reference anyway.

    A SESSION-DERIVED authority must also still be BACKED. Login mints it from
    a live custody session and latches it, and nothing re-checked that
    derivation afterwards, so closing the bucket session by any path other than
    the strong logout left the authority behind and facts readable through it:
    within one process, "logged out" and "record authority gone" were different
    states, and a health check after a logout still read facts through the
    survivor. The custody session is therefore consulted on every resolution of
    a derived authority -- an in-memory check, no capsule read -- and one whose
    session is gone declines exactly as an absent one does.

    An EXPLICITLY BOUND authority is untouched by this. A caller that opened a
    record session itself and installed it owns its lifetime; requiring a live
    custody session behind it would revoke every such binding the moment no
    profile happened to be logged in, which is a different behaviour, not a
    stricter one.

    Declining does not zeroise it: a reader does not own either session's
    lifetime. The owner closes the record authority through
    :func:`close_active_profile_record_session` when retiring local custody.

    The check, the derivation and the installation are one step for every
    thread, so concurrent callers share one derived authority.

    A ``profile_id`` that is not a canonical UUID still raises: that is a
    caller defect rather than a lock state, and returning ``None`` for it would
    let a malformed identity read as a merely locked profile.
    """
    try:
        identity = UUID(str(profile_id))
    except ValueError as exc:
        raise ProfileNotFoundError("profile identity is not a canonical UUID") from exc
    with _RECORD_AUTHORITY_TRANSITION:
        record_authority = ACTIVE_RECORD_AUTHORITY.get()
        if (
            record_authority is not None
            and record_authority.session.profile_id == identity
            and not record_authority.session.closed
        ):
            session = record_authority.session
            if profile_decode_context != session.profile_decode_context:
                raise ProfileRecordIntegrityError(
                    "profile record access crossed the pinned authority generation boundary",
                )
            if not record_authority.session_derived:
                return session
            if _live_custody_session_backs(identity):
                return session
            return None
        derived = _record_session_from_live_custody_session(
            identity,
            profile_decode_context=profile_decode_context,
        )
        if derived is None:
            return None
        activate_profile_record_session(derived)
        return derived


def require_profile_record_session(
    profile_id: str | UUID,
    *,
    profile_decode_context: ProfileDecodeContext,
) -> ProfileRecordSession:
    """Return the record authority that serves this exact UUID, or refuse.

    The authority resolution itself lives in
    :func:`profile_record_session_if_authenticated`; this door is for callers
    whose contract admits no absence.

    Raises:
        ProfileNotFoundError: When no authenticated session serves this UUID,
            or when ``profile_id`` is not a canonical UUID.
    """
    session = profile_record_session_if_authenticated(
        profile_id,
        profile_decode_context=profile_decode_context,
    )
    if session is None:
        raise ProfileNotFoundError("profile facts require an authenticated session for this committed capsule")
    return session


def _live_custody_session_backs(profile_id: UUID) -> bool:
    """Return whether a custody session is both serving and still usable.

    Two questions, deliberately asked together. Identity alone is what the
    substrate's own reuse predicate answers, and it is not sufficient here: a
    session is sealed IN PLACE, so a closed one keeps naming its bucket and
    keeps satisfying an identity comparison long after its key is zeroised.
    Reading the seal is what turns "a session exists for this profile" into
    "a session that can still decrypt exists for this profile", which is the
    property a record authority actually depends on.

    Both are in-memory reads; nothing is opened and no capsule file is
    touched, so this is cheap enough to ask on every resolution.
    """
    live = profile_current_bucket_session()
    return live is not None and profile_session_serves_bucket(live, str(profile_id)) and not live.sealed


def _record_session_from_live_custody_session(
    profile_id: UUID,
    *,
    profile_decode_context: ProfileDecodeContext,
) -> ProfileRecordSession | None:
    """Derive record authority only from the exact already-open custody session."""
    material = profile_custody_record_session_material(profile_id)
    if material is None:
        return None
    return ProfileRecordSession.from_envelope(
        envelope=material.envelope,
        dek=material.dek,
        profile_decode_context=profile_decode_context,
    )


class ProfileRecordRepository:
    """Read exactly one encrypted current record through an authenticated session."""

    def __init__(self, *, session: ProfileRecordSession, root: Path | None = None) -> None:
        """Initialize a session-bound repository at the effective storage root."""
        self.session = session
        self._root = effective_storage_root(root)

    @classmethod
    def for_current_session(
        cls,
        profile_id: str | UUID,
        *,
        root: Path | None = None,
        profile_decode_context: ProfileDecodeContext,
    ) -> ProfileRecordRepository:
        """Create a repository using the authenticated session for this profile."""
        return cls(
            session=require_profile_record_session(
                profile_id,
                profile_decode_context=profile_decode_context,
            ),
            root=root,
        )

    @property
    def profile_id(self) -> UUID:
        """Return the UUID served by the authenticated record session."""
        return self.session.profile_id

    def load(self, profile_id: str | UUID, *, migrate_schema: bool = True) -> UserProfileRecord:
        """Load the authenticated record, with optional migration on open."""
        identity = UUID(str(profile_id))
        if identity != self.session.profile_id:
            raise ProfileNotFoundError("profile record session does not serve the requested UUID")
        store = ProfileRecordStore(session=self.session, root=self._root)
        try:
            return store.load().record
        except ProfileRecordMigrationRequiredError:
            if not migrate_schema:
                raise
            refuse_migration_in_reading_process()
            migrate_profile_record_on_open(self.session, root=self._root)
            return store.load().record

    def pending_cleared_payer_fact_paths(self, profile_id: str | UUID) -> tuple[str, ...]:
        """Return payer-fact paths a schema migration cleared that are still unanswered."""
        record = self.load(profile_id)
        migrations = ProfileRecordStore(session=self.session, root=self._root).schema_migrations()
        return pending_cleared_payer_fact_paths(record, migrations)

    def rental_tier_finding_pending(self, profile_id: str | UUID) -> bool:
        """Report whether a migration cleared a stored reduction tier that no recorded lease has replaced."""
        record = self.load(profile_id)
        migrations = ProfileRecordStore(session=self.session, root=self._root).schema_migrations()
        return rental_tier_finding_pending(record, migrations)

    def ascendant_disability_rows_pending(self, profile_id: str | UUID) -> tuple[str, ...]:
        """Return the ascendant rows whose stored disability key a migration cleared and that still owe its facts."""
        record = self.load(profile_id)
        migrations = ProfileRecordStore(session=self.session, root=self._root).schema_migrations()
        return ascendant_disability_rows_pending(record, migrations)

    def complete_setup(
        self,
        profile_id: str | UUID,
        *,
        expected_revision: int,
        expected_content_digest: str,
        now: datetime | None = None,
        authority: GovernedFactSource,
    ) -> UserProfileRecord:
        """CAS-complete setup; the lifecycle owns the physical replacement.

        Judged through the same authority every fact-writing door uses, but at
        the strictest setting the authority offers. A profile born incomplete
        defers exactly the missing-required-field issues, and this promotion is
        the moment they come due: COMPLETE is not a label for a record that has
        stopped being edited, it is the CLAIM that nothing required is missing.
        Promoting without re-applying them publishes that claim about a record
        that does not support it, and every downstream surface reading setup
        state then trusts it -- which is why this door judges harder than the
        doors that merely write a fact, rather than the same amount.

        The already-COMPLETE early return above stays ahead of the judgement on
        purpose: it is an idempotent no-op that publishes nothing, so holding it
        to a contract a stored record may predate would refuse a caller that
        changes no state.

        Raises:
            ProfileNotFoundError: When the bound session does not serve
                ``profile_id``.
            ProfileRecordConflictError: When the compare-and-swap fails.
            ProfileSchemaValidationError: When the record does not satisfy the
                complete-profile contract it is being promoted into.
        """
        from .validation import reject_invalid_profile_facts

        identity = UUID(str(profile_id))
        if identity != self.session.profile_id:
            raise ProfileNotFoundError("profile record session does not serve the requested UUID")
        current = self.load(identity)
        if current.record_revision != expected_revision or current.content_digest != expected_content_digest:
            raise _stale_record_conflict(
                current, expected_revision=expected_revision, expected_digest=expected_content_digest
            )
        if current.setup_state is ProfileSetupState.COMPLETE:
            return current
        profile_context = self.session.profile_decode_context
        reject_invalid_profile_facts(
            str(identity),
            current.facts,
            require_complete=True,
            schema=profile_context.schema,
            authority=authority,
        )
        occurred_at = (now or clock_utc_now()).astimezone(UTC)
        replacement = create_user_profile_record(
            context=self.session.create_context(),
            profile_id=current.profile_id,
            facts=current.facts,
            setup_state=ProfileSetupState.COMPLETE,
            record_revision=current.record_revision + 1,
            previous_record_digest=current.content_digest,
            created_at=current.created_at,
            updated_at=occurred_at,
        )
        from .lifecycle import ProfileCapsuleLifecycle

        # The lifecycle serves this record replacement only to profile commands;
        # this explicit command owner is its sole cross-class caller.
        ProfileCapsuleLifecycle(root=self._root).replace_record_for_profile_command(
            profile_id=identity,
            record_session=self.session,
            replacement=replacement,
            event=ProfileRecordCommandEvent(
                event_type=BucketEventType.PROFILE_SETUP_COMPLETED,
                occurred_at=occurred_at.isoformat(),
            ),
            expected_revision=expected_revision,
            expected_content_digest=expected_content_digest,
        )
        return replacement

    def apply_fact_changes(
        self,
        profile_id: str | UUID,
        *,
        facts: tuple[UserProfileFact, ...],
        expected_revision: int,
        expected_content_digest: str,
        event_type: BucketEventType,
        event_payload: Mapping[str, str],
        now: datetime | None = None,
    ) -> UserProfileRecord:
        """CAS-publish an explicit fact replacement and its command event.

        ``facts`` is the complete next exact fact sequence, rather than an
        implicit upsert patch.  Callers must load and compose that sequence
        first, which keeps every mutation revision-bound and makes a cleared
        fact as explicit as an added one.  The lifecycle publishes the
        encrypted replacement and its authenticated event in the same capsule
        data-file replacement.

        ``event_type`` is the closed catalogue member, never a free string, and
        the command witness it is carried on declares the same closed type, so a
        caller-invented string can no longer travel as far as the capsule
        writer.  Taking the member here rather than a string puts the accepted
        set in front of the caller at the call site, where the alternative was a
        refusal deep inside the writer that cost the whole command -- every fact
        it carried included.
        """
        identity = UUID(str(profile_id))
        # Narrowed here rather than trusted, so an untyped caller is refused
        # BEFORE the record is read and the replacement composed.  The command
        # witness below now declares the closed member itself and would refuse
        # too, but only after the load and the compare-and-swap have run.
        event = BucketEventType(event_type)
        if identity != self.session.profile_id:
            raise ProfileNotFoundError("profile record session does not serve the requested UUID")
        current = self.load(identity)
        if current.record_revision != expected_revision or current.content_digest != expected_content_digest:
            raise _stale_record_conflict(
                current, expected_revision=expected_revision, expected_digest=expected_content_digest
            )
        occurred_at = (now or clock_utc_now()).astimezone(UTC)
        replacement = create_user_profile_record(
            context=self.session.create_context(),
            profile_id=current.profile_id,
            facts=facts,
            setup_state=current.setup_state,
            record_revision=current.record_revision + 1,
            previous_record_digest=current.content_digest,
            created_at=current.created_at,
            updated_at=occurred_at,
        )
        from .lifecycle import ProfileCapsuleLifecycle

        # The lifecycle serves this record replacement only to profile commands;
        # this explicit command owner is its sole cross-class caller.
        ProfileCapsuleLifecycle(root=self._root).replace_record_for_profile_command(
            profile_id=identity,
            record_session=self.session,
            replacement=replacement,
            event=ProfileRecordCommandEvent(
                event_type=event,
                occurred_at=occurred_at.isoformat(),
                payload=event_payload,
            ),
            expected_revision=expected_revision,
            expected_content_digest=expected_content_digest,
        )
        return replacement


__all__ = [
    "ProfileRecordRepository",
    "activate_profile_record_session",
    "active_profile_record_session",
    "bind_active_profile_record_session",
    "close_active_profile_record_session",
    "invocation_profile_record_handoff",
    "profile_record_session_if_authenticated",
    "publish_invocation_profile_record",
    "require_profile_record_session",
    "take_invocation_profile_record",
]
