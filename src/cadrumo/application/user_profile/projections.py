"""Canonical projections from :class:`UserProfileRecord` to consumer shapes.

The schema-driven user-profile backend is the canonical authority. Every
existing consumer (deadlines, filing runtime, overview calendar,
wizard, workflow adapters) reads through one of these projection
helpers rather than keeping its own profile fact decoding branch.

The projections compose against a *fact map* (``path -> str(value)``)
derived from the record. Deadline-engine projection uses the domain
coercer so field-level coercion logic stays in one place.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, TypeGuard

from pydantic import BaseModel

from ...core.hashing import content_hash_hex
from ...core.identity.hex_ids import SnapshotId
from ...core.models import STRICT_FROZEN_CONFIG
from ...domain.calculations.registry.authority import PinnedAuthorityOperation
from ...domain.calculations.registry.iva_regime_vocabulary import default_iva_regime
from ...domain.deadlines.models import IVARegime, TaxpayerProfile
from ...domain.deadlines.profiles import taxpayer_profile_from_mapping
from ...domain.user_profile.errors import ProfileFactUnreadableError, UserProfileValidationError
from ...domain.user_profile.schema import ProfileSchemaDefinition
from ...domain.user_profile.setup_answers import EJERCICIO_STATED_PROFILE_PATHS
from ...domain.user_profile.values import (
    UserProfileFact,
    UserProfileFactValue,
    UserProfileRecord,
    UserProfileSnapshot,
)
from .fact_reading import unreadable_profile_fact_refusal
from .profile_read_recorder import (
    active_profile_read_recorder,
    note_profile_projection_read,
    recorded_profile_view,
)

if TYPE_CHECKING:
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource

_WINDOWLESS_SENTINEL = date.min
"""Sort position for a fact carrying no ``valid_from``.

An absent window means "no stated start", which orders before every
stated one, so a windowed fact supersedes an unwindowed one at the same
path. Matches the sentinel the record resolvers already sort on.
"""


def _schema_for_record(
    record: UserProfileRecord | UserProfileSnapshot,
    schema: ProfileSchemaDefinition | None,
) -> ProfileSchemaDefinition:
    """Require the schema pinned by the enclosing authority operation."""
    if not isinstance(schema, ProfileSchemaDefinition):
        raise UserProfileValidationError(
            "profile projection requires the schema pinned to the authority operation",
        )
    return schema


def profile_schema_for_record(
    record: UserProfileRecord | UserProfileSnapshot,
    *,
    schema: ProfileSchemaDefinition | None = None,
) -> ProfileSchemaDefinition:
    """Return the schema explicitly supplied by the authority operation.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    return _schema_for_record(record, schema)


