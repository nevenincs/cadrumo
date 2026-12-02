"""Operator-facing labels for the user-profile schema, in the active language.

The schema TOML declares a ``title`` per section and a ``description`` per
field. Neither is a label. ``description`` is long-form authority prose --
often several sentences (``auth.provider`` runs to four) -- and it is
deliberately mixed-language, because the fields whose meaning is fixed by
Spanish tax law are written in Spanish (``tax_residence.ccaa``,
``renta_taxpayer.sex``, ``provenance.source``). Rendering it as a table
label gave the operator a paragraph in a column, in whichever language the
schema author happened to use.

So the two strings are separated by job, and each has exactly one home:

- The schema TOML owns the long-form prose. It stays the authority the
  wizard's copy resolver reads and the masking heuristic scans.
- The locale catalogues own the short operator-facing label, keyed per
  section and per field.

The label is resolved through :func:`~cadrumo.core.i18n.render.tr` with the schema
prose as the ``default``, which makes the fallback truthful rather than
decorative: a field whose key no catalogue carries renders its declared
description -- true, if verbose -- instead of a raw dotted path or a
missing-key marker. The renderer already treats a value equal to its own
key as a miss, so a scaffold placeholder falls back the same way an absent
key does; a key can therefore be declared before it is translated without
ever showing the operator a placeholder.

Keys are derived from the schema rather than declared beside it, so the
schema stays the single structural authority: adding a field to the TOML
creates its key by construction. :func:`profile_schema_locale_keys` is what
the locale scaffolder reads, which is what makes a newly-declared field
without labels a loud parity failure rather than a silent English row.

See Also:
    :class:`ProfileSchemaDefinition`
        The schema whose sections and fields these keys are derived from.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...core.i18n.render import tr
from ...core.spanish_postcode import SPANISH_PROVINCE_CODES

if TYPE_CHECKING:
    from .schema import ProfileFieldDefinition, ProfileSchemaDefinition, ProfileSectionDefinition

_KEY_ROOT = "profile.schema"

# The two key families are separated by an explicit ``section``/``field``
# infix rather than nested directly under the section key. Without it a
# field named ``title`` would build ``profile.schema.<section>.title.label``
# while its own section built ``profile.schema.<section>.title`` -- the same
# catalogue path as both a mapping and a leaf, which YAML cannot represent.
# The infix makes the collision structurally impossible instead of relying
# on no one ever naming a field ``title``.
_SECTION_INFIX = "section"
_FIELD_INFIX = "field"
_CHOICES_INFIX = "choices"

PROFILE_CODED_CHOICE_PATHS: frozenset[str] = frozenset({"attribution_entity_socios.subclave"})
"""Enumerations whose stored tokens are shown as the official code itself.

