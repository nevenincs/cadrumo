"""Shared profile-fact write door.

The interactive wizard, the ``config profile`` manager screens and the
capability and descendiente verbs all publish exact profile-fact
replacements through one shared writer, and each names itself with one
closed :class:`ProfileFactWriteDoor` member.  The door is a payload
descriptor, never an event type: every write emits exactly one
:class:`~cadrumo.domain.buckets.event.BucketEventType.PROFILE_VALUES_UPDATED`
bucket event, and the surface identity travels beside the change in the
event payload.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from ...domain.buckets.event import BucketEventType
from ...domain.user_profile.errors import ProfileSchemaValidationError
from ...domain.user_profile.setup_answers import (
    EJERCICIO_STATED_PROFILE_PATHS,
    PROFILE_OUTPUT_LANGUAGE_PATH,
    WHOLE_EJERCICIO_PROFILE_PATHS,
)
from ...domain.user_profile.values import (
    ProfileFactEffectiveWindow,
    ProfileSetupState,
    UserProfileFact,
    UserProfileRecord,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.authority_artifact import ProfileDecodeContext
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
    from ...domain.user_profile.schema import ProfileSchemaDefinition


class ProfileFactWriteDoor(StrEnum):
    """Which operator surface published a profile-fact change.

    The door is a payload descriptor, never an event type.  A profile-fact
    write emits exactly one bucket event, that event's id becomes the record
    row's lineage witness, and the event names the DATA CHANGE:
    :attr:`~cadrumo.domain.buckets.event.BucketEventType.PROFILE_VALUES_UPDATED`.
    Which operator surface collected the answers is a separate axis, so it
    travels beside the change rather than displacing its identity — a history
    query asking "when did these values last change" reads the event type,
    and one asking "which surface changed them" reads this key.

    Encoding the door in the event type instead is what broke the edit path:
    every wizard write stamped a surface-shaped string that the closed
    :class:`~cadrumo.domain.buckets.event.BucketEventType` does not contain, and the
    capsule writer refused the whole command rather than recording anything.

    The taxonomy spans every surface that writes profile facts, not only the
    wizard: the command-line manager screens and the ``config profile`` verbs
    publish through this same writer, so their identities belong in the same
    closed set rather than in a second one beside it. Registered descendant
    replacement uses :attr:`MANAGER_DESCENDANTS` and ascendant replacement
    :attr:`MANAGER_ASCENDANTS`. The registered operation records its
    frontend separately from the fact writer's application policy.
    """

    ANSWERS = "wizard.answers"
    PATCH = "wizard.patch"
    MANAGER_FIELD = "manager.field"
    AUTH_CONFIGURE = "auth.configure"
    MANAGER_ROW = "manager.row"
    MANAGER_DESCENDANTS = "manager.descendants"
    MANAGER_ASCENDANTS = "manager.ascendants"
    CLI_PLANTILLA_MEDIA = "cli.plantilla_media"
    MANAGER_PLANTILLA_MEDIA = "manager.plantilla_media"
    MANAGER_IMPUTATION_ELECTION = "manager.imputation_election"


def _effective(record: UserProfileRecord) -> dict[str, object]:
    """Project a record to its effective fact per path for change comparison."""
    from .projections import record_to_effective_facts

    return dict(record_to_effective_facts(record))


def _windowed(record: UserProfileRecord) -> frozenset[tuple[str, date | None, date | None, str]]:
    """Project a record to its dated facts, which the effective fact per path hides.

    Only the latest window at a path is effective, so a change to an earlier
    window leaves :func:`_effective` equal and would read as no change.
    """
    return frozenset(
        (fact.path, fact.valid_from, fact.valid_to, repr(fact.value))
        for fact in record.facts
        if fact.valid_from is not None or fact.valid_to is not None
    )


def _facts_after(
    current: tuple[UserProfileFact, ...], changes: tuple[UserProfileFact, ...]
) -> tuple[UserProfileFact, ...]:
    """Return ``current`` with ``changes`` applied: each change replaces the exact window it names.

    A taxpayer's statements about different ejercicios share one path, so a
    change never reaches past its own window: an undated change replaces only
    the undated fact and every dated fact stands. A dated change with no value
    removes its window; the removed fact is not kept as an empty one, because a
    reader of that window would then see a value that is not there.
    """
    named = {(fact.path, fact.valid_from, fact.valid_to) for fact in changes}
    kept = tuple(fact for fact in current if (fact.path, fact.valid_from, fact.valid_to) not in named)
    stated = tuple(
        fact for fact in changes if fact.value is not None or (fact.valid_from is None and fact.valid_to is None)
    )
    return (*kept, *stated)


def _undated_changes_with_effect(
    current: UserProfileRecord, changes: tuple[UserProfileFact, ...]
) -> tuple[UserProfileFact, ...]:
    """Drop an undated restatement of a dated path's value and refuse an undated change to it.

    A later window supersedes an undated fact at its path, so an undated answer
    there could never take effect: accepting it would report an edit nothing
    reads, and letting it replace the path would erase the dated history. A path
    only a dated fact can answer refuses an undated value even before it holds one.
    """
    from .projections import record_to_path_values

    stored = record_to_path_values(current)
    dated_paths = {fact.path for fact in current.facts if _is_dated(fact)}
    kept: list[UserProfileFact] = []
    for change in changes:
        if _is_dated(change):
            kept.append(change)
            continue
        if change.path in dated_paths and change.value is not None and stored.get(change.path) == _token(change):
            continue
        if change.path in dated_paths or change.path in EJERCICIO_STATED_PROFILE_PATHS:
            raise ProfileSchemaValidationError(
                f"profile field {change.path} is stated per ejercicio and this change names none",
                context={"field": change.path},
                translated_message="application.user_profile.errors.profile_field_needs_ejercicio",
            )
        kept.append(change)
    return tuple(kept)


def _is_dated(fact: UserProfileFact) -> bool:
    return fact.valid_from is not None or fact.valid_to is not None


def _token(fact: UserProfileFact) -> str:
    """Render a fact value as the profile's canonical token, booleans in lowercase."""
    return ("true" if fact.value else "false") if isinstance(fact.value, bool) else str(fact.value)


