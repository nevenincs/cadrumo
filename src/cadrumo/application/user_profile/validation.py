"""Schema-driven validation service for user-profile lifecycle commands.

:class:`ProfileValidationService` validates a :class:`UserProfileRecord`
against an operation-pinned schema definition and returns structured
:class:`ProfileValidationIssue` entries for every constraint violation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Final

from ...core.errors.severity import BaseSeverity
from ...domain.user_profile.errors import ProfileSchemaValidationError, UserProfileError, UserProfileValidationError
from ...domain.user_profile.plantilla_media import PlantillaMediaRefusalKind, plantilla_media_refusals
from ...domain.user_profile.schema import (
    ProfileFieldDefinition,
    ProfileSchemaDefinition,
    ProfileSectionDefinition,
    ProfileValueRefusal,
    ProfileValueRefusalKind,
    derived_selector_for_path,
    profile_text_limit,
    profile_value_refusal,
    text_control_character_refusal,
    text_length_refusal,
    text_lone_surrogate_refusal,
    value_format_refusal,
)
from ...domain.user_profile.values import (
    UserProfileFact,
    UserProfileRecord,
    compose_legal_full_name,
    section_field_key,
    validate_profile_fact,
)
from .commands import (
    ProfileValidationIssue,
    ProfileValidationReport,
)
from .completeness import (
    atribucion_socio_forbidden_country_paths,
    atribucion_socio_missing_country_paths,
    profile_completeness_gaps,
)
from .identity_document import PROFILE_TAX_ID_PATH, field_concerns_document, profile_identity_document
from .projections import in_window_order

if TYPE_CHECKING:
    from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource

REQUIRED_FIELD_MISSING_CODE: Final[str] = "required_field_missing"
"""Issue code for a schema-required field absent from the fact set."""

CONDITIONAL_REQUIRED_FIELD_MISSING_CODE: Final[str] = "conditional_required_field_missing"
"""Issue code for a field required only under some other fact's value."""

CONDITIONALLY_FORBIDDEN_FIELD_CODE: Final[str] = "conditionally_forbidden_field"
"""Issue code for a field carrying a value some other fact's value prohibits.

The mirror of the code above, and deliberately NOT a completeness code. A
missing conditional field is an unfinished profile and may be deferred to the
ACTIVE promotion; a field the record layout forbids is a value that must never
reach an export, so it refuses at registration like any other malformed value.

The distinction is the whole reason this is its own code. Reporting a
prohibited value as a missing one would send the operator to supply MORE of
exactly the thing the form does not allow.
"""

NUMERIC_VALUE_ISSUE_CODE: Final[str] = "numeric_field_invalid"
"""Issue code for a numeric field carrying a non-number or an out-of-range value.

Deliberately NOT a completeness code: a malformed or out-of-range value is a
bad answer rather than a missing one, so it refuses even while a profile is
still ``SETUP_INCOMPLETE``, exactly as a bad date or an unknown enum token
already does. Deferring it would let a wrong number sit in a profile until
the ACTIVE promotion and then refuse the promotion instead of the write that
caused it.
"""

BOOLEAN_VALUE_ISSUE_CODE: Final[str] = "boolean_field_invalid"
"""Issue code for a boolean field carrying something that is not a yes/no answer.

Not a completeness code, for the same reason as its numeric sibling: an
unreadable answer is a bad one rather than a missing one. A blank is refused
here rather than deferred, because a boolean field's readers resolve an
unreadable value to ``False`` -- so a value admitted unread does not stay
undecided, it silently becomes "no".
"""

ENUM_VALUE_ISSUE_CODE: Final[str] = "invalid_enum_value"
"""Issue code for an enum field carrying a token outside its declared set."""

DATE_VALUE_ISSUE_CODE: Final[str] = "invalid_date_value"
"""Issue code for a date field carrying something that is not a calendar day."""

EMAIL_VALUE_ISSUE_CODE: Final[str] = "invalid_email_value"
"""Issue code for an email field carrying something that is not an address.

Not a completeness code, for the same reason as its siblings: an entry that
is not an address is a bad answer rather than a missing one. The declaration
was previously the only content-format type in the schema that nothing
checked, so ``banana`` stored and stayed.
"""

TEXT_LENGTH_ISSUE_CODE: Final[str] = "text_too_long"
"""Issue code for a text past what the record carrying its field holds, or past the entry bound."""

TEXT_CONTROL_CHARACTER_ISSUE_CODE: Final[str] = "text_control_character"
"""Issue code for a text holding a control character other than a line break or a tab.

A bad answer rather than a missing one, so it refuses at every write that
touches the field. A value stored before the rule is held intact: like an
overlong text, it refuses only a write to its own field.
"""

TEXT_LONE_SURROGATE_ISSUE_CODE: Final[str] = "text_lone_surrogate"
"""Issue code for a text holding a lone surrogate, half of a UTF-16 pair and never a character.

No UTF-8 text carries one, so the stored record could not hold it and no page
could serve it: it refuses at every write that touches the field.
"""

FORMAT_VALUE_ISSUE_CODE: Final[str] = "invalid_format_value"
"""Issue code for a text field not taking the printed-document format it declares.

A bad answer rather than a missing one, so it refuses at every write.
"""

IDENTITY_DOCUMENT_FIELD_CODE: Final[str] = "identity_document_forbidden_field"
"""Issue code for a value at a field that concerns the holder of another identity document.

The document is the one the profile's own tax identifier names: a NIE's
número de soporte held beside a DNI is a value no document of this taxpayer
prints. A profile that already held one before the rule is not locked by it:
the issue refuses only a change that writes the field or the tax identifier.
"""