The only one left is the Modelo 184 partner subclave: its meaning depends on the
clave declared in the same record, so no single wording per token is grounded."""

PROFILE_ELSEWHERE_LABELLED_CHOICE_PATHS: frozenset[str] = frozenset(
    {"preferences.output_language", "auth.provider", "auth.clave_movil_route"}
)
"""Enumerations whose choices already carry canonical copy under another key family."""

_PROVINCE_CHOICE_PATH = "attribution_entity_socios.codigo_provincia"
_PROVINCE_CHOICE_KEY_PREFIX = "application.modelo.edit_choice.province_code."
"""The province vocabulary the Modelo edit dialogs already serve names the
provinces of :data:`~cadrumo.core.spanish_postcode.SPANISH_PROVINCE_CODES`; any
other token of this field (the partner record's non-resident code) is worded
under the profile's own key family."""


def profile_section_title_key(section_key: str) -> str:
    """Return the locale key carrying one section's operator-facing title.

    Args:
        section_key: Canonical section key, e.g. ``identity``.

    Returns:
        The dotted locale key, e.g. ``profile.schema.section.identity.title``.
    """
    return f"{_KEY_ROOT}.{_SECTION_INFIX}.{section_key}.title"


def profile_section_summary_key(section_key: str) -> str:
    """Return the locale key carrying one section's one-sentence explanation.

    The title names a section; the summary tells the operator what it is
    for, so a page that folds sections away can still say what each one
    holds before it is opened.

    Args:
        section_key: Canonical section key, e.g. ``identity``.

    Returns:
        The dotted locale key, e.g. ``profile.schema.section.identity.summary``.
    """
    return f"{_KEY_ROOT}.{_SECTION_INFIX}.{section_key}.summary"


def profile_choice_label_key(section_key: str, field_key: str, token: str) -> str:
    """Return the locale key carrying one enumeration choice's operator-facing label.

    Args:
        section_key: Canonical section key, e.g. ``iva``.
        field_key: Canonical field key within that section, e.g. ``regime``.
        token: The stored enumeration token, e.g. ``GENERAL``.

    Returns:
        The dotted locale key, e.g. ``profile.schema.field.iva.regime.choices.GENERAL``.
    """
    if f"{section_key}.{field_key}" == _PROVINCE_CHOICE_PATH and token in SPANISH_PROVINCE_CODES:
        return f"{_PROVINCE_CHOICE_KEY_PREFIX}{token}"
    # A dot in a stored token (IAE class ``0.1``) would split the catalogue path.
    safe_token = token.replace(".", "_")
    return f"{_KEY_ROOT}.{_FIELD_INFIX}.{section_key}.{field_key}.{_CHOICES_INFIX}.{safe_token}"


def profile_choice_is_worded(section_key: str, field_key: str) -> bool:
    """Whether an enumeration's choices are labelled from the profile schema key family.

    Every enumeration is, unless it is declared as official codes or as
    labelled under another family. Defaulting to labelled is what makes a new
    enumeration without copy a parity failure rather than a list of raw tokens.
    """
    path = f"{section_key}.{field_key}"
    return path not in PROFILE_CODED_CHOICE_PATHS and path not in PROFILE_ELSEWHERE_LABELLED_CHOICE_PATHS


def profile_choice_label(section_key: str, field_key: str, token: str, *, locale: str | None = None) -> str:
    """Return one enumeration choice's label, or the token itself for an official code.

    Args:
        section_key: Canonical section key.
        field_key: Canonical field key within that section.
        token: The stored enumeration token.
        locale: Language code; the active output language when ``None``.

    Returns:
        The catalogue label for a worded choice, or ``token`` for a coded one.
    """
    if not profile_choice_is_worded(section_key, field_key):
        return token
    return tr(profile_choice_label_key(section_key, field_key, token), locale=locale)


def profile_field_label_key(section_key: str, field_key: str) -> str:
    """Return the locale key carrying one field's operator-facing label.

    Args:
        section_key: Canonical section key, e.g. ``identity``.
        field_key: Canonical field key within that section, e.g. ``tax_id``.

    Returns:
        The dotted locale key, e.g.
        ``profile.schema.field.identity.tax_id.label``.
    """
    return f"{_KEY_ROOT}.{_FIELD_INFIX}.{section_key}.{field_key}.label"


def profile_field_format_key(section_key: str, field_key: str) -> str:
    """Return the locale key wording the printed format a field's value takes.

    Declared only for a field with a ``value_format``; it is the field's help
    and the reason a value outside the format is refused.
    """
    return f"{_KEY_ROOT}.{_FIELD_INFIX}.{section_key}.{field_key}.format"


def profile_section_title(section: ProfileSectionDefinition, *, locale: str | None = None) -> str:
    """Return one section's title in ``locale``, falling back to the schema.

    Args:
        section: The declared section.
        locale: Language code; the active output language when ``None``.

    Returns:
        The catalogue title, or the schema's declared ``title`` when the
        catalogue does not carry one.
    """
    return tr(
        profile_section_title_key(section.key),
        locale=locale,
    )


def profile_section_summary(section: ProfileSectionDefinition, *, locale: str | None = None) -> str:
    """Return one section's explanation in ``locale``.

    Args:
        section: The declared section.
        locale: Language code; the active output language when ``None``.

    Returns:
        The catalogue summary for the section.
    """
    return tr(profile_section_summary_key(section.key), locale=locale)


def profile_field_label(
    section_key: str,
    field: ProfileFieldDefinition,
    *,
    locale: str | None = None,
) -> str:
    """Return one field's label in ``locale``, falling back to the schema.

    Args:
        section_key: Canonical key of the section declaring ``field``.
        field: The declared field.
        locale: Language code; the active output language when ``None``.

    Returns:
        The catalogue label, or the field's declared ``description`` when
        the catalogue does not carry one.
    """
    return tr(
        profile_field_label_key(section_key, field.key),
        locale=locale,
    )


def profile_schema_locale_keys(schema: ProfileSchemaDefinition) -> set[str]:
    """Return every locale key the schema's sections and fields declare.

    This is the enrolment surface the locale scaffolder and the parity gate
    read, so a field added to the schema TOML without a catalogue entry
    fails parity instead of silently rendering its description.

    Args:
        schema: The loaded schema to enumerate.

    Returns:
        Every section-title, section-summary, field-label, field-format and
        worded enumeration-choice key declared by ``schema``.
    """
    keys: set[str] = set()
    for section in schema.sections:
        keys.add(profile_section_title_key(section.key))
        keys.add(profile_section_summary_key(section.key))
        for field in section.fields:
            keys.add(profile_field_label_key(section.key, field.key))
            if field.value_format is not None:
                keys.add(profile_field_format_key(section.key, field.key))
            if field.enum_values and profile_choice_is_worded(section.key, field.key):
                keys.update(profile_choice_label_key(section.key, field.key, token) for token in field.enum_values)
    return keys


__all__ = [
    "PROFILE_CODED_CHOICE_PATHS",
    "PROFILE_ELSEWHERE_LABELLED_CHOICE_PATHS",
    "profile_choice_is_worded",
    "profile_choice_label",
    "profile_choice_label_key",
    "profile_field_format_key",
    "profile_field_label",
    "profile_field_label_key",
    "profile_schema_locale_keys",
    "profile_section_summary",
    "profile_section_summary_key",
    "profile_section_title",
    "profile_section_title_key",
]
