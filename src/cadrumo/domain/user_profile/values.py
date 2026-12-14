"""Strict Pydantic value records for centralized user profiles.

The portable-export bundle (:class:`UserProfilePortableExport`) lives in
the sibling :mod:`.portable_export` module so its heavy domain-type
imports do not enter ``sys.modules`` at user-profile package init.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final, Self, TypeIs
from uuid import uuid4

from pydantic import BaseModel, Field, StringConstraints, ValidationInfo, field_validator, model_validator

from ...core.decimal.grammar import try_parse_canonical_decimal
from ...core.errors.hierarchy import pydantic_validation_boundary
from ...core.external_constants import PROVENANCE_SOURCE_MANUAL_CLI
from ...core.hashing import content_hash_hex
from ...core.identity.digest import ContentDigest, ContentDigestOrAbsent
from ...core.identity.profile import ProfileId
from ...core.models import STRICT_FROZEN_CONFIG
from ...core.parsing.dates import parse_iso8601_date
from ...core.parsing.utils import parse_bool
from ...core.time.clock import now
from ...core.time.utc import UtcInstant
from ..calculations.registry.governed_fact_boundary import (
    load_governed_model,
    load_governed_model_json,
    require_explicit_authority,
    validate_governed_model,
)
from ..calculations.registry.governed_fact_scope import GovernedFactSource
from .errors import UserProfileValidationError
from .schema import ProfileSchemaDefinition

if TYPE_CHECKING:
    from ..calculations.registry.authority_artifact import ProfileCreateContext, ProfileDecodeContext

_SnapshotId = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z_0-9.:-]*$"),
]
#: The longest fact path a profile record holds, in characters (every one ASCII).
PROFILE_FACT_PATH_MAX_LENGTH: Final = 256
_FieldPath = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=PROFILE_FACT_PATH_MAX_LENGTH,
        pattern=r"^[a-z][a-z0-9_]*(?:\.(?:[0-9]+|[a-z][a-z0-9_]*))+$",
    ),
]
_Source = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def declared_provenance_sources(schema: ProfileSchemaDefinition) -> frozenset[str]:
    """Return the provenance tokens declared by *schema*.

    The schema is an explicit input now.  This helper deliberately performs
    no authority or filesystem lookup; callers that need a profile schema
    must obtain it from their pinned authority generation first.
    """
    return frozenset(schema.field("provenance.source").enum_values)


if TYPE_CHECKING:
    type ProfileContext = ProfileCreateContext | ProfileDecodeContext
else:
    ProfileContext = object


PROFILE_CONTEXT_KEY: Final[str] = "profile_context"
"""Canonical Pydantic ``extra_context`` key carrying :class:`ProfileCreateContext` or :class:`ProfileDecodeContext`."""


def authority_context_types() -> tuple[type[ProfileCreateContext], type[ProfileDecodeContext]]:
    """Resolve the frozen authority context classes after package import."""
    from ..calculations.registry.authority_artifact import ProfileCreateContext, ProfileDecodeContext

    return ProfileCreateContext, ProfileDecodeContext


def profile_context_extra(context: ProfileContext) -> dict[str, object]:
    """Build an ``extra_context`` mapping carrying ``context`` for ``governed_fact_boundary`` codecs."""
    return {PROFILE_CONTEXT_KEY: context_for_schema(context)}


def _is_object_mapping(candidate: object) -> TypeIs[Mapping[object, object]]:
    return isinstance(candidate, Mapping)


def _extract_profile_context(raw: object) -> ProfileContext | None:
    context_types = authority_context_types()
    if isinstance(raw, context_types):
        return raw
    if _is_object_mapping(raw):
        candidate = raw.get(PROFILE_CONTEXT_KEY)
        if isinstance(candidate, context_types):
            return candidate
    return None


def _schema_from_context(info: ValidationInfo, *, surface: str) -> ProfileSchemaDefinition:
    """Extract a pinned profile schema from pydantic validation context.

    Pydantic's direct constructor API cannot carry a context.  Domain value
    records therefore use the explicit factory functions below for authority-
    bound creation and decoding.  Fact-level construction remains useful for
    building a pending edit; the record factory supplies the context when it
    validates the complete payload.
    """
    extracted = _extract_profile_context(info.context)
    if extracted is not None:
        return extracted.schema
    raise UserProfileValidationError(f"{surface}: validation requires an explicit pinned profile context")


def context_for_schema(context: object) -> ProfileContext:
    """Validate the small context contract before entering pydantic."""
    extracted = _extract_profile_context(context)
    if extracted is None:
        raise TypeError("profile operations require ProfileCreateContext or ProfileDecodeContext")
    schema = extracted.schema
    if not isinstance(schema, ProfileSchemaDefinition):
        raise TypeError("profile context schema must be a ProfileSchemaDefinition")
    return extracted


def section_field_key(path: str) -> str:
    """Reduce a fact path to the ``section.field`` form the schema declares.

    A repeatable section addresses its rows by index
    (``activities.0.iae_epigraph``), and the schema declares the field
    once rather than per row, so the index is dropped before the
    declared set is consulted.
    """
    head, _, tail = path.partition(".")
    if not tail:
        return path
    if "." in tail and tail.split(".", 1)[0].isdigit():
        tail = tail.split(".", 1)[1]
    return f"{head}.{tail.split('.', 1)[0]}"


type UserProfileFactValue = str | bool | int | Decimal | date | None

# A JSON-encoded canonical Decimal never carries an insignificant leading
# zero: ``Decimal`` normalises ``08001`` to ``8001`` and ``model_dump(mode=
# "json")`` emits that normalised form. A multi-digit string whose integer
# part starts with ``0`` (``08001``) is therefore never a round-tripped
# Decimal -- it is a zero-significant identifier such as a Spanish 5-digit
# postcode, and must stay a ``str``.
#
# This guard is NOT redundant with the canonical grammar and must not be
# removed as though it were: the grammar accepts ``08001`` and returns
# ``Decimal("8001")``, silently discarding the leading zero that carries the
# meaning. The two rules answer different questions -- this one whether the
# string is a serialised Decimal at all, the grammar whether it is an
# unambiguous one -- and both have to hold.
_DECIMAL_STRING_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")
_DATE_STRING_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _coerce_profile_fact_date(value: str) -> date | str:
    """Restore an ISO date string when it names a real calendar date."""
    if not _DATE_STRING_RE.fullmatch(value):
        return value
    try:
        return parse_iso8601_date(value) or value
    except ValueError:
        return value


def _coerce_profile_fact_bool(value: str) -> bool | None:
    """Restore only the two boolean tokens emitted by JSON model dumps."""
    if value not in ("true", "false"):
        return None
    parsed = parse_bool(value)
    return parsed if isinstance(parsed, bool) else None


def _coerce_profile_fact_decimal(value: str) -> Decimal | None:
    """Restore a canonical Decimal string without consuming identifiers."""
    if not _DECIMAL_STRING_RE.fullmatch(value):
        return None
    return try_parse_canonical_decimal(value)


def restore_profile_fact_value(value: object) -> object:
    """Restore Decimal / date types lost when ``UserProfileFactValue`` was JSON-encoded.

    JSON has no Decimal or date primitive, so ``model_dump_json`` emits both
    as strings. On re-parse the union ``str | bool | int | Decimal | date``
    would otherwise resolve to ``str`` first under pydantic's smart-union
    matcher, silently dropping numeric / temporal semantics on persisted
    facts (e.g. ``taxpayer_type.incn_prior_12_months`` or
    ``irpf.pagadores_secondary_income``). This validator inspects strings
    against the canonical Decimal and ISO date shapes and promotes them
    back to the original Python type before the union resolves.
    """
    if not isinstance(value, str):
        return value
    date_candidate = _coerce_profile_fact_date(value)
    if isinstance(date_candidate, date):
        return date_candidate
    # JSON has no boolean primitive distinct from integer — pydantic encodes
    # ``True``/``False`` as the canonical lowercase tokens ``"true"``/``"false"``
    # when ``model_dump(mode="json")`` serialises a ``bool``-typed fact. Promote
    # these tokens back to ``bool`` before the decimal check so the union
    # resolves to ``bool`` (not ``str`` or ``Decimal``) on re-parse.
    # Only promote the two JSON-serialized boolean tokens produced by
    # model_dump(mode="json"). Broader token sets (e.g. "0"/"1") must
    # not be promoted to bool here because "0" is also a valid Decimal fact.
    bool_candidate = _coerce_profile_fact_bool(value)
    if bool_candidate is not None:
        return bool_candidate
    # Routed through the canonical strict grammar rather than a bare
    # ``Decimal()``. The local regex admitted the Spanish thousands shape, so
    # an operator's ``8.000`` was promoted to eight euros -- silently, three
    # orders of magnitude low, and past the numeric-field authority, which runs
    # AFTER this coercion and by then sees a legal Decimal in range. The string
    # is the only place that ambiguity is still visible, and this is the last
    # point that holds it.
    #
    # A non-conforming string is left AS a string rather than coerced. That is
    # the loud direction: the write door's numeric check then refuses it as not
    # a number, so the operator is told, instead of a wrong figure being stored
    # as a right-looking one.
    decimal_candidate = _coerce_profile_fact_decimal(value)
    if decimal_candidate is not None:
        return decimal_candidate
    return value


PayloadSchemaVersion = Annotated[int, Field(ge=1)]
"""Which version of a persisted payload schema a record was written against."""


class ProfileSetupState(StrEnum):
    """The only current fact-record readiness state."""

    INCOMPLETE = "incomplete"
    COMPLETE = "complete"


def new_profile_id() -> str:
    """Mint a fresh immutable profile identity.

    A profile's identity is a generated UUIDv4 in the canonical
    hyphenated 36-character form. It is created once at profile
    creation and never changes — the bucket directory, keystore
    directory, secure-object key, and active-profile pointer all key
    on it. The operator-chosen display name is a fully decoupled
    mutable label with no role in any key or path.
    """
    return str(uuid4())


class ProfileFactEffectiveWindow(BaseModel):
    """An inclusive, bounded interval for an operator's profile fact edit."""

    model_config = STRICT_FROZEN_CONFIG

    valid_from: date
    valid_to: date

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_window(self) -> ProfileFactEffectiveWindow:
        if self.valid_from > self.valid_to:
            raise UserProfileValidationError("valid_from is after valid_to")
        return self