_IDENTITY_NAME_PATH: Final[str] = "identity.name"
_IDENTITY_SURNAMES_PATH: Final[str] = "identity.surnames"
_IDENTITY_LEGAL_NAME_PATH: Final[str] = "identity.legal_name"

DERIVED_FIELD_ISSUE_CODE: Final[str] = "derived_field_not_editable"
"""Issue code for a write aimed at a path the engine computes.

Path legitimacy, not value admissibility, which is why it is judged here beside
``unknown_field`` rather than through the value-refusal authority. That is now
the only thing keeping the rule answerable: the schema declares the derived
namespaces as ``[[derived_selectors]]`` patterns and nothing else, so the
field index does NOT hold them and there is no declaration left to judge
against.

Evaluated BEFORE the ``unknown_field`` refusal, and that ordering is what makes
the refusal instructive rather than merely correct. Both codes would block the
write, but only this one names the entry surface that edits the source facts;
reaching ``unknown_field`` first would tell an operator the engine's own path
does not exist.
"""

UNKNOWN_FIELD_ISSUE_CODE: Final[str] = "unknown_field"
"""Issue code for a write aimed at a path the schema does not declare."""

EFFECTIVE_WINDOW_UNUSED_CODE: Final[str] = "effective_window_unused"
"""Issue code for a window attached to a non-effective-dated field."""

EFFECTIVE_WINDOW_END_NOT_ENFORCED_CODE: Final[str] = "effective_window_end_not_enforced"
"""Issue code for a ``valid_to`` boundary no profile reader enforces."""

MODELO_WORK_PROFILE_BASELINE_MISSING_CODE: Final[str] = "modelo_work_profile_baseline_missing"
"""Issue code for a filing-grade Modelo work baseline field that is absent."""

INDEXED_INSTANCE_INVALID_CODE: Final[str] = "indexed_instance_invalid"
"""Issue code for an indexed object instance that is incomplete or repeats a key.

Not a completeness code: a half-stated instance or a second instance for the
same key is a malformed answer, so it refuses at every write rather than
waiting for the promotion out of setup.
"""

PROFILE_VALIDATION_ISSUE_CODES: Final[tuple[str, ...]] = (
    REQUIRED_FIELD_MISSING_CODE,
    CONDITIONAL_REQUIRED_FIELD_MISSING_CODE,
    CONDITIONALLY_FORBIDDEN_FIELD_CODE,
    NUMERIC_VALUE_ISSUE_CODE,
    BOOLEAN_VALUE_ISSUE_CODE,
    ENUM_VALUE_ISSUE_CODE,
    DATE_VALUE_ISSUE_CODE,
    EMAIL_VALUE_ISSUE_CODE,
    TEXT_LENGTH_ISSUE_CODE,
    TEXT_CONTROL_CHARACTER_ISSUE_CODE,
    TEXT_LONE_SURROGATE_ISSUE_CODE,
    FORMAT_VALUE_ISSUE_CODE,
    IDENTITY_DOCUMENT_FIELD_CODE,
    DERIVED_FIELD_ISSUE_CODE,
    UNKNOWN_FIELD_ISSUE_CODE,
    EFFECTIVE_WINDOW_UNUSED_CODE,
    EFFECTIVE_WINDOW_END_NOT_ENFORCED_CODE,
    MODELO_WORK_PROFILE_BASELINE_MISSING_CODE,
    INDEXED_INSTANCE_INVALID_CODE,
)
"""Complete finite vocabulary emitted under ``profile.validation.*``.

The baseline value is emitted by the Modelo readiness gate; every other value
is emitted by :class:`ProfileValidationService`.  The
tuple lives beside the issue-code declarations so a new producer must update
one source of truth before its dynamic locale key can be rendered.
"""

ISSUE_CODE_BY_REFUSAL_KIND: Final[dict[ProfileValueRefusalKind, str]] = {
    ProfileValueRefusalKind.ENUM: ENUM_VALUE_ISSUE_CODE,
    ProfileValueRefusalKind.DATE: DATE_VALUE_ISSUE_CODE,
    ProfileValueRefusalKind.NUMERIC: NUMERIC_VALUE_ISSUE_CODE,
    ProfileValueRefusalKind.BOOLEAN: BOOLEAN_VALUE_ISSUE_CODE,
    ProfileValueRefusalKind.EMAIL: EMAIL_VALUE_ISSUE_CODE,
    ProfileValueRefusalKind.TEXT_LENGTH: TEXT_LENGTH_ISSUE_CODE,
    ProfileValueRefusalKind.TEXT_CONTROL_CHARACTER: TEXT_CONTROL_CHARACTER_ISSUE_CODE,
    ProfileValueRefusalKind.TEXT_LONE_SURROGATE: TEXT_LONE_SURROGATE_ISSUE_CODE,
    ProfileValueRefusalKind.FORMAT: FORMAT_VALUE_ISSUE_CODE,
}
"""How a refusal kind is reported as an issue.

Exhaustive over :class:`ProfileValueRefusalKind` by construction, and pinned
as such by a test: a new kind added to the domain rule with no entry here
would otherwise raise a :exc:`KeyError` at the moment a taxpayer's value
tripped it, turning a refusal that should have been reported into a crash.
"""

