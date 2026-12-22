"""The manager's landing-page projection follows the output language.

The overview is what the profile manager renders, and it is where the
English-only defect was visible: the surrounding chrome went through the
translator while the table's own section titles and field labels came
straight from the schema TOML. These gates assert the projection changes
with the language, and -- separately -- that the secret-masking decision
does NOT, because a confidentiality decision that varies by locale would
unmask a field in one language and protect it in another.

The projection is built against the COMMITTED schema rather than a
synthetic one, because the property under test is that the shipped schema's
sections and fields resolve through the shipped catalogues; a fixture
schema would carry keys no catalogue declares and every label would fall
back, which is exactly the state the change exists to leave behind.
"""

from __future__ import annotations

import pytest

from cadrumo.domain.user_profile.values import create_user_profile_record

from ....core.config import override_settings
from ....core.identity.documents import IdentityDocument
from ....domain.calculations.registry.authority import PinnedAuthorityOperation
from ....domain.calculations.registry.governed_fact_scope import GovernedFactSource
from ....domain.calculations.registry.tests.published_authority import (
    leased_profile_create_context,
    published_profile_schema,
)
from ....domain.user_profile.schema import ProfileFieldType
from ....domain.user_profile.values import ProfileSetupState, UserProfileFact, UserProfileRecord
from ..overview import MASKED_PLACEHOLDER, build_profile_overview

pytestmark = [
    pytest.mark.unit,
    pytest.mark.hex_application,
    pytest.mark.usefixtures("authority_operation"),
    pytest.mark.usefixtures("operation"),
]

_PROFILE_ID = "22222222-2222-4222-8222-222222222222"


def _record() -> UserProfileRecord:
    """A minimal record; the walk is schema-driven so facts are incidental."""
    return create_user_profile_record(
        profile_id=_PROFILE_ID,
        setup_state=ProfileSetupState.COMPLETE,
        facts=(UserProfileFact(path="identity.tax_id", value="12345678Z"),),
        context=leased_profile_create_context(),
    )


def _overview_in(language: str, *, authority: GovernedFactSource):
    with override_settings(cadrumo_output_language=language):
        return build_profile_overview(_record(), schema=published_profile_schema(), authority=authority)


def test_section_titles_change_with_the_output_language(operation: PinnedAuthorityOperation) -> None:
    """At least one section title differs between en and es.

    Asserted across the whole schema rather than one hand-picked section,
    so the gate survives a section being renamed or dropped.
    """
    english = {section.key: section.title for section in _overview_in("en", authority=operation).sections}
    spanish = {section.key: section.title for section in _overview_in("es", authority=operation).sections}

    assert english.keys() == spanish.keys()
    differing = [key for key in english if english[key] != spanish[key]]
    assert differing, "no section title changed between en and es; titles are not localized"


def test_every_section_title_is_localized(operation: PinnedAuthorityOperation) -> None:
    """No section falls back to a single shared string across languages.

    The weaker "at least one differs" gate above would pass with one
    section translated and twenty-four English. This one names the ones
    that did not move.
    """
    english = {section.key: section.title for section in _overview_in("en", authority=operation).sections}
    spanish = {section.key: section.title for section in _overview_in("es", authority=operation).sections}

    identical = sorted(key for key in english if english[key] == spanish[key])
    assert not identical, f"section titles identical under en and es: {identical}"


def test_no_label_renders_a_raw_locale_key(operation: PinnedAuthorityOperation) -> None:
    """A label never shows the operator a dotted key or a bare schema path.

    This is the fallback's honesty condition: an unauthored key must reach
    the schema's prose, so nothing shaped like ``profile.schema.…`` can
    survive into a rendered label.
    """
    for language in ("en", "es", "ca", "hu"):
        overview = _overview_in(language, authority=operation)
        for section in overview.sections:
            assert not section.title.startswith("profile.schema."), (
                f"{language}: section {section.key} rendered its locale key"
            )
            for field in section.fields:
                assert not field.label.startswith("profile.schema."), (
                    f"{language}: field {field.path} rendered its locale key"
                )
                assert field.label.strip(), f"{language}: field {field.path} rendered a blank label"