@dataclass(frozen=True, slots=True)
class JudgedProfileFactChanges:
    """A fact change set the write door has judged against the exact record it changes.

    Judging and publishing are separate steps so a registered operation can
    refuse before it states that anything may have been written: a refusal
    judged here writes nothing, and only :func:`publish_profile_fact_changes`
    can change storage, through a compare-and-swap on :attr:`current`.
    """

    current: UserProfileRecord
    changes: tuple[UserProfileFact, ...]
    facts: tuple[UserProfileFact, ...]


def judge_profile_fact_changes(
    *,
    profile_id: str,
    current: UserProfileRecord,
    changes: tuple[UserProfileFact, ...],
    schema: ProfileSchemaDefinition,
    authority: GovernedFactSource,
) -> JudgedProfileFactChanges:
    """Judge ``changes`` against ``current`` exactly as the write door does, opening no storage.

    ``current`` is the stored :class:`UserProfileRecord` the changes apply to.

    Raises:
        ProfileSchemaValidationError: An undated change to a path stated per
            ejercicio, or a blocking schema issue the change opens.
    """
    changes = _undated_changes_with_effect(current, changes)
    return _judge_candidate(
        profile_id,
        current,
        changes,
        _facts_after(current.facts, changes),
        schema=schema,
        authority=authority,
    )