_ISSUE_CODE_BY_PLANTILLA_REFUSAL: Final[dict[PlantillaMediaRefusalKind, str]] = {
    PlantillaMediaRefusalKind.NUMERIC: NUMERIC_VALUE_ISSUE_CODE,
    PlantillaMediaRefusalKind.ENUM: ENUM_VALUE_ISSUE_CODE,
    PlantillaMediaRefusalKind.INSTANCE: INDEXED_INSTANCE_INVALID_CODE,
    PlantillaMediaRefusalKind.UNKNOWN_PATH: UNKNOWN_FIELD_ISSUE_CODE,
}
"""How an average-workforce refusal is reported; exhaustive over its kinds."""

COMPLETENESS_ISSUE_CODES: Final[frozenset[str]] = frozenset(
    {REQUIRED_FIELD_MISSING_CODE, CONDITIONAL_REQUIRED_FIELD_MISSING_CODE},
)
"""The issue codes that mean "not finished yet" rather than "malformed".

A profile born ``SETUP_INCOMPLETE`` defers exactly these; every other
blocking issue (bad shape, bad value, unknown path) still refuses at
registration. They come due in full at the promotion out of setup — see
:meth:`~cadrumo.application.user_profile.profile_record_repository.ProfileRecordRepository.complete_setup`,
which judges with ``require_complete=True`` precisely because COMPLETE is the
claim that nothing required is missing.
"""