class UserProfileFact(BaseModel):
    """One effective-dated user-profile fact."""

    model_config = STRICT_FROZEN_CONFIG

    path: _FieldPath
    value: UserProfileFactValue
    source: _Source = PROVENANCE_SOURCE_MANUAL_CLI
    valid_from: date | None = None
    valid_to: date | None = None

    @field_validator("value", mode="before")
    @classmethod
    @pydantic_validation_boundary
    def _restore_typed_value(cls, value: object) -> object:
        return restore_profile_fact_value(value)

    @field_validator("source")
    @classmethod
    @pydantic_validation_boundary
    def _validate_declared_source(cls, value: str) -> str:
        """Keep standalone fact construction free of authority I/O.

        Schema membership is checked by :func:`validate_profile_fact` while
        validating a complete record against its pinned schema.
        """
        return value

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_window(self) -> UserProfileFact:
        if self.valid_from is not None and self.valid_to is not None and self.valid_from > self.valid_to:
            raise UserProfileValidationError(f"{self.path}: valid_from is after valid_to")
        return self


def validate_profile_schema_identity(
    schema_id: str,
    schema_version: int,
    *,
    schema: ProfileSchemaDefinition,
    surface: str,
) -> None:
    """Refuse payload schema metadata that is not exactly the current schema.

    ``schema_id`` and ``schema_version`` name the authority a persisted
    payload claims to have been written under, and both were free: any
    non-empty id and any integer at or above one validated, were hashed into
    the canonical snapshot digest, and were read back later as if current. An
    unknown authority is not a value with a typo in it -- it is a record
    asserting a contract nothing in this codebase defines.

    Both halves are pinned to exactly what the supplied schema declares, so the
    two failure directions refuse alike. A FUTURE version was written by
    something newer than this code, so reading it as current understates what
    the payload means. A PRE-CURRENT version was written under a contract this
    code no longer implements, and accepting it silently is read-tolerance for
    a shape nothing here is entitled to interpret -- the more dangerous of the
    two, because it produces a plausible profile rather than an error. Neither
    is repaired on the read path: the refusal names the claimed version and the
    canonical one so the payload can be rewritten under the current schema.
    """
    if schema_id != schema.id:
        raise UserProfileValidationError(
            f"{surface}: schema_id {schema_id!r} is not the canonical profile schema {schema.id!r}",
        )
    if schema_version != schema.version:
        raise UserProfileValidationError(
            f"{surface}: schema_version {schema_version} is not the canonical profile schema version {schema.version}",
        )