def _judge_candidate(
    profile_id: str,
    current: UserProfileRecord,
    changes: tuple[UserProfileFact, ...],
    facts: tuple[UserProfileFact, ...],
    *,
    schema: ProfileSchemaDefinition,
    authority: GovernedFactSource,
) -> JudgedProfileFactChanges:
    from .validation import reject_invalid_profile_facts

    reject_invalid_profile_facts(
        profile_id,
        facts,
        require_complete=current.setup_state is not ProfileSetupState.INCOMPLETE,
        schema=schema,
        changed_paths=frozenset(fact.path for fact in changes),
        current_facts=current.facts,
        authority=authority,
    )
    return JudgedProfileFactChanges(current=current, changes=changes, facts=facts)


def _replace_effective_window(
    current: tuple[UserProfileFact, ...],
    change: UserProfileFact,
    window: ProfileFactEffectiveWindow,
) -> tuple[UserProfileFact, ...]:
    from .projections import in_window_order

    start, end = window.valid_from, window.valid_to
    unaffected = tuple(fact for fact in current if fact.path != change.path)
    remaining: list[UserProfileFact] = []
    # Keep the original precedence when multiple overlapping facts resume on the same day.
    for fact in in_window_order(tuple(fact for fact in current if fact.path == change.path)):
        if (fact.valid_to is not None and fact.valid_to < start) or (
            fact.valid_from is not None and fact.valid_from > end
        ):
            remaining.append(fact)
            continue
        if start > date.min and (fact.valid_from is None or fact.valid_from < start):
            remaining.append(fact.model_copy(update={"valid_to": start - timedelta(days=1)}))
        if end < date.max and (fact.valid_to is None or fact.valid_to > end):
            remaining.append(fact.model_copy(update={"valid_from": end + timedelta(days=1)}))
    return (*unaffected, *in_window_order((*remaining, change)))