class ProfileValidationService:
    """Validate a profile record against a loaded schema.

    Stateless. Constructed with a loaded :class:`ProfileSchemaDefinition`
    so the same instance can validate many records or commands.
    """

    def __init__(
        self,
        *,
        schema: ProfileSchemaDefinition,
        authority: GovernedFactSource | None = None,
    ) -> None:
        """Bind the validator to a loaded schema and optional explicit governed-fact authority."""
        self._schema = schema
        self._authority = authority
        self._field_index: dict[str, tuple[ProfileSectionDefinition, ProfileFieldDefinition]] = {}
        for section in schema.sections:
            for field in section.fields:
                self._field_index[f"{section.key}.{field.key}"] = (section, field)

    def _resolve_authority(self, *, subject: str) -> GovernedFactSource:
        if self._authority is not None:
            return self._authority
        from ...domain.calculations.registry.governed_fact_scope import require_governed_fact_authority

        return require_governed_fact_authority(None, subject=subject)

    @property
    def schema(self) -> ProfileSchemaDefinition:
        """Return the loaded schema this validator was constructed with."""
        return self._schema

    def validate_record(self, record: UserProfileRecord) -> ProfileValidationReport:
        """Validate every fact on a profile against the schema.

        Args:
            record: The :class:`UserProfileRecord` whose facts are validated.

        Returns a :class:`ProfileValidationReport`.
        """
        return self._build_report(record.profile_id, record.facts)

    def validate_facts(self, profile_id: str, facts: Iterable[UserProfileFact]) -> ProfileValidationReport:
        """Validate a free-standing collection of facts.

        Returns a :class:`ProfileValidationReport`.
        """
        return self._build_report(profile_id, tuple(facts))

    def _build_report(
        self,
        profile_id: str,
        facts: tuple[UserProfileFact, ...],
    ) -> ProfileValidationReport:
        issues: list[ProfileValidationIssue] = []
        for fact in facts:
            issues.extend(self._validate_one_fact(fact))
        issues.extend(self._completeness_issues(facts))
        issues.extend(self._atribucion_socio_country_issues(facts))
        issues.extend(self._plantilla_media_issues(facts))
        issues.extend(self._composed_legal_name_issues(facts))
        issues.extend(self._unenforced_expiry_issues(facts))
        issues.extend(self._identity_document_issues(facts))
        return ProfileValidationReport(
            profile_id=profile_id,
            schema_version=self._schema.version,
            issues=tuple(issues),
        )

    def _validate_one_fact(self, fact: UserProfileFact) -> tuple[ProfileValidationIssue, ...]:
        """Judge one fact's path and value, or admit it.

        A CLEAR is admissible at EVERY path, declared or not, and that is the
        load-bearing remedy for both path rules rather than a softening of
        either. This service judges the whole MERGED fact set on every edit
        rather than the incoming change, so a fact the schema no longer accepts
        is re-judged on every later edit to every other field. Were the clear
        refused too, that fact could not be removed by any door: the profile
        could not be edited, cleared or promoted through the lifecycle API at
        all, with no in-band remedy.

        Two rules produce such a fact and the generalisation covers both,
        because the trap is the same shape.

        A DERIVED path was measured in that state, not reasoned about. The
        exemption was once written as a ``value is not None`` guard on the
        derived branch alone, which stopped working the moment the per-year
        field declarations were removed: the clear fell through to a field
        lookup that now misses, and was refused as ``unknown_field`` -- an
        ERROR outside :data:`COMPLETENESS_ISSUE_CODES`, so blocking in both
        ``require_complete`` modes.

        A RETIRED path reaches the same place with no rule needed to put it
        there. Retired declarations are deleted here rather than tolerated, so
        the first field removal against a live profile still holding a fact at
        that path bricks it.

        Admitting the clear gives nothing back to either rule. Both exist to
        stop a value being WRITTEN and a clear writes none: the injectors
        compute always and overwrite whatever the fact index holds, and every
        projection drops a ``None``-valued fact before a reader sees it, so a
        cleared fact is inert wherever it sits. What it costs is refusing a
        clear aimed at a path that does not exist -- and that refusal could
        never name the right fact anyway, because this door judges the merged
        set and cannot tell an operator's typo from a fact already stored.

        The effective-window check still runs on a clear where a declaration
        exists to run it against: a window recorded on a cleared fact is as
        inert as one recorded on a valued fact, and the operator is owed the
        same warning either way.
        """
        try:
            validate_profile_fact(fact, schema=self._schema)
        except UserProfileValidationError as exc:
            return (
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=UNKNOWN_FIELD_ISSUE_CODE,
                    path=fact.path,
                    message=str(exc),
                ),
            )
        binding = self._field_index.get(section_field_key(fact.path))
        if fact.value is None:
            if binding is None:
                return ()
            cleared_section, cleared_field = binding
            return self._validate_effective_window(cleared_section, cleared_field, fact)
        derived = derived_selector_for_path(fact.path, self._schema.derived_selectors)
        if derived is not None:
            return (
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=DERIVED_FIELD_ISSUE_CODE,
                    path=fact.path,
                    message=(
                        f"path {fact.path!r} is computed by the engine and cannot be written; "
                        f"edit the facts it derives from with {derived.entry_surface!r}"
                    ),
                ),
            )
        if binding is None:
            return (
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=UNKNOWN_FIELD_ISSUE_CODE,
                    path=fact.path,
                    message=f"path {fact.path!r} does not match any schema field",
                ),
            )
        section, field = binding
        return (
            *self._validate_value_type(field, fact),
            *self._validate_effective_window(section, field, fact),
        )

    @staticmethod
    def _validate_value_type(
        field: ProfileFieldDefinition,
        fact: UserProfileFact,
    ) -> tuple[ProfileValidationIssue, ...]:
        """Reject a fact whose value does not satisfy its declared field type.

        The verdict comes from
        :func:`~cadrumo.domain.user_profile.schema.profile_value_refusal` rather
        than being formed here, so this door admits a value under exactly the
        rule the readers judge it by and the rule an operator surface refuses
        it by. The per-type rules -- enum token, numeric range, yes/no
        readability, ISO calendar day, address shape -- used to be split between that domain
        authority and this method, which is how a screen wanting to refuse a
        bad date where it was typed had nothing to ask and would have had to
        restate the layout itself.

        What stays here is the ISSUE VOCABULARY: a refusal kind is turned
        into the code an issue report carries. That is this layer's, because
        the codes are the report's contract rather than a property of the
        value.

        The schema arrives by injection, so a caller validating against a
        synthetic schema is checked against ITS declarations rather than the
        shipped ones -- which is why the declaration, not the fact carrier,
        is what enforcement reads.
        """
        refusal = profile_value_refusal(field, fact.value)
        if refusal is None:
            return ()
        return (
            ProfileValidationIssue(
                severity=BaseSeverity.ERROR,
                code=ISSUE_CODE_BY_REFUSAL_KIND[refusal.kind],
                path=fact.path,
                message=refusal.message,
            ),
        )

    def _validate_effective_window(
        self,
        section: ProfileSectionDefinition,
        field: ProfileFieldDefinition,
        fact: UserProfileFact,
    ) -> tuple[ProfileValidationIssue, ...]:
        if (fact.valid_from is not None or fact.valid_to is not None) and not (
            section.effective_dated or field.effective_dated
        ):
            return (
                ProfileValidationIssue(
                    severity=BaseSeverity.WARNING,
                    code=EFFECTIVE_WINDOW_UNUSED_CODE,
                    path=fact.path,
                    message=(
                        f"path {fact.path!r} carries an effective window but neither "
                        f"section {section.key!r} nor field {field.key!r} is effective-dated"
                    ),
                ),
            )
        return ()

    @staticmethod
    def _unenforced_expiry_issues(
        facts: tuple[UserProfileFact, ...],
    ) -> tuple[ProfileValidationIssue, ...]:
        """Report a ``valid_to`` that ends nothing, because no reader consults it.

        The effective-window resolvers order on ``valid_from`` and take the
        last fact per path; ``valid_to`` is not consulted, since honouring
        expiry needs an ``as_of`` the caller supplies rather than the clock.
        An operator who records an end date is therefore describing a state
        the profile does not enter.

        The warning is scoped to the case where that is true. A closed
        window on a fact some LATER fact supersedes is accurate
        bookkeeping - the later ``valid_from`` already ends it, and warning
        there would report correct records as suspect. Only the effective
        fact's own ``valid_to`` is inert, because nothing after it takes
        over, so the path keeps projecting past the date the operator gave.

        Selection reuses the projection's own ordering rather than
        restating it. A second copy of the rule could drift from the one
        the readers use, and this check is only meaningful while it names
        exactly the fact they resolve to.

        Args:
            facts: Every fact on the record, in declaration order.

        Returns:
            One WARNING per path whose effective fact carries a ``valid_to``.
        """
        effective: dict[str, UserProfileFact] = {}
        for fact in in_window_order(facts):
            effective[fact.path] = fact
        return tuple(
            ProfileValidationIssue(
                severity=BaseSeverity.WARNING,
                code=EFFECTIVE_WINDOW_END_NOT_ENFORCED_CODE,
                path=path,
                message=(
                    f"path {path!r} declares valid_to {fact.valid_to.isoformat()!r} but the value "
                    f"keeps resolving after it; record a later valid_from at {path!r} to supersede it"
                ),
            )
            for path, fact in effective.items()
            if fact.valid_to is not None
        )

    def _identity_document_issues(self, facts: tuple[UserProfileFact, ...]) -> tuple[ProfileValidationIssue, ...]:
        """Refuse a value at a field whose document the profile's tax identifier does not name.

        Judged on each path's effective value, the one every reader resolves to.
        """
        effective: dict[str, object] = {}
        for fact in in_window_order(facts):
            effective[fact.path] = fact.value
        values = {path: self._render_fact_value(value) for path, value in effective.items() if value is not None}
        document = profile_identity_document(
            values, authority=self._resolve_authority(subject="profile identity document")
        )
        if document is None:
            return ()
        issues: list[ProfileValidationIssue] = []
        for path in values:
            binding = self._field_index.get(section_field_key(path))
            if binding is None or field_concerns_document(binding[1], document):
                continue
            named = ", ".join(kind.value for kind in binding[1].identity_documents)
            issues.append(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=IDENTITY_DOCUMENT_FIELD_CODE,
                    path=path,
                    message=(
                        f"field {path} concerns a {named} holder and the profile's tax identifier is a {document.value}"
                    ),
                )
            )
        return tuple(issues)

    def _composed_legal_name_issues(self, facts: tuple[UserProfileFact, ...]) -> tuple[ProfileValidationIssue, ...]:
        """Refuse a name and surnames that each fit and together overrun the legal name's bound.

        A natural person's filing carries the two joined as one legal name, so each
        part fitting alone does not make the name a filing can hold.
        """
        declared = self._field_index.get(_IDENTITY_LEGAL_NAME_PATH)
        limit = None if declared is None else declared[1].max_length
        if limit is None:
            return ()
        values = {fact.path: fact.value for fact in facts}
        surnames, name = values.get(_IDENTITY_SURNAMES_PATH), values.get(_IDENTITY_NAME_PATH)
        if not isinstance(surnames, str) or not isinstance(name, str):
            return ()
        observed = len(compose_legal_full_name(surnames=surnames, name=name))
        if observed <= limit:
            return ()
        return (
            ProfileValidationIssue(
                severity=BaseSeverity.ERROR,
                code=TEXT_LENGTH_ISSUE_CODE,
                path=_IDENTITY_SURNAMES_PATH,
                message=f"surnames and name together hold {observed} characters and admit at most {limit}",
            ),
        )

    def _completeness_issues(
        self,
        facts: tuple[UserProfileFact, ...],
    ) -> tuple[ProfileValidationIssue, ...]:
        # Presence is VALUE-bearing, never fact-bearing. A cleared field is a
        # fact carrying ``value=None``, so keying on the fact existing let a
        # clear not merely evade this check but affirmatively SATISFY it:
        # clearing a required field silenced the very issue its absence
        # raises. The overview built from the same record already reads
        # presence this way, so the enforcing surface now agrees with the one
        # the operator is shown.
        # Repeatable sections were skipped wholesale here, so 13 of the 15
        # fields the schema declares required were never reached and the
        # declaration bound nothing. Removing that skip alone would have been
        # wrong in BOTH directions at once, because the presence set drops the
        # row index: an empty section would raise (demanding every taxpayer
        # hold an attribution entity) while a second, incomplete row would
        # pass. The shared row-aware helper is what makes "required" mean
        # per-row, and the overview reads the same one so the enforcing
        # surface and the displayed one cannot drift apart again.
        # Schema-required and conditionally required gaps come from the one
        # completeness answer the readiness gate also reads, so the door that
        # refuses completing setup and the gate that refuses modelo work name
        # the same facts.
        values = {fact.path: self._render_fact_value(fact.value) for fact in facts if fact.value is not None}
        authority = self._resolve_authority(subject="profile validation completeness")
        gaps = profile_completeness_gaps(self._schema, values, authority=authority)
        return (
            *(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=REQUIRED_FIELD_MISSING_CODE,
                    path=path,
                    message=f"required field {path} is missing",
                )
                for path in gaps.schema_required
            ),
            *(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=CONDITIONAL_REQUIRED_FIELD_MISSING_CODE,
                    path=path,
                    message=f"conditionally required field {path} is missing",
                )
                for path in gaps.conditional
            ),
        )

    def _atribucion_socio_country_issues(
        self,
        facts: tuple[UserProfileFact, ...],
    ) -> tuple[ProfileValidationIssue, ...]:
        """Enforce the Modelo 184 clave/country coupling, in both directions.

        Positions 79-80 of the declarado record carry the socio's country only
        under clave 2; claves 1 and 3 require BLANCOS. So the country is owed
        on one clave and PROHIBITED on the other two, and a rule enforcing only
        the first half would leave the prohibited case to whatever was typed --
        which is how a Spanish default came to write a value the layout forbids
        on the majority case.

        Enforced here, at the door, rather than left to a reader. A conditional
        that two surfaces could apply and neither does is the shape that
        produced the double-defaulted country elsewhere in this tree: a green
        suite is then consistent with nothing being enforced at all.
        """
        authority = self._resolve_authority(subject="profile validation attribution-socio country")
        values = {fact.path: self._render_fact_value(fact.value) for fact in facts if fact.value is not None}
        return (
            *(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=CONDITIONAL_REQUIRED_FIELD_MISSING_CODE,
                    path=path,
                    message=(
                        f"conditionally required field {path} is missing; a socio declared under clave 2 "
                        f"(no residente sin establecimiento permanente) states its country of residence"
                    ),
                )
                for path in atribucion_socio_missing_country_paths(values, authority=authority)
            ),
            *(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=CONDITIONALLY_FORBIDDEN_FIELD_CODE,
                    path=path,
                    message=(
                        f"field {path} must be empty; Modelo 184 fills the country only under clave 2, and "
                        f"a socio declared residente or no residente con establecimiento permanente "
                        f"requires BLANCOS there"
                    ),
                )
                for path in atribucion_socio_forbidden_country_paths(values, authority=authority)
            ),
        )

    @staticmethod
    def _plantilla_media_issues(facts: tuple[UserProfileFact, ...]) -> tuple[ProfileValidationIssue, ...]:
        """Refuse malformed, incomplete or repeated average-workforce instances.

        Judged on each path's effective value, the one every reader resolves to.
        """
        effective: dict[str, object] = {}
        for fact in in_window_order(facts):
            effective[fact.path] = fact.value
        return tuple(
            ProfileValidationIssue(
                severity=BaseSeverity.ERROR,
                code=_ISSUE_CODE_BY_PLANTILLA_REFUSAL[refusal.kind],
                path=refusal.path,
                message=refusal.message,
            )
            for refusal in plantilla_media_refusals(effective)
        )

    @staticmethod
    def _render_fact_value(value: object) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)