def compose_legal_full_name(*, surnames: str, name: str) -> str:
    """Compose a Spanish legal full name from its ordered parts.

    AEAT writes an individual's name surnames-first, and a missing part must not
    leave a doubled separator behind. This is the single home of that join, so the
    write door judging a name and the export path carrying it read the same text.
    """
    return " ".join(part for part in (surnames.strip(), name.strip()) if part)


def validate_profile_fact(fact: UserProfileFact, *, schema: ProfileSchemaDefinition) -> None:
    """Validate schema-dependent provenance for one already-typed fact."""
    declared = declared_provenance_sources(schema)
    if fact.source not in declared:
        raise UserProfileValidationError(
            f"provenance source {fact.source!r} is not declared by the profile schema; "
            f"declared sources are {', '.join(sorted(declared))}",
        )


class UserProfileRecord(BaseModel):
    """The current typed fact record, without label or removal projections."""

    model_config = STRICT_FROZEN_CONFIG

    schema_id: str
    schema_version: PayloadSchemaVersion
    profile_id: ProfileId
    facts: tuple[UserProfileFact, ...] = Field(default=())
    setup_state: ProfileSetupState
    record_revision: int = Field(default=1, ge=1)
    previous_record_digest: ContentDigest | None = None
    content_digest: ContentDigestOrAbsent = ""
    created_at: UtcInstant = Field(default_factory=now)
    updated_at: UtcInstant = Field(default_factory=now)

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_payload_schema(self, info: ValidationInfo) -> UserProfileRecord:
        schema = _schema_from_context(info, surface="user profile record")
        validate_profile_schema_identity(
            self.schema_id,
            self.schema_version,
            schema=schema,
            surface="user profile record",
        )
        for fact in self.facts:
            validate_profile_fact(fact, schema=schema)
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_current_record(self) -> UserProfileRecord:
        if self.created_at > self.updated_at:
            raise UserProfileValidationError("created_at must be before or equal to updated_at")
        if self.record_revision == 1 and self.previous_record_digest is not None:
            raise UserProfileValidationError("first record revision must not carry a previous record digest")
        if self.record_revision > 1 and self.previous_record_digest is None:
            raise UserProfileValidationError("later record revision must carry the previous record digest")
        computed = content_hash_hex(self.model_dump(mode="json", exclude={"content_digest"}))
        if not self.content_digest:
            object.__setattr__(self, "content_digest", computed)
        elif self.content_digest != computed:
            raise UserProfileValidationError("profile record content digest does not match its canonical content")
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Confirm an explicit ``authority`` is held at the governed-model boundary."""
        require_explicit_authority(authority, subject="UserProfileRecord.validate_governed_facts")
        return self


class UserProfileSnapshot(BaseModel):
    """Immutable filing/export profile snapshot."""

    model_config = STRICT_FROZEN_CONFIG

    snapshot_id: _SnapshotId
    profile_id: ProfileId
    schema_id: str
    schema_version: PayloadSchemaVersion
    created_at: UtcInstant = Field(default_factory=now)
    facts: tuple[UserProfileFact, ...]
    canonical_hash: ContentDigest

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _validate_payload_schema(self, info: ValidationInfo) -> UserProfileSnapshot:
        schema = _schema_from_context(info, surface="user profile snapshot")
        validate_profile_schema_identity(
            self.schema_id,
            self.schema_version,
            schema=schema,
            surface="user profile snapshot",
        )
        for fact in self.facts:
            validate_profile_fact(fact, schema=schema)
        return self

    @model_validator(mode="after")
    @pydantic_validation_boundary
    def _canonical_hash_matches_facts(self) -> UserProfileSnapshot:
        """Re-derive ``canonical_hash`` from the facts and reject drift.

        Without this validator the snapshot's canonical_hash field is
        only supplied at construction time; a
        persisted snapshot whose facts are mutated post-save (or whose
        canonical_hash drifts post-save) would load silently with a
        stale digest. Re-deriving on every construction (including
        ``model_validate_json``) anchors the content-addressing
        guarantee at the boundary: the persisted hash MUST match the
        persisted facts.
        """
        derived = derive_canonical_hash(
            schema_id=self.schema_id,
            schema_version=self.schema_version,
            profile_id=self.profile_id,
            facts=self.facts,
        )
        if derived != self.canonical_hash:
            raise UserProfileValidationError(
                f"canonical_hash {self.canonical_hash!r} does not match "
                f"the derived hash {derived!r} for profile "
                f"{self.profile_id!r}; facts or hash drifted post-save",
            )
        return self

    def validate_governed_facts(self, authority: GovernedFactSource) -> Self:
        """Confirm an explicit ``authority`` is held at the governed-model boundary."""
        require_explicit_authority(authority, subject="UserProfileSnapshot.validate_governed_facts")
        return self


def derive_canonical_hash(
    *,
    schema_id: str,
    schema_version: int,
    profile_id: str,
    facts: tuple[UserProfileFact, ...],
) -> str:
    """Compute the canonical-hash digest for a snapshot.

    The post-construction validator verifies the persisted hash against the
    persisted facts on load. This function defines their canonical payload.

    The serialisation itself is :func:`~cadrumo.core.hashing.content_hash_hex`,
    the project's one content-addressing primitive. A module-local
    ``_canonical_payload`` previously restated it and **disagreed with it**: it
    passed ``ensure_ascii=False`` where
    :func:`~cadrumo.core.hashing.canonical_json_bytes` does not, so a fact
    carrying any non-ASCII character — an accented Spanish name, which is the
    common case here rather than an edge case — serialised to different bytes
    and hashed to a different digest than every other content-addressed id in
    the tree. Two "canonical" forms that disagree are worse than one duplicated
    helper, so the local one is gone.
    """
    return content_hash_hex(
        {
            "schema_id": schema_id,
            "schema_version": schema_version,
            "profile_id": profile_id,
            "facts": [fact.model_dump(mode="json") for fact in facts],
        },
    )


def typed_profile_facts(
    facts: Iterable[object],
    *,
    schema: ProfileSchemaDefinition,
) -> tuple[UserProfileFact, ...]:
    """Materialise and schema-check facts for an authority-bound operation."""
    typed: list[UserProfileFact] = []
    for raw in facts:
        fact = raw if isinstance(raw, UserProfileFact) else UserProfileFact.model_validate(raw)
        validate_profile_fact(fact, schema=schema)
        typed.append(fact)
    return tuple(typed)


def create_user_profile_record(
    *,
    context: ProfileCreateContext,
    profile_id: str,
    facts: tuple[UserProfileFact, ...] | list[UserProfileFact] | tuple[object, ...] = (),
    setup_state: ProfileSetupState,
    record_revision: int = 1,
    previous_record_digest: ContentDigest | None = None,
    content_digest: ContentDigestOrAbsent = "",
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    authority: GovernedFactSource | None = None,
) -> UserProfileRecord:
    """Create a profile record under one pinned compiled schema.

    This is the only production creation door.  It stamps the schema
    identity supplied by the authority and validates every fact against that
    same immutable declaration.  It never consults the bundled TOML loader.
    """
    checked = context_for_schema(context)
    create_context_type, _ = authority_context_types()
    if not isinstance(checked, create_context_type):
        raise TypeError("creating a profile record requires ProfileCreateContext")
    schema = checked.schema
    typed_facts = typed_profile_facts(tuple(facts), schema=schema)
    instant_created = created_at or now()
    instant_updated = updated_at or instant_created
    payload: dict[str, object] = {
        "schema_id": schema.id,
        "schema_version": schema.version,
        "profile_id": profile_id,
        "facts": typed_facts,
        "setup_state": setup_state,
        "record_revision": record_revision,
        "previous_record_digest": previous_record_digest,
        "content_digest": content_digest,
        "created_at": instant_created,
        "updated_at": instant_updated,
    }
    if authority is not None:
        return load_governed_model(
            UserProfileRecord,
            payload,
            authority=authority,
            extra_context=profile_context_extra(checked),
        )
    return UserProfileRecord.model_validate(payload, context=checked)


def decode_user_profile_record(
    payload: bytes | str | Mapping[str, object],
    *,
    context: ProfileDecodeContext,
    authority: GovernedFactSource | None = None,
) -> UserProfileRecord:
    """Decode a secure profile record against the operation-pinned schema."""
    checked = context_for_schema(context)
    _, decode_context_type = authority_context_types()
    if not isinstance(checked, decode_context_type):
        raise TypeError("decoding a profile record requires ProfileDecodeContext")
    if authority is not None:
        extra = profile_context_extra(checked)
        if isinstance(payload, Mapping):
            return load_governed_model(UserProfileRecord, payload, authority=authority, extra_context=extra)
        return load_governed_model_json(UserProfileRecord, payload, authority=authority, extra_context=extra)
    if isinstance(payload, Mapping):
        record = UserProfileRecord.model_validate(payload, context=checked)
    else:
        record = UserProfileRecord.model_validate_json(payload, context=checked)
    return record


def validate_user_profile_record(
    record: UserProfileRecord,
    *,
    authority: GovernedFactSource,
) -> UserProfileRecord:
    """Validate ``record`` against an explicit ``authority``."""
    return validate_governed_model(record, authority=authority)


def decode_user_profile_snapshot(
    payload: bytes | str | Mapping[str, object],
    *,
    context: ProfileDecodeContext,
    authority: GovernedFactSource | None = None,
) -> UserProfileSnapshot:
    """Decode an immutable profile snapshot against the operation-pinned schema."""
    checked = context_for_schema(context)
    _, decode_context_type = authority_context_types()
    if not isinstance(checked, decode_context_type):
        raise TypeError("decoding a profile snapshot requires ProfileDecodeContext")
    if authority is not None:
        extra = profile_context_extra(checked)
        if isinstance(payload, Mapping):
            return load_governed_model(UserProfileSnapshot, payload, authority=authority, extra_context=extra)
        return load_governed_model_json(UserProfileSnapshot, payload, authority=authority, extra_context=extra)
    if isinstance(payload, Mapping):
        return UserProfileSnapshot.model_validate(payload, context=checked)
    return UserProfileSnapshot.model_validate_json(payload, context=checked)


def validate_user_profile_snapshot(
    snapshot: UserProfileSnapshot,
    *,
    authority: GovernedFactSource,
) -> UserProfileSnapshot:
    """Validate ``snapshot`` against an explicit ``authority``."""
    return validate_governed_model(snapshot, authority=authority)


__all__ = [
    "PROFILE_CONTEXT_KEY",
    "PROFILE_FACT_PATH_MAX_LENGTH",
    "PayloadSchemaVersion",
    "ProfileContext",
    "ProfileSetupState",
    "UserProfileFact",
    "UserProfileFactValue",
    "UserProfileRecord",
    "UserProfileSnapshot",
    "compose_legal_full_name",
    "create_user_profile_record",
    "declared_provenance_sources",
    "decode_user_profile_record",
    "decode_user_profile_snapshot",
    "new_profile_id",
    "profile_context_extra",
    "restore_profile_fact_value",
    "section_field_key",
    "validate_profile_fact",
    "validate_profile_schema_identity",
    "validate_user_profile_record",
    "validate_user_profile_snapshot",
]