def publish_profile_fact_changes(
    *,
    profile_id: str,
    judged: JudgedProfileFactChanges,
    door: ProfileFactWriteDoor,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    """CAS-publish a judged change set onto the record it was judged against.

    A record that moved since the judgement is refused by the repository's
    compare-and-swap, so a judgement never reaches a record it did not see.
    """
    return _publish_judged(
        profile_id=profile_id,
        judged=judged,
        door=door,
        profile_decode_context=profile_decode_context,
        authority=authority,
    )


def _publish_judged(
    *,
    profile_id: str,
    judged: JudgedProfileFactChanges,
    door: ProfileFactWriteDoor,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    from .profile_record_repository import ProfileRecordRepository

    repository = ProfileRecordRepository.for_current_session(
        profile_id,
        profile_decode_context=profile_decode_context,
    )
    current = judged.current
    next_facts = judged.facts
    # A write that changes nothing is not a write. Publishing it anyway bumped
    # the revision and appended a profile.values.updated event, so the evidence
    # chain recorded changes that never happened -- and a caller submitting a
    # value identical to the stored one was told it had updated the record.
    # Effective facts are the comparison, not raw values, so an explicit clear
    # (value=None) still reads as a real change against a set path.
    candidate = current.model_copy(update={"facts": next_facts})
    if _effective(current) == _effective(candidate) and _windowed(current) == _windowed(candidate):
        return current
    published = repository.apply_fact_changes(
        profile_id,
        facts=next_facts,
        expected_revision=current.record_revision,
        expected_content_digest=current.content_digest,
        event_type=BucketEventType.PROFILE_VALUES_UPDATED,
        event_payload={"changed_fact_count": str(len(judged.changes)), "door": door.value},
    )
    if PROFILE_OUTPUT_LANGUAGE_PATH in {fact.path for fact in judged.changes}:
        from .language_resolver import refresh_active_profile_output_language

        _mirror_output_language_hint(published)
        refresh_active_profile_output_language()
    return published


def apply_profile_fact_changes(
    *,
    profile_id: str,
    changes: tuple[UserProfileFact, ...],
    door: ProfileFactWriteDoor,
    expected_record: UserProfileRecord | None = None,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    """Publish an exact fact replacement through the active session.

    The writer never touches an aggregate or a generic profile row.  It loads
    the authenticated current record, replaces only the paths the validated
    command names, and asks the record repository to CAS-publish the complete
    resulting sequence with one command event.  A ``value=None`` change is
    retained deliberately: it is the explicit current-record representation
    of clearing an answer.

    A change that carries an effective window replaces only that window at its
    path, so statements about other ejercicios survive; with ``value=None`` it
    removes that window instead of retaining an empty one. An undated change
    never touches a window, and one that a window would shadow is refused.

    This is not the only door onto profile facts -- registration opens the
    initial record and the cotejo censal adopts certificate values -- so what
    is shared is not the door but the JUDGE: every one of them refuses through
    :func:`~cadrumo.application.user_profile.validation.reject_invalid_profile_facts`
    before publishing.  An engine-derived path, an unknown path and a value of
    the wrong shape are refused at whichever write reaches them rather than at
    the surface that happened to collect the answer: a check living only in
    the manager's edit dialog binds nobody who writes through the wizard, the
    CLI or a later surface, and a stored value at a derived path silently
    displaces the computation that owns it.

    Every door publishes the same lifecycle event -- the write IS a profile
    value change, whichever surface collected it -- and distinguishes itself
    through ``door`` in the event payload.  See :class:`ProfileFactWriteDoor`
    for why the surface identity cannot live in the event type.

    Returns:
        The published :class:`UserProfileRecord` carrying the replacement.
    """
    from .profile_record_repository import ProfileRecordRepository

    repository = ProfileRecordRepository.for_current_session(
        profile_id,
        profile_decode_context=profile_decode_context,
    )
    current = expected_record if expected_record is not None else repository.load(profile_id)
    judged = judge_profile_fact_changes(
        profile_id=profile_id,
        current=current,
        changes=changes,
        schema=repository.session.profile_decode_context.schema,
        authority=authority,
    )
    return _publish_judged(
        profile_id=profile_id,
        judged=judged,
        door=door,
        profile_decode_context=profile_decode_context,
        authority=authority,
    )


def _mirror_output_language_hint(published: UserProfileRecord) -> None:
    """Carry the new preference into the bucket's non-secret language hint.

    Sited at the sole fact-write door because that is the only place the
    preference can change. The hint is what a pre-login surface reads when no
    bucket session is bound; nothing wrote it, so that fallback always found
    nothing and the operator's chosen language could not survive a lock.
    """
    from ...core.config_support import coerce_output_language_setting
    from .language_resolver import mirror_profile_output_language_hint
    from .projections import record_to_path_values

    stored = record_to_path_values(published).get(PROFILE_OUTPUT_LANGUAGE_PATH)
    mirror_profile_output_language_hint(
        str(published.profile_id),
        None if stored is None else coerce_output_language_setting(stored),
    )


def judge_manager_profile_field_mutation(
    *,
    profile_id: str,
    path: str,
    value: str,
    expected_revision: int | None = None,
    expected_content_digest: str | None = None,
    effective_window: ProfileFactEffectiveWindow | None = None,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> JudgedProfileFactChanges:
    """Judge the manager's one-field trim-or-clear change against the current record, writing nothing.

    Raises:
        ProfileFieldValueRefusedError: ``path`` lies in a row object (or is a
            row count) that only its section's own registered operation writes;
            nothing is read or written.
    """
    from ...domain.user_profile.schema import normalize_nie_support_number
    from .profile_record_repository import ProfileRecordRepository

    _refuse_governed_row_path(path)
    current = ProfileRecordRepository.for_current_session(
        profile_id,
        profile_decode_context=profile_decode_context,
    ).load(profile_id)
    schema = profile_decode_context.schema
    if expected_revision is not None and expected_content_digest is not None:
        from .edit_baseline import require_profile_edit_baseline

        require_profile_edit_baseline(
            current,
            expected_revision=expected_revision,
            expected_content_digest=expected_content_digest,
            field_paths=(path,) if path in schema.field_paths else (),
        )
    value = value.strip()
    if path == "auth.numero_soporte":
        value = normalize_nie_support_number(value)
    if effective_window is not None:
        return _judge_bounded_field_change(
            profile_id, current, path, value, effective_window, schema=schema, authority=authority
        )
    return judge_profile_fact_changes(
        profile_id=profile_id,
        current=current,
        changes=(UserProfileFact(path=path, value=value or None),),
        schema=schema,
        authority=authority,
    )


def _refuse_governed_row_path(path: str) -> None:
    """Refuse a one-field write into a row its section's own operation alone admits.

    The row operations judge a whole row against rules a single field cannot
    see, so the generic door names the field and that section instead of
    storing what the section would refuse.
    """
    from .governed_profile_rows import governed_row_object_path

    object_path = governed_row_object_path(path)
    if object_path is None:
        return
    from ...core.i18n.render import tr
    from ...domain.user_profile.labels import profile_field_label_key
    from .fact_reading import ProfileFieldValueRefusalKind, ProfileFieldValueRefusedError

    section_key, _, rest = path.partition(".")
    door_section, _, door_field = object_path.partition(".")
    raise ProfileFieldValueRefusedError(
        path=path,
        field_label=tr(profile_field_label_key(section_key, rest.partition(".")[0])),
        kind=ProfileFieldValueRefusalKind.GOVERNED_ROW,
        door=tr(profile_field_label_key(door_section, door_field)),
    )


def _judge_bounded_field_change(
    profile_id: str,
    current: UserProfileRecord,
    path: str,
    value: str,
    window: ProfileFactEffectiveWindow,
    *,
    schema: ProfileSchemaDefinition,
    authority: GovernedFactSource,
) -> JudgedProfileFactChanges:
    if (
        path not in schema.field_paths
        or not schema.field(path).effective_dated
        or path in WHOLE_EJERCICIO_PROFILE_PATHS
    ):
        raise ProfileSchemaValidationError(
            "this profile field does not support a bounded effective interval",
            translated_message="application.user_profile.errors.profile_field_interval_unsupported",
        )
    if not value:
        raise ProfileSchemaValidationError(
            "a bounded effective interval requires a stated value",
            translated_message="application.user_profile.errors.profile_field_interval_value_required",
        )
    change = UserProfileFact(path=path, value=value, valid_from=window.valid_from, valid_to=window.valid_to)
    return _judge_candidate(
        profile_id,
        current,
        (change,),
        _replace_effective_window(current.facts, change, window),
        schema=schema,
        authority=authority,
    )


def publish_manager_profile_field_mutation(
    judged: JudgedProfileFactChanges,
    *,
    profile_id: str,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    """CAS-publish a judged manager field change through the manager's door."""
    return publish_profile_fact_changes(
        profile_id=profile_id,
        judged=judged,
        door=ProfileFactWriteDoor.MANAGER_FIELD,
        profile_decode_context=profile_decode_context,
        authority=authority,
    )


def apply_manager_profile_field_mutation(
    *,
    profile_id: str,
    path: str,
    value: str,
    expected_revision: int | None = None,
    expected_content_digest: str | None = None,
    profile_decode_context: ProfileDecodeContext,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    """Apply the manager's one-field trim-or-clear policy through the sole write door."""
    judged = judge_manager_profile_field_mutation(
        profile_id=profile_id,
        path=path,
        value=value,
        expected_revision=expected_revision,
        expected_content_digest=expected_content_digest,
        profile_decode_context=profile_decode_context,
        authority=authority,
    )
    return publish_manager_profile_field_mutation(
        judged,
        profile_id=profile_id,
        profile_decode_context=profile_decode_context,
        authority=authority,
    )


__all__ = [
    "JudgedProfileFactChanges",
    "ProfileFactWriteDoor",
    "apply_manager_profile_field_mutation",
    "apply_profile_fact_changes",
    "judge_manager_profile_field_mutation",
    "judge_profile_fact_changes",
    "publish_manager_profile_field_mutation",
    "publish_profile_fact_changes",
]