_PROFILE_SCHEMA_VALIDATION_MESSAGE: Final[str] = "profile facts failed schema validation"

_ISSUE_MESSAGE_LIMIT: Final[int] = 3
"""How many refused facts the message names before it summarises the rest.

The operator needs the first few named to act; an unbounded list on a badly
wrong batch turns a refusal into a wall of text nobody reads.
"""


def reject_invalid_profile_facts(
    profile_id: str,
    facts: Iterable[UserProfileFact],
    *,
    require_complete: bool,
    schema: ProfileSchemaDefinition,
    changed_paths: frozenset[str] | None = None,
    current_facts: Iterable[UserProfileFact] | None = None,
    authority: GovernedFactSource | None = None,
) -> None:
    """Refuse a fact set on blocking schema issues, or return silently.

    Every door that writes profile facts -- registration's initial record, the
    wizard's fact patch, and the cotejo censal's adoption of certificate
    values alike -- judges through here, so an engine-derived path, an unknown
    path or a mis-shaped value is refused at the write rather than at
    whichever surface happened to collect it. A check
    living only in an edit dialog binds nobody who writes through another
    surface, and a stored value at a derived path silently displaces the
    computation that owns it.

    The whole resulting fact sequence is judged rather than the incoming
    change alone, so a patch is never left half-applied by a later field's
    refusal.

    ``require_complete`` selects which issues block. A profile that is still
    :attr:`~cadrumo.domain.user_profile.values.ProfileSetupState.INCOMPLETE` is by
    definition allowed to be missing the fields filing depends on -- demanding
    them in order to build an incomplete profile is a contradiction. Shape and
    value are judged in both modes; only the missing-required-field issues are
    deferred, to the moment the profile is completed.

    ``current_facts`` are the stored facts a change is applied to. A required
    detail they already miss is a completeness gap the readiness surfaces
    name, not a reason to refuse an unrelated save: a requirement added after
    a profile was completed must not lock every later edit of it. Only a gap
    the change itself opens refuses the write.

    Raises:
        ProfileSchemaValidationError: When any blocking issue remains, naming
            the refused paths and why.
    """
    service = ProfileValidationService(schema=schema, authority=authority)
    report = service.validate_facts(profile_id, facts)
    blocking = _editable_issues(_blocking_profile_issues(report, require_complete=require_complete), changed_paths)
    if current_facts is not None and blocking:
        standing = {
            (issue.code, issue.path)
            for issue in service.validate_facts(profile_id, tuple(current_facts)).issues
            if issue.code in COMPLETENESS_ISSUE_CODES or issue.code == IDENTITY_DOCUMENT_FIELD_CODE
        }
        blocking = tuple(
            issue
            for issue in blocking
            if (issue.code, issue.path) not in standing or _rewrites_identity_document_field(issue, changed_paths)
        )
    if not blocking:
        return
    detail = _blocking_profile_detail(blocking)
    _refuse_first_text_length_issue(blocking, schema=schema)
    _refuse_first_unwritable_character_issue(blocking, schema=schema)
    _refuse_first_field_issue(blocking, schema=schema)
    raise ProfileSchemaValidationError(
        f"{_PROFILE_SCHEMA_VALIDATION_MESSAGE}: {detail}",
        context={
            "profile_id": profile_id,
            "issue_count": len(blocking),
            "issue_codes": tuple(issue.code for issue in blocking),
            "issue_paths": tuple(issue.path for issue in blocking),
        },
        translated_message="application.user_profile.errors.lifecycle_schema_validation_failed",
    )