def test_masking_does_not_vary_with_the_output_language(operation: PinnedAuthorityOperation) -> None:
    """Which fields mask is identical in every language.

    Masking reads the schema's own description, never the translated
    label. If it ever scanned localized copy, a field whose English
    description says "password" would mask while its Spanish label did
    not -- a confidentiality decision leaking through a display setting.
    """
    masked_by_language = {
        language: {
            field.path
            for section in _overview_in(language, authority=operation).sections
            for field in section.fields
            if field.masked
        }
        for language in ("en", "es", "ca", "hu")
    }

    baseline = masked_by_language["en"]
    assert baseline, "no field masked in any language; this gate would be vacuous"
    for language, masked in masked_by_language.items():
        assert masked == baseline, (
            f"{language} masks a different field set than en: "
            f"only-in-{language}={sorted(masked - baseline)}, only-in-en={sorted(baseline - masked)}"
        )


def test_secret_values_stay_masked_in_every_language(operation: PinnedAuthorityOperation) -> None:
    """Localization does not open a path around the mask."""
    for language in ("en", "es", "ca", "hu"):
        overview = _overview_in(language, authority=operation)
        for section in overview.sections:
            for field in section.fields:
                if field.masked and field.value is not None:
                    assert field.value == MASKED_PLACEHOLDER


def test_schema_field_coverage_is_complete_in_the_projection(operation: PinnedAuthorityOperation) -> None:
    """Every declared field reaches the view, in every language.

    Anti-vacuity for the localization gates: they compare dictionaries, so
    a projection that dropped fields would shrink both sides and still
    agree.

    A namespace field — an ``object`` or ``array``, whose instances live at
    ``field.INDEX.leaf`` — reaches the view as those instances rather than
    as itself, because nothing writes its bare path and a row offered there
    could only ever be blank. So the record carries one instance and both
    halves are asserted exactly: the ordinary fields as declared, plus the
    row that instance produced. Stated as one equality rather than as a
    subtraction, so the carve-out cannot quietly widen to cover a field
    that simply went missing.
    """
    schema = published_profile_schema()
    namespaces = {
        f"{section.key}.{field.key}"
        for section in schema.sections
        for field in section.fields
        if field.type in {ProfileFieldType.OBJECT, ProfileFieldType.ARRAY}
    }
    assert namespaces, "no namespace field is declared, which would make the carve-out below vacuous"

    # A path the engine derives renders no row, because the write door refuses
    # it and a box the record then rejects is the disagreement that refusal
    # exists to prevent. There is no second carve-out term to subtract here: a
    # declared field and a derived-selector pattern are mutually exclusive by
    # construction, so no declared field path ever matches a pattern and the
    # equality below needs no such term.

    instance_path = "censo.divergencia.0.axis"
    record = _record().model_copy(
        update={"facts": (*_record().facts, UserProfileFact(path=instance_path, value="censo.iae_epigrafe"))},
    )
    with override_settings(cadrumo_output_language="en"):
        overview = build_profile_overview(record, schema=schema, authority=operation)
    projected = {field.path for section in overview.sections for field in section.fields}

    # The record states no taxpayer entity type, so a field that concerns only
    # one type is not offered; that rule has its own test.
    restricted = {
        f"{section.key}.{field.key}"
        for section in schema.sections
        for field in section.fields
        if frozenset(
            schema.field(f"{section.key}.{field.key}").entity_types or schema.section(section.key).entity_types
        )
    }
    assert restricted, "no field is restricted to an entity type, which would make the carve-out vacuous"
    # The record's tax identifier is a DNI, so a detail printed only on another
    # document (a NIE's support number) is not offered; that rule has its own test.
    other_document = {
        f"{section.key}.{field.key}"
        for section in schema.sections
        for field in section.fields
        if field.identity_documents and IdentityDocument.NIF not in field.identity_documents
    }
    assert other_document, "no field is limited to a document's holder, which would make the carve-out vacuous"

    assert projected == (set(schema.field_paths) - namespaces - restricted - other_document) | {instance_path}