def _render_fact_value(value: object) -> str:
    """Render a profile-fact value as its canonical-token string.

    A :class:`UserProfileFact` value is a typed union (``str | bool |
    int | Decimal | date``). Downstream coercers — the wizard
    descriptor's ``project_answers`` in particular — accept only the
    lowercase canonical boolean tokens ``true`` / ``false``. Plain
    ``str(True)`` yields ``"True"``, which ``project_answers`` rejects
    as falsey, so a boolean fact must be lowercased here before the
    projection's flat-string contract is built.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _selector_index(schema: ProfileSchemaDefinition) -> dict[str, tuple[str, ...]]:
    """Map ``section.field`` paths to their declared ``model_selectors`` tuple."""
    index: dict[str, tuple[str, ...]] = {}
    for section in schema.sections:
        for field in section.fields:
            index[f"{section.key}.{field.key}"] = tuple(field.model_selectors)
    return index


def _selector_paths(schema: ProfileSchemaDefinition) -> dict[str, tuple[str, ...]]:
    """Map each declared ``model_selector`` alias to the stored paths it projects."""
    paths: dict[str, list[str]] = {}
    for path, selectors in _selector_index(schema).items():
        for selector in selectors:
            paths.setdefault(selector, []).append(path)
    return {selector: tuple(owners) for selector, owners in paths.items()}


def facts_to_values(
    facts: tuple[UserProfileFact, ...],
    *,
    schema: ProfileSchemaDefinition | None = None,
    as_of: date | None = None,
) -> dict[str, str]:
    """Project a tuple of profile facts into the flat ``selector -> str(value)`` map.

    The flat shape is the selector-keyed mapping consumed by
    :func:`taxpayer_profile_from_mapping` and similar coercers. Each
    schema field's ``model_selectors`` are honored: a fact at
    ``identity.tax_id`` whose schema declares
    ``model_selectors = ["tax.id"]`` is emitted under the key
    ``tax.id``. Facts whose path is not in the schema fall through
    untranslated. ``as_of`` keeps only the facts in force on that date, as
    :func:`_effective_facts_by_path` describes.
    """
    if schema is None:
        raise UserProfileValidationError("facts projection requires an explicit pinned profile schema")
    selector_index = _selector_index(schema)
    values: dict[str, str] = {}
    for fact in _effective_facts_by_path(facts, as_of=as_of).values():
        if fact.value is None:
            continue
        selectors = selector_index.get(fact.path, (fact.path,))
        rendered = _render_fact_value(fact.value)
        for selector in selectors or (fact.path,):
            values[selector] = rendered
    return values


def record_to_values(
    record: UserProfileRecord,
    *,
    schema: ProfileSchemaDefinition | None = None,
    as_of: date | None = None,
) -> dict[str, str]:
    """Project a live profile record into the selector-keyed flat values mapping.

    Args:
        record: The :class:`UserProfileRecord` to project.
        schema: Profile schema definition supplied by the authority operation.
        as_of: Optional date the projection is effective at; ``None`` keeps
            every fact regardless of its window.
    """
    resolved_schema = _schema_for_record(record, schema)
    return recorded_profile_view(
        facts_to_values(record.facts, schema=resolved_schema, as_of=as_of),
        key_paths=_selector_paths(resolved_schema),
    )


def _in_window_order(facts: Sequence[UserProfileFact]) -> tuple[UserProfileFact, ...]:
    """Order facts so the chronologically last effective window wins.

    The record model permits several live facts at one path with
    different effective-dating windows, and the schema declares
    ``effective_dated`` on most of its sections and fields, so which of
    them is effective is a real question rather than a hypothetical one.
    Both projections resolve it by taking the LAST fact per path, so
    ordering by window here is what makes that answer the in-force one.

    The rule is the one the record resolvers already use - sort on
    ``valid_from``, absent windows first, and let the last win.

    ``valid_to`` is deliberately NOT consulted, and the reason is that
    honouring it needs an ``as_of`` date the caller supplies, not the
    clock. Expiry is only meaningful relative to some instant, and the
    only instant available here is "now"; a projection that dropped
    expired facts against ``date.today()`` would return different values
    for the same record on different days. These projections feed filing
    inputs and completeness checks, where the effective instant is the
    PERIOD being filed rather than the day the command runs - so an
    implicit-today rule would resolve a 2024 filing against 2026's
    calendar, and would do it silently. Dropping a path also reads
    downstream as unset rather than expired, so a required field whose
    window closed would surface as missing rather than as ended.

    Honouring expiry therefore means an explicit ``as_of`` the caller
    supplies, deciding the instant its own read is effective at:
    :func:`_effective_facts_by_path` drops the facts not in force on it. A
    caller that supplies none still resolves supersession by the later
    ``valid_from`` at the same path, which this ordering already resolves,
    and a ``valid_to`` that nothing supersedes is reported to the operator by
    the profile validation surface rather than silently ignored.

    The sort is stable, so a record whose facts carry no window at all
    keeps its declaration order exactly. Nothing in production sets a
    window today, which is what makes this behaviour-neutral now and
    correct when something starts.

    Args:
        facts: The record's facts, in declaration order.

    Returns:
        The same facts, ordered so a later window resolves last.
    """
    return tuple(sorted(facts, key=lambda fact: fact.valid_from or _WINDOWLESS_SENTINEL))


in_window_order = _in_window_order


def _fact_in_force(fact: UserProfileFact, as_of: date) -> bool:
    """Whether ``fact``'s effective window contains ``as_of``; an absent bound is open.

    A path stated per ejercicio is the exception: its undated fact says which
    answer was given but not for which year, so it is in force on no date.
    """
    if fact.path in EJERCICIO_STATED_PROFILE_PATHS and fact.valid_from is None and fact.valid_to is None:
        return False
    return (fact.valid_from is None or fact.valid_from <= as_of) and (fact.valid_to is None or as_of <= fact.valid_to)


def facts_in_force_on(record: UserProfileRecord | UserProfileSnapshot, as_of: date) -> tuple[int, ...]:
    """The positions of ``record``'s facts in force on ``as_of``.

    An as-of projection reads only those facts, so two dates with equal
    positions project the same taxpayer.

    ``record`` is a :class:`~cadrumo.domain.user_profile.values.UserProfileRecord` or its snapshot.
    """
    return tuple(index for index, fact in enumerate(record.facts) if _fact_in_force(fact, as_of))


def _effective_facts_by_path(
    facts: Sequence[UserProfileFact],
    *,
    as_of: date | None = None,
) -> dict[str, UserProfileFact]:
    """Resolve the latest fact at each path without discarding explicit clears.

    With ``as_of``, only the facts whose window contains that date compete, so
    a fact that starts later or ended earlier does not resolve; without it,
    every fact competes and the latest ``valid_from`` wins. An undated fact at
    a path stated per ejercicio names no year, so it answers no date.
    """
    effective: dict[str, UserProfileFact] = {}
    for fact in _in_window_order(facts):
        if as_of is not None and not _fact_in_force(fact, as_of):
            continue
        effective[fact.path] = fact
    return effective


def record_to_path_values(
    record: UserProfileRecord | UserProfileSnapshot | None,
    *,
    as_of: date | None = None,
) -> dict[str, str]:
    """Project a :class:`UserProfileRecord` (or snapshot) into a schema-path-keyed string mapping.

    Unlike :func:`record_to_values` (which projects via the schema's
    ``model_selectors`` aliases), this keeps the canonical schema
    path as the key. The mapping is what the wizard catalogue,
    :func:`validate_profile_values`, and CLI status surfaces consume.
    ``as_of`` keeps only the facts in force on that date.
    """
    values = _path_values(record, as_of=as_of)
    return recorded_profile_view(values) if isinstance(record, UserProfileRecord) else values


def _path_values(
    record: UserProfileRecord | UserProfileSnapshot | None,
    *,
    as_of: date | None = None,
) -> dict[str, str]:
    if record is None:
        return {}
    return {
        path: _render_fact_value(fact.value)
        for path, fact in _effective_facts_by_path(record.facts, as_of=as_of).items()
        if fact.value is not None
    }


def fact_value(record: UserProfileRecord | UserProfileSnapshot | None, path: str) -> str | None:
    """Read one effective current fact through the canonical projection.

    Core types:
    :class:`~cadrumo.domain.user_profile.values.UserProfileRecord`.
    """
    return record_to_path_values(record).get(path)


class EffectiveFact(BaseModel):
    """The fact at one schema path whose effective window starts latest.

    ``value`` is the rendered canonical token, or ``None`` when the path was
    explicitly CLEARED. A cleared path is not the same as an unset one: it
    carries an operator decision — *I do not want this on my profile* — and a
    caller that cannot see the difference will treat the deletion as absence
    and quietly undo it.

    Several facts may be live at one path with different effective-dating
    windows, and this resolves them the way the record resolvers do: the
    latest ``valid_from`` wins, with an absent window ordering first. That
    is deliberately the same rule rather than a better one, so no two
    readers can disagree about which fact is effective.

    ``valid_to`` is not consulted, so a fact whose window has closed still
    resolves. That is the shared rule for a read without an ``as_of``, and
    :func:`_in_window_order` carries the reason: expiry needs an ``as_of`` the
    caller supplies, and resolving it against the clock would make one record
    project differently on different days.
    """

    model_config = STRICT_FROZEN_CONFIG

    value: str | None = None
    source: str


def record_to_effective_facts(
    record: UserProfileRecord | UserProfileSnapshot | None,
) -> dict[str, EffectiveFact]:
    """Project a :class:`UserProfileRecord` into the effective fact at each schema path.

    Unlike :func:`record_to_path_values`, which resolves the last fact whose
    value is not ``None`` (correct for callers that want an effective VALUE,
    since a cleared path has none), this resolves the last fact per path
    REGARDLESS of value, so an explicit clear stays visible as
    ``value=None``.

    Returning one record per path rather than parallel value and source
    mappings is deliberate: two mappings can disagree about which fact is
    effective, and a value adjudicated against a different fact's provenance
    is a subtler failure than the one such a split is usually introduced to
    fix. Here they cannot disagree, because there is only one answer.
    """
    if record is None:
        return {}
    effective: dict[str, EffectiveFact] = {}
    for fact in _effective_facts_by_path(record.facts).values():
        effective[fact.path] = EffectiveFact(
            value=None if fact.value is None else _render_fact_value(fact.value),
            source=fact.source,
        )
    return recorded_profile_view(effective) if isinstance(record, UserProfileRecord) else effective


def projection_for_taxpayer(
    facts: Mapping[str, object] | UserProfileRecord | UserProfileSnapshot,
    *,
    tax_id_default: str = "00000000T",
    iva_regime_default: IVARegime | None = None,
    schema: ProfileSchemaDefinition | None = None,
    as_of: date | None = None,
    withhold_unanswered_iva_block: bool = False,
    authority: GovernedFactSource,
) -> TaxpayerProfile:
    """Return the deadline-engine :class:`TaxpayerProfile` for the supplied profile facts.

    Args:
        facts: Either a :class:`UserProfileRecord`, an immutable
            :class:`UserProfileSnapshot`, or a pre-projected flat mapping.
        tax_id_default: Fallback NIF when the profile carries none.
        iva_regime_default: Fallback IVA regime when the profile carries none.
        schema: Profile schema definition supplied by the authority operation.
        as_of: Optional date the profile is projected as of, keeping only the
            facts whose effective window contains it. Only a record or a
            snapshot carries windows, so a pre-projected mapping refuses it.
        withhold_unanswered_iva_block: For a read model only: leave a claimed
            Modelo IVA block with unanswered required facts out of the
            projection and name those facts, instead of refusing.
        authority: Governed-fact authority used to compute the default IVA
            regime and to project the taxpayer facts.

    The single coercion path goes through :func:`taxpayer_profile_from_mapping`
    so canonical-token semantics stay in lockstep with the wizard descriptor.

    Raises:
        UserProfileValidationError: ``as_of`` was supplied with a
            pre-projected mapping, which no longer carries effective windows.
        ProfileFactUnreadableError: A stored fact cannot be read as the typed
            value it declares; the refusal names that field and offers opening it.
    """
    mapping: Mapping[str, object]
    if isinstance(facts, UserProfileRecord | UserProfileSnapshot):
        mapping = _merged_taxpayer_values(facts, schema=_schema_for_record(facts, schema), as_of=as_of)
    elif as_of is not None:
        raise UserProfileValidationError("an as-of taxpayer projection requires the profile record or snapshot")
    else:
        mapping = {key: str(value) for key, value in facts.items() if value is not None}
    try:
        resolved_iva_default = (
            iva_regime_default if iva_regime_default is not None else default_iva_regime(authority=authority)
        )
        taxpayer = taxpayer_profile_from_mapping(
            mapping,
            tax_id_default=tax_id_default,
            iva_regime_default=resolved_iva_default,
            withhold_unanswered_iva_block=withhold_unanswered_iva_block,
            authority=authority,
        )
    except ProfileFactUnreadableError as error:
        raise unreadable_profile_fact_refusal(error) from None
    if isinstance(facts, UserProfileRecord) and active_profile_read_recorder() is not None:
        # The projection reads every answer, so it is noted by what it produced:
        # only an edit that changes the taxpayer it projects is a change.
        note_profile_projection_read(
            taxpayer_projection_read_selector(
                as_of=as_of,
                tax_id_default=tax_id_default,
                iva_regime_default=iva_regime_default,
                withhold_unanswered_iva_block=withhold_unanswered_iva_block,
            ),
            taxpayer_projection_fingerprint(taxpayer),
        )
    return taxpayer


_TAXPAYER_PROJECTION: Final[str] = "taxpayer"


def taxpayer_projection_read_selector(
    *,
    as_of: date | None,
    tax_id_default: str,
    iva_regime_default: IVARegime | None,
    withhold_unanswered_iva_block: bool = False,
) -> str:
    """Name one taxpayer projection by every argument its result depends on besides the record."""
    named: dict[str, object] = {
        "projection": _TAXPAYER_PROJECTION,
        "as_of": None if as_of is None else as_of.isoformat(),
        "tax_id_default": tax_id_default,
        "iva_regime_default": None if iva_regime_default is None else str(iva_regime_default),
    }
    # Only a withholding projection names the mode, so every refusing projection
    # keeps the selector it was recorded under before the mode existed.
    if withhold_unanswered_iva_block:
        named["withhold_unanswered_iva_block"] = True
    return json.dumps(named, sort_keys=True)


def _is_set(value: object) -> TypeGuard[AbstractSet[object]]:
    return isinstance(value, set | frozenset)


def _is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, list | tuple)


def _is_json_object(value: object) -> TypeGuard[dict[str, object]]:
    # A JSON object's keys are always strings.
    return isinstance(value, dict)


def _stable(value: object) -> object:
    if _is_set(value):
        return sorted((_stable(member) for member in value), key=lambda member: json.dumps(member, sort_keys=True))
    if _is_mapping(value):
        return {str(key): _stable(member) for key, member in value.items()}
    if _is_sequence(value):
        return [_stable(member) for member in value]
    if value is None or isinstance(value, bool | int | str):
        return value
    return str(getattr(value, "value", value))


def taxpayer_projection_fingerprint(taxpayer: TaxpayerProfile) -> SnapshotId:
    """Digest a projected taxpayer, its sets in a stable order.

    Parameter types: ``taxpayer`` (:class:`~cadrumo.domain.deadlines.models.TaxpayerProfile`).
    """
    return content_hash_hex(_stable(taxpayer.model_dump(mode="python")))


def taxpayer_projection_read_fingerprint(
    record: UserProfileRecord, selector: str, *, schema: ProfileSchemaDefinition, authority: GovernedFactSource
) -> SnapshotId | None:
    """Project the taxpayer ``selector`` names from ``record`` again, or ``None`` for another projection.

    Parameter types: ``record`` (:class:`~cadrumo.domain.user_profile.values.UserProfileRecord`).
    """
    loaded: object = json.loads(selector)
    if not _is_json_object(loaded):
        return None
    named = loaded
    if named.get("projection") != _TAXPAYER_PROJECTION:
        return None
    as_of = named.get("as_of")
    iva_regime_default = named.get("iva_regime_default")
    return taxpayer_projection_fingerprint(
        projection_for_taxpayer(
            record,
            tax_id_default=str(named["tax_id_default"]),
            iva_regime_default=None if iva_regime_default is None else IVARegime(str(iva_regime_default)),
            schema=schema,
            as_of=None if as_of is None else date.fromisoformat(str(as_of)),
            withhold_unanswered_iva_block=named.get("withhold_unanswered_iva_block") is True,
            authority=authority,
        )
    )


def _merged_taxpayer_values(
    record: UserProfileRecord | UserProfileSnapshot,
    *,
    schema: ProfileSchemaDefinition | None = None,
    as_of: date | None = None,
) -> dict[str, str]:
    """Merge the path-keyed and selector-keyed projections for the taxpayer coercion.

    :func:`~cadrumo.domain.deadlines.profiles.taxpayer_profile_from_mapping` reads
    most fields at their canonical schema path (which is also the key space
    the wizard's ``project_answers`` resolves questions against), but a
    field family is read at its declared ``model_selectors`` alias instead
    (``address.cadastral_reference``, ``address.postcode``, …).
    Feeding only one key space silently blanks the other family, so the
    taxpayer projection carries both: the path projection first, with
    selector aliases layered alongside. The two key spaces are disjoint for
    aliased fields and identical for unaliased ones, so no key ever
    resolves to conflicting values.
    """
    mapping = _path_values(record, as_of=as_of)
    resolved_schema = _schema_for_record(record, schema)
    selector_values = facts_to_values(record.facts, schema=resolved_schema, as_of=as_of)
    for key, value in selector_values.items():
        mapping.setdefault(key, value)
    return mapping


def profile_path_values_for_bucket(bucket_id: str, *, operation: PinnedAuthorityOperation) -> dict[str, str] | None:
    """Wizard-free canonical projection of a bucket's profile, or ``None`` when absent.

    Reads the operator profile through :func:`record_to_path_values` WITHOUT
    building the full taxpayer profile, which requires the wizard setup-flow
    catalogue. That decouples callers from the catalogue so the projection
    resolves identically in a non-CLI calculation context, where the catalogue
    may be unregistered, instead of silently failing closed.

    Returns ``None`` only when there is genuinely no profile for the bucket.

    It lives here, beside the projection it delegates to, because two callers
    each carried a copy that described itself as reading through "the SINGLE
    projection" while being one of two.
    """
    from ...domain.user_profile.errors import ProfileNotFoundError
    from .profile_record_repository import ProfileRecordRepository

    try:
        record = ProfileRecordRepository.for_current_session(
            bucket_id,
            profile_decode_context=operation.profile_decode_context(),
        ).load(bucket_id)
    except ProfileNotFoundError:
        return None
    return record_to_path_values(record)


#: The schema path of the taxpayer's REDEME (Registro de devolución mensual)
#: answer. Named once: every reader of the IVA refund election resolves the same
#: path, so the form, the list and the export cannot read different facts.
REDEME_ENROLMENT_FACT_PATH: Final[str] = "iva.redeme_enrolled"

_BOOLEAN_FACT_TOKENS: Final[Mapping[str, bool]] = MappingProxyType({"true": True, "false": False})


def declared_redeme_enrolment(path_values: Mapping[str, str] | None) -> bool | None:
    """Read the taxpayer's REDEME answer from projected path values, or ``None`` while unstated.

    ``None`` covers an absent profile, an absent answer and a stored token that
    is neither canonical boolean: none of those is a stated "no", and reading
    one as a no would rule the taxpayer out of a refund they are entitled to
    (LIVA art. 115.Dos) without their ever having been asked.
    """
    if path_values is None:
        return None
    return _BOOLEAN_FACT_TOKENS.get(path_values.get(REDEME_ENROLMENT_FACT_PATH, ""))


__all__ = [
    "REDEME_ENROLMENT_FACT_PATH",
    "declared_redeme_enrolment",
    "fact_value",
    "facts_to_values",
    "profile_fact_index",
    "profile_path_values_for_bucket",
    "profile_schema_for_record",
    "projection_for_taxpayer",
    "record_to_path_values",
    "record_to_values",
    "taxpayer_projection_fingerprint",
    "taxpayer_projection_read_fingerprint",
    "taxpayer_projection_read_selector",
]


def _is_user_profile_record(record: object) -> TypeGuard[UserProfileRecord]:
    """Prove that an optional caller override is the canonical live record."""
    return isinstance(record, UserProfileRecord)


def profile_fact_index(record: object, schema: ProfileSchemaDefinition) -> dict[str, UserProfileFactValue]:
    """Build a selector -> typed-value index covering both selector forms.

    A profile binding's selector resolves either as the canonical
    ``section.field`` fact path (``profile_key`` form) or as a schema
    ``model_selector`` alias (``profile_model`` + ``field`` form). The
    index exposes each non-null fact under its canonical path AND under
    every ``model_selector`` the schema declares for it, so both
    selector forms find the value.

    Values are preserved as their original :data:`UserProfileFactValue` type
    (``bool``, ``Decimal``, ``date``, ``str``, …) so that downstream
    channel routing can branch on the concrete Python type rather than
    re-parsing a ``str(value)`` rendering.
    """
    selector_index: dict[str, tuple[str, ...]] = {}
    for section in schema.sections:
        for field in section.fields:
            selector_index[f"{section.key}.{field.key}"] = tuple(field.model_selectors)

    if not _is_user_profile_record(record):
        return {}

    index: dict[str, UserProfileFactValue] = {}
    for fact in _effective_facts_by_path(record.facts).values():
        if fact.value is None:
            continue
        index[fact.path] = fact.value
        for selector in selector_index.get(fact.path, ()):
            index[selector] = fact.value
    return recorded_profile_view(index, key_paths=_selector_paths(schema))