def profile_text_too_long_error(path: str, *, limit: int, schema: ProfileSchemaDefinition) -> UserProfileError:
    """Build the refusal naming the profile field to shorten by its operator label, never its value."""
    from .preflight import build_profile_preflight_requirement

    return ProfileSchemaValidationError(
        f"profile field {path} admits at most {limit} characters",
        context={"field": build_profile_preflight_requirement(path, schema=schema).label, "limit": limit},
        translated_message="application.user_profile.errors.profile_text_too_long",
    )


def _refuse_first_text_length_issue(
    issues: tuple[ProfileValidationIssue, ...],
    *,
    schema: ProfileSchemaDefinition,
) -> None:
    for issue in issues:
        if issue.code == TEXT_LENGTH_ISSUE_CODE and issue.path is not None:
            limit = profile_text_limit(schema.field(section_field_key(issue.path)))
            raise profile_text_too_long_error(issue.path, limit=limit, schema=schema)


def _refuse_first_unwritable_character_issue(
    issues: tuple[ProfileValidationIssue, ...],
    *,
    schema: ProfileSchemaDefinition,
) -> None:
    """Refuse a text holding a character it refuses, naming its field and path and never the value."""
    from .preflight import build_profile_preflight_requirement

    for issue in issues:
        if issue.path is None or issue.code not in {TEXT_CONTROL_CHARACTER_ISSUE_CODE, TEXT_LONE_SURROGATE_ISSUE_CODE}:
            continue
        context = {"field": build_profile_preflight_requirement(issue.path, schema=schema).label, "path": issue.path}
        if issue.code == TEXT_CONTROL_CHARACTER_ISSUE_CODE:
            raise ProfileSchemaValidationError(
                f"profile field {issue.path} holds a control character other than a line break or a tab",
                context=context,
                translated_message="application.user_profile.errors.profile_text_control_character",
            )
        if issue.code == TEXT_LONE_SURROGATE_ISSUE_CODE:
            raise ProfileSchemaValidationError(
                f"profile field {issue.path} holds a lone surrogate, which is not a character",
                context=context,
                translated_message="application.user_profile.errors.profile_text_lone_surrogate",
            )


