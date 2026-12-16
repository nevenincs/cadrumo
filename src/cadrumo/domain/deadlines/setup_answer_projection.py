"""Registry-aware projection of persisted profile values into setup answers.

The typed answer model lives in the user-profile domain.  This domain module owns the
projection-specific field specification and composes registry declarations
into the projection consumed by deadline profile construction.  Core therefore
remains independent of registry authority while the registry catalogue remains
the one source of these facts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from ...core.i18n.render import tr
from ...core.identity.documents import IdentityError
from ...core.type_guards import is_object_mapping
from ...domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ..user_profile.errors import ProfileFactReadingKind, ProfileFactReadingRefusal, ProfileFactUnreadableError
from ..user_profile.labels import profile_field_label_key
from ..user_profile.setup_answers import SetupAnswers


@dataclass(frozen=True, slots=True)
class SetupFieldSpec:
    """Describe how one setup answer is projected from persisted profile data."""

    path: str
    """Dotted profile-record path, e.g. ``identity.tax_id``."""

    answer_type: type[str] | type[bool]
    """The stored token's type; only string and boolean answers are supported."""

    default: str | None = None
    """Token to assume when the profile record has no value for ``path``.

    ``None`` leaves the answer to the model's own default.  An empty string is
    a present, declared blank and remains distinct from an absent path.
    """


def setup_answer_fields(*, authority: GovernedFactSource) -> dict[str, SetupFieldSpec]:
    """Return every setup-answer field that a persisted profile record can fill.

    The declarations are resolved from the registry authority in scope on each
    call, so a republished generation is never answered from a stale copy.
    """
    from ..calculations.registry.setup_profile_bindings import setup_answer_declarations

    return {
        field: SetupFieldSpec(path, answer_type, default)
        for field, (path, answer_type, default) in setup_answer_declarations(authority=authority).items()
    }


def project_setup_answers(values: Mapping[str, str], *, authority: GovernedFactSource) -> SetupAnswers:
    """Build :class:`SetupAnswers` from canonical profile-record values.

    A present path wins even when its value is blank; only an absent path uses
    the registry declaration's default.  Blank boolean tokens stay undeclared
    rather than being collapsed to ``False``.
    """
    typed: dict[str, object] = {}
    for field, spec in setup_answer_fields(authority=authority).items():
        raw = values.get(spec.path)
        if raw is None:
            raw = spec.default
        if raw is None:
            continue
        typed[field] = (raw == "true" if raw else "") if spec.answer_type is bool else raw
    try:
        return SetupAnswers.model_validate(typed)
    except ValidationError as error:
        raise unreadable_profile_facts(error, authority=authority) from None


def _reading_kind(entry: Mapping[str, object]) -> ProfileFactReadingKind:
    """Classify one refused answer by the registered failure its validator raised."""
    context = entry.get("ctx")
    cause = context.get("error") if is_object_mapping(context) else None
    registered = cause.__cause__ if isinstance(cause, BaseException) else None
    return ProfileFactReadingKind.TAX_ID if isinstance(registered, IdentityError) else ProfileFactReadingKind.VALUE


def profile_fact_reading_refusals(
    error: ValidationError, *, authority: GovernedFactSource
) -> tuple[ProfileFactReadingRefusal, ...]:
    """Name each fact a typed reading refused by its schema path, never by its value.

    A refused answer field is joined to the profile path the registry declares
    for it, so a model whose fields share the setup answers' names (the
    taxpayer profile among them) names the same facts. A refusal that names no
    declared field, such as a cross-field rule, contributes nothing.
    """
    fields = setup_answer_fields(authority=authority)
    refusals: dict[str, ProfileFactReadingRefusal] = {}
    for entry in error.errors():
        location = entry.get("loc", ())
        spec = fields.get(str(location[0])) if location else None
        if spec is None or spec.path in refusals:
            continue
        refusals[spec.path] = ProfileFactReadingRefusal(
            path=spec.path,
            answer_field=str(location[0]),
            kind=_reading_kind(entry),
        )
    return tuple(refusals.values())


def unreadable_profile_facts(
    error: ValidationError, *, authority: GovernedFactSource
) -> ProfileFactUnreadableError | ValidationError:
    """The typed refusal naming the facts ``error`` refused, or ``error`` itself when it names none.

    The original error is not chained: its message quotes the refused value,
    which can be a private tax identifier.
    """
    refusals = profile_fact_reading_refusals(error, authority=authority)
    if not refusals:
        return error
    section_key, _, field_key = refusals[0].path.partition(".")
    return ProfileFactUnreadableError(refusals, field_label=tr(profile_field_label_key(section_key, field_key)))


__all__ = [
    "SetupFieldSpec",
    "profile_fact_reading_refusals",
    "project_setup_answers",
    "setup_answer_fields",
    "unreadable_profile_facts",
]