def refuse_unwritable_profile_values(values: Mapping[str, str], *, schema: ProfileSchemaDefinition) -> None:
    """Refuse a value its own field refuses at every write, in the write door's words and never the value.

    For a surface holding path-keyed values before they enter a request: a
    lone surrogate or an overlong text would otherwise fail that request's
    own model with words no locale names. Only the per-value verdicts of
    :func:`~cadrumo.domain.user_profile.schema.profile_value_refusal` that the
    write door refuses in its keyed words are raised here; what is judged
    across facts stays with the write door.

    Raises:
        ProfileSchemaValidationError: A value is past its field's bound, holds
            a character the field refuses, or does not take its printed format.
    """
    _refuse_value_refusals(values, schema=schema, judge=profile_value_refusal)


def refuse_unwritable_profile_text(values: Mapping[str, str], *, schema: ProfileSchemaDefinition) -> None:
    """Refuse a text no profile value holds, in the write door's words and never the value.

    For a text a surface writes beside a field rather than at it, such as the
    ejercicio a dated answer is stated for, which is written as the answer's
    date window: ``values`` keys each text by the field it is written beside,
    and only the text rules every value meets are applied there, its length,
    a control character and a lone surrogate. The field's own value rules
    would judge a text that is not its value.

    Raises:
        ProfileSchemaValidationError: A text is past its field's bound or holds
            a character the field refuses.
    """
    _refuse_value_refusals(values, schema=schema, judge=_profile_text_refusal)


def _profile_text_refusal(field: ProfileFieldDefinition, value: object) -> ProfileValueRefusal | None:
    for kind, refusal in (
        (ProfileValueRefusalKind.TEXT_LENGTH, text_length_refusal(field, value)),
        (ProfileValueRefusalKind.TEXT_CONTROL_CHARACTER, text_control_character_refusal(field, value)),
        (ProfileValueRefusalKind.TEXT_LONE_SURROGATE, text_lone_surrogate_refusal(field, value)),
    ):
        if refusal is not None:
            return ProfileValueRefusal(kind=kind, message=refusal)
    return None


def _refuse_value_refusals(
    values: Mapping[str, str],
    *,
    schema: ProfileSchemaDefinition,
    judge: Callable[[ProfileFieldDefinition, object], ProfileValueRefusal | None],
) -> None:
    fields = {f"{section.key}.{field.key}": field for section in schema.sections for field in section.fields}
    issues: list[ProfileValidationIssue] = []
    for path, value in values.items():
        field = fields.get(section_field_key(path))
        refusal = None if field is None else judge(field, value)
        if refusal is not None:
            issues.append(
                ProfileValidationIssue(
                    severity=BaseSeverity.ERROR,
                    code=ISSUE_CODE_BY_REFUSAL_KIND[refusal.kind],
                    path=path,
                    message=refusal.message,
                )
            )
    refused = tuple(issues)
    _refuse_first_text_length_issue(refused, schema=schema)
    _refuse_first_unwritable_character_issue(refused, schema=schema)
    _refuse_first_field_issue(refused, schema=schema)


def _rewrites_identity_document_field(issue: ProfileValidationIssue, changed_paths: frozenset[str] | None) -> bool:
    """Whether a standing document mismatch is one the change itself writes.

    A profile holding the value from before the rule stays editable; writing
    the field again, or the tax identifier that decides it, is judged anew.
    """
    if issue.code != IDENTITY_DOCUMENT_FIELD_CODE or changed_paths is None:
        return False
    return issue.path in changed_paths or PROFILE_TAX_ID_PATH in changed_paths


def profile_value_format_error(path: str, *, schema: ProfileSchemaDefinition) -> ProfileSchemaValidationError:
    """Return the refusal of a value outside ``path``'s printed format, naming the field and the format.

    One reason serves every source of the value, a profile write or a setting
    read at sign-in, so the operator is told the same thing either way. The
    words say what the field takes rather than repeating the value, which is
    identity material.
    """
    from ...core.i18n.render import tr
    from ...domain.user_profile.labels import profile_field_format_key
    from .preflight import build_profile_preflight_requirement

    section_key, _, field_key = section_field_key(path).partition(".")
    return ProfileSchemaValidationError(
        f"profile field {path} does not take its printed format",
        context={
            "field": build_profile_preflight_requirement(path, schema=schema).label,
            "format": tr(profile_field_format_key(section_key, field_key)),
        },
        translated_message="application.user_profile.errors.profile_value_format",
    )


def refuse_value_outside_format(path: str, value: object, *, schema: ProfileSchemaDefinition) -> None:
    """Refuse ``value`` for ``path`` when it does not take the field's declared printed format.

    The same check a profile write runs, for a value that reaches a flow from
    elsewhere, such as an environment setting.
    """
    if value_format_refusal(schema.field(path), value) is not None:
        raise profile_value_format_error(path, schema=schema)


def _refuse_first_field_issue(
    issues: tuple[ProfileValidationIssue, ...],
    *,
    schema: ProfileSchemaDefinition,
) -> None:
    """Refuse a value outside its printed format, or one another document's holder states, naming the field.

    The words say what the field takes rather than repeating the value, which
    is identity material.
    """
    from .preflight import build_profile_preflight_requirement

    for issue in issues:
        if issue.path is None:
            continue
        if issue.code == FORMAT_VALUE_ISSUE_CODE:
            raise profile_value_format_error(issue.path, schema=schema)
        if issue.code == IDENTITY_DOCUMENT_FIELD_CODE:
            raise ProfileSchemaValidationError(
                f"profile field {issue.path} concerns another identity document's holder",
                context={"field": build_profile_preflight_requirement(issue.path, schema=schema).label},
                translated_message="application.user_profile.errors.profile_field_identity_document",
            )


def refuse_overlong_profile_text(
    record: UserProfileRecord,
    *,
    schema: ProfileSchemaDefinition,
    authority: GovernedFactSource | None = None,
) -> None:
    """Refuse a stored :class:`UserProfileRecord` holding a text past the record carrying its field, naming that field.

    Such a value is present rather than missing, so it must not read as an
    incomplete profile. Only a filing record's capacity refuses here: the entry
    bound every door shares judges a write, not a value stored before it.
    """
    report = ProfileValidationService(schema=schema, authority=authority).validate_record(record)
    _refuse_first_text_length_issue(
        tuple(
            issue
            for issue in report.issues
            if issue.code == TEXT_LENGTH_ISSUE_CODE
            and issue.path is not None
            and schema.field(section_field_key(issue.path)).max_length is not None
        ),
        schema=schema,
    )


_STORED_TEXT_ISSUE_CODES: Final[frozenset[str]] = frozenset({TEXT_LENGTH_ISSUE_CODE, TEXT_CONTROL_CHARACTER_ISSUE_CODE})
"""The text issues a stored value keeps without locking edits to other fields."""


def _editable_issues(
    issues: tuple[ProfileValidationIssue, ...],
    changed_paths: frozenset[str] | None,
) -> tuple[ProfileValidationIssue, ...]:
    """Drop a stored text's length or control character from what refuses a write that does not touch it.

    Such a value stays valid to hold: its own refusal comes when a filing needs it, naming the field, so editing
    a phone number is not refused for a name no one changed.
    """
    if changed_paths is None:
        return issues
    name_parts = {_IDENTITY_NAME_PATH, _IDENTITY_SURNAMES_PATH}
    touched = changed_paths | name_parts if changed_paths & name_parts else changed_paths
    return tuple(issue for issue in issues if issue.code not in _STORED_TEXT_ISSUE_CODES or issue.path in touched)


def _blocking_profile_issues(
    report: ProfileValidationReport,
    *,
    require_complete: bool,
) -> tuple[ProfileValidationIssue, ...]:
    """Select schema issues that block the requested profile lifecycle step."""
    return tuple(
        issue
        for issue in report.issues
        if issue.severity is BaseSeverity.ERROR and (require_complete or issue.code not in COMPLETENESS_ISSUE_CODES)
    )


def _blocking_profile_detail(blocking: tuple[ProfileValidationIssue, ...]) -> str:
    """Render the bounded operator detail carried by a schema refusal."""
    named = "; ".join(issue.message for issue in blocking[:_ISSUE_MESSAGE_LIMIT])
    remaining = len(blocking) - _ISSUE_MESSAGE_LIMIT
    return f"{named}; and {remaining} more" if remaining > 0 else named


__all__ = [
    "BOOLEAN_VALUE_ISSUE_CODE",
    "COMPLETENESS_ISSUE_CODES",
    "CONDITIONALLY_FORBIDDEN_FIELD_CODE",
    "CONDITIONAL_REQUIRED_FIELD_MISSING_CODE",
    "DATE_VALUE_ISSUE_CODE",
    "EFFECTIVE_WINDOW_END_NOT_ENFORCED_CODE",
    "EFFECTIVE_WINDOW_UNUSED_CODE",
    "EMAIL_VALUE_ISSUE_CODE",
    "ENUM_VALUE_ISSUE_CODE",
    "FORMAT_VALUE_ISSUE_CODE",
    "IDENTITY_DOCUMENT_FIELD_CODE",
    "INDEXED_INSTANCE_INVALID_CODE",
    "MODELO_WORK_PROFILE_BASELINE_MISSING_CODE",
    "NUMERIC_VALUE_ISSUE_CODE",
    "PROFILE_VALIDATION_ISSUE_CODES",
    "REQUIRED_FIELD_MISSING_CODE",
    "TEXT_CONTROL_CHARACTER_ISSUE_CODE",
    "TEXT_LENGTH_ISSUE_CODE",
    "TEXT_LONE_SURROGATE_ISSUE_CODE",
    "UNKNOWN_FIELD_ISSUE_CODE",
    "ProfileValidationService",
    "profile_text_too_long_error",
    "profile_value_format_error",
    "refuse_overlong_profile_text",
    "refuse_unwritable_profile_text",
    "refuse_unwritable_profile_values",
    "refuse_value_outside_format",
    "reject_invalid_profile_facts",
]
